"""Checking and reading uploaded PDFs.

- Rejects files that are not PDFs, are password-protected, or cannot be parsed.
- Flags active content (JavaScript, launch actions, embedded files) so the document is
  quarantined instead of served.
- Extracts the text for search, with CPR numbers masked, and counts personal data
  (CPR numbers, e-mail addresses, phone numbers) to set the classification.
  The personal data itself is never copied into `extracted`.
- Suggests invoice fields (CVR, amounts, dates) for a person to confirm.

Scanned PDFs without a text layer are marked `needs_ocr`; OCR is not run here.
PDF metadata (author, creator) is not stored: it often names a person.
"""

import io
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from pypdf import PdfReader

MAX_TEXT_CHARS = 200_000

# ---- personal data patterns -------------------------------------------------------------

# CPR: ddmmyy-xxxx (dash or space optional). The date part must be a real day and month.
_CPR = re.compile(r"(?<!\d)(0[1-9]|[12]\d|3[01])(0[1-9]|1[0-2])(\d{2})[-\s]?(\d{4})(?!\d)")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Phone numbers only where they are labelled, so CVR and account numbers are not counted.
_PHONE = re.compile(r"(?i)(?:\btlf\.?|\btelefon|\bmobil|\bphone|\+45)\s*:?\s*(?:\+45\s*)?(\d{2}\s?){3}\d{2}\b")

# ---- invoice field patterns -----------------------------------------------------------------

_CVR = re.compile(r"(?i)\b(?:cvr|se)[\s.-]*(?:nr\.?|nummer)?[\s:.-]*(\d{2}\s?\d{2}\s?\d{2}\s?\d{2})\b")
_AMOUNT = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})*,\d{2}|\d+,\d{2})(?![\d,])")
_TOTAL_LINE = re.compile(r"(?i)(i alt|total|at betale|beløb)[^\n]*")
_DATE = re.compile(r"(?<!\d)(\d{1,2})[.\-/](\d{1,2})[.\-/](\d{4})(?!\d)")
_INVOICE_NO = re.compile(r"(?i)\b(?:faktura|invoice)\s*(?:nr\.?|nummer|no\.?)\s*[:.]?\s*([A-Z0-9-]{2,20})")

_ACTIVE = [b"/JavaScript", b"/JS", b"/Launch", b"/EmbeddedFile", b"/RichMedia", b"/SubmitForm", b"/ImportData"]


class PdfRejected(ValueError):
    pass


@dataclass
class PdfAnalysis:
    pages: int
    pdf_version: str
    has_text_layer: bool
    text: str                     # CPR numbers already masked
    active_content: list[str] = field(default_factory=list)
    personal_data: dict[str, int] = field(default_factory=dict)
    suggested: dict = field(default_factory=dict)

    @property
    def detected_classification(self) -> str:
        if self.personal_data.get("cpr"):
            return "sensitive"    # CPR numbers: databeskyttelsesloven § 11
        if self.personal_data.get("email") or self.personal_data.get("phone"):
            return "personal"
        return "public"           # nothing found: the kind's default classification decides

    def facts(self) -> dict:
        return {"pages": self.pages, "pdf_version": self.pdf_version, "has_text_layer": self.has_text_layer,
                "needs_ocr": not self.has_text_layer, "active_content": self.active_content}


def is_pdf(data: bytes) -> bool:
    return data[:1024].lstrip().startswith(b"%PDF-")


def _valid_cpr(m: re.Match) -> bool:
    dd, mm, yy = int(m.group(1)), int(m.group(2)), int(m.group(3))
    for century in (1900, 2000):
        try:
            date(century + yy, mm, dd)
            return True
        except ValueError:
            pass
    return False


def mask_cpr(text: str) -> tuple[str, int]:
    count = 0

    def repl(m: re.Match) -> str:
        nonlocal count
        if not _valid_cpr(m):
            return m.group(0)
        count += 1
        return "XXXXXX-XXXX"

    return _CPR.sub(repl, text), count


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)[-8:]


def detect_personal_data(text: str, own_contacts: tuple[str, ...] = ()) -> tuple[str, dict[str, int]]:
    """Mask CPR numbers and count e-mail addresses and phone numbers.
    `own_contacts` are the association's own e-mail and phone (letterhead, footer): not personal data."""
    masked, cpr = mask_cpr(text)
    own_mail = {c.strip().lower() for c in own_contacts if "@" in c}
    own_phone = {_digits(c) for c in own_contacts if "@" not in c and len(_digits(c)) == 8}
    emails = [e for e in _EMAIL.findall(masked) if e.lower() not in own_mail]
    phones = [p for p in _PHONE.finditer(masked) if _digits(p.group(0)) not in own_phone]
    found = {"cpr": cpr, "email": len(emails), "phone": len(phones)}
    return masked, {k: v for k, v in found.items() if v}


def _amount(s: str) -> Decimal | None:
    try:
        return Decimal(s.replace(".", "").replace(",", "."))
    except InvalidOperation:
        return None


def suggest_invoice_fields(text: str) -> dict:
    """Best-effort suggestions for a person to confirm; never booked automatically."""
    out: dict = {}
    cvrs = sorted({m.group(1).replace(" ", "") for m in _CVR.finditer(text)})
    if cvrs:
        out["cvr"] = cvrs
    if m := _INVOICE_NO.search(text):
        out["invoice_no"] = m.group(1)
    dates = []
    for m in _DATE.finditer(text):
        try:
            dates.append(date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat())
        except ValueError:
            pass
    if dates:
        out["dates"] = sorted(set(dates))
    totals = [a for line in _TOTAL_LINE.finditer(text) for a in map(_amount, _AMOUNT.findall(line.group(0))) if a]
    amounts = [a for a in map(_amount, _AMOUNT.findall(text)) if a is not None]
    if totals or amounts:
        out["total"] = str(max(totals or amounts))
    return out


def _active_content(data: bytes, reader: PdfReader) -> list[str]:
    found = {name.decode().lstrip("/") for name in _ACTIVE if name in data}
    try:
        root = reader.trailer["/Root"]
        if "/OpenAction" in root or "/AA" in root:
            found.add("OpenAction")
        names = root.get("/Names")
        if names is not None:
            names = names.get_object()
            for key in ("/JavaScript", "/EmbeddedFiles"):
                if key in names:
                    found.add(key.lstrip("/"))
    except Exception:
        found.add("unreadable_catalog")
    return sorted(found)


def analyse_pdf(data: bytes, kind: str, own_contacts: tuple[str, ...] = ()) -> PdfAnalysis:
    if not is_pdf(data):
        raise PdfRejected("The file is not a PDF.")
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            # An empty user password still lets us read it; a real password does not.
            if not reader.decrypt(""):
                raise PdfRejected("The PDF is password-protected. Upload a copy without a password, "
                                  "so its contents can be checked for personal data.")
        pages = len(reader.pages)
        parts, length = [], 0
        for page in reader.pages:
            t = page.extract_text() or ""
            parts.append(t)
            length += len(t)
            if length > MAX_TEXT_CHARS:
                break
        raw_text = "\n".join(parts)[:MAX_TEXT_CHARS]
        version = reader.pdf_header.removeprefix("%PDF-")
        active = _active_content(data, reader)
    except PdfRejected:
        raise
    except Exception as e:  # pypdf raises several exception types on broken files
        raise PdfRejected(f"The PDF could not be read ({e.__class__.__name__}).") from None

    text, personal = detect_personal_data(raw_text, own_contacts)
    analysis = PdfAnalysis(pages=pages, pdf_version=version, has_text_layer=bool(raw_text.strip()),
                           text=text, active_content=active, personal_data=personal)
    if kind in ("invoice", "receipt", "credit_note"):
        analysis.suggested = suggest_invoice_fields(text)
    return analysis
