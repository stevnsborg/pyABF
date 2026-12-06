"""Bank transactions and how duplicates are recognised.

A transaction is one line of a bank statement: a date, a signed amount
(money in positive, money out negative) and a text. Banks have no stable
id in their exports, so each transaction gets a *fingerprint*: a SHA-256
of the bank account, booking date, amount, normalised text and the
*occurrence number*, the count of identical (date, amount, text) lines
before it in the same file. Importing the same file twice, or two exports
that overlap in time, therefore never creates duplicates, while two
genuinely identical payments on one day (two 500 kr. payments from the
same member) are both kept. A bank-provided transaction id, when the
export has one, is used instead.

Overlapping exports must cover whole days: if one export stops in the
middle of a day that has two identical lines and the next export repeats
the day, the second line is seen as a duplicate. Import whole days.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

CENT = Decimal("0.01")


@dataclass(frozen=True)
class Transaction:
    """One bank-statement line.

    Attributes:
        date: Booking date (bogføringsdato).
        amount: Signed amount in DKK: in positive, out negative.
        text: The bank's text (tekst / beskrivelse).
        counterparty: Payer or payee when the bank gives it separately.
        reference: Voucher or reference (bilag, reference).
        balance: Balance after the line (saldo), if exported.
        value_date: Value date (rentedato / valør), if exported.
        external_id: The bank's own transaction id, if exported.
        account: Account number it is booked against (category), if known.
        row: Row number in the source file (1-based), for error messages.
        fingerprint: Set by :func:`assign_fingerprints`.
    """

    date: date
    amount: Decimal
    text: str
    counterparty: str = ""
    reference: str = ""
    balance: Decimal | None = None
    value_date: date | None = None
    external_id: str = ""
    account: str | None = None
    row: int = 0
    fingerprint: str = ""

    @property
    def direction(self) -> str:
        """``"in"`` or ``"out"``."""
        return "in" if self.amount >= 0 else "out"

    @property
    def description(self) -> str:
        """Text and counterparty in one string, for matching rules."""
        return f"{self.text} {self.counterparty}".strip()


# --- parsing ---------------------------------------------------------------------------

_SPACE = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    """Upper case, accents folded (but æ, ø, å kept), whitespace collapsed.

    >>> normalize_text("  Betaling  til   Ørsted ")
    'BETALING TIL ØRSTED'
    """
    text = unicodedata.normalize("NFC", text or "").upper()
    return _SPACE.sub(" ", text).strip()


def parse_amount(value: object) -> Decimal:
    """An amount from a cell: a number, ``"-1.234,56"``, ``"1,234.56"``, ``"kr. 500"``.

    A lone separator followed by exactly three digits (``"1.234"``,
    ``"1,234"``) is read as a thousands separator. Parentheses mean a
    negative amount.

    Raises:
        ValueError: If the value is empty or not an amount.

    >>> parse_amount("-1.234,56"), parse_amount("1,234.50"), parse_amount(12.5)
    (Decimal('-1234.56'), Decimal('1234.50'), Decimal('12.50'))
    """
    if isinstance(value, bool):
        raise ValueError(f"not an amount: {value!r}")
    if isinstance(value, (int, float, Decimal)):
        return Decimal(str(value)).quantize(CENT)
    raw = str(value if value is not None else "")
    s = raw.strip().replace("−", "-").replace("\xa0", "").replace(" ", "")
    s = re.sub(r"(?i)^(dkk|kr\.?)|(dkk|kr\.?)$", "", s)
    negative = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    if s.endswith("-"):                       # "1.234,56-" (trailing minus)
        s, negative = s[:-1], not negative
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        s = s.replace(",", "") if re.fullmatch(r"-?\d{1,3}(,\d{3})+", s) else s.replace(",", ".")
    elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")
    try:
        amount = Decimal(s).quantize(CENT)
    except InvalidOperation:
        raise ValueError(f"not an amount: {raw!r}") from None
    return -amount if negative else amount


_DATE_FORMATS = ("%d-%m-%Y", "%d.%m.%Y", "%d/%m/%Y", "%Y-%m-%d", "%Y/%m/%d", "%d-%m-%y",
                 "%d.%m.%y", "%d/%m/%y", "%Y%m%d")


def parse_date(value: object) -> date:
    """A date from a cell: a ``date``/``datetime``, an Excel serial number or a string.

    Strings are read day first (Danish order): ``"31-01-2026"``,
    ``"31.01.26"``, ``"2026-01-31"``.

    Raises:
        ValueError: If the value is not a date.
    """
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 20_000 < value < 80_000:
        return date(1899, 12, 30) + timedelta(days=int(value))   # Excel serial date
    s = str(value if value is not None else "").strip().split(" ")[0].split("T")[0]
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"not a date: {value!r}")


# --- fingerprints and duplicates -----------------------------------------------------------

def fingerprint(tx: Transaction, occurrence: int = 0, bank_account: str = "") -> str:
    """The duplicate key of a transaction (64 hex characters)."""
    if tx.external_id:
        key = f"{bank_account}|id|{tx.external_id.strip()}"
    else:
        key = f"{bank_account}|{tx.date.isoformat()}|{tx.amount:.2f}|{normalize_text(tx.text)}|{occurrence}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def assign_fingerprints(transactions: Iterable[Transaction], bank_account: str = "") -> list[Transaction]:
    """Copies of the transactions with :attr:`Transaction.fingerprint` set.

    ``bank_account`` keeps identical lines on two different accounts apart;
    use a stable name or number for the account.
    """
    seen: Counter[tuple] = Counter()
    out = []
    for tx in transactions:
        k = (tx.date, tx.amount, normalize_text(tx.text))
        out.append(replace(tx, fingerprint=fingerprint(tx, seen[k], bank_account)))
        seen[k] += 1
    return out


@dataclass
class DuplicateCheck:
    """The result of :func:`split_duplicates`.

    Attributes:
        new: Transactions not seen before.
        duplicates: Transactions whose fingerprint is already known.
        look_alikes: ``(new, existing)`` pairs with the same amount within
            a few days but a different text. They are imported, but worth a
            look: a bank sometimes changes a line's text after booking.
    """

    new: list[Transaction]
    duplicates: list[Transaction]
    look_alikes: list[tuple[Transaction, Transaction]]


def split_duplicates(transactions: Iterable[Transaction], existing: Iterable[Transaction] = (),
                     known_fingerprints: Iterable[str] = (), look_alike_days: int = 3) -> DuplicateCheck:
    """Separate new transactions from ones already imported.

    Args:
        transactions: Fingerprinted transactions to import.
        existing: Transactions already stored (their fingerprints count as
            known, and they are compared for look-alikes).
        known_fingerprints: More known fingerprints, e.g. from a database.
        look_alike_days: Window for look-alikes; 0 turns the check off.
    """
    existing = list(existing)
    known = {t.fingerprint for t in existing} | set(known_fingerprints)
    new, dups = [], []
    for tx in transactions:
        if not tx.fingerprint:
            raise ValueError("Transactions need fingerprints: call assign_fingerprints() first.")
        (dups if tx.fingerprint in known else new).append(tx)
        known.add(tx.fingerprint)
    look_alikes = []
    if look_alike_days > 0:
        by_amount: dict[Decimal, list[Transaction]] = {}
        for t in existing:
            by_amount.setdefault(t.amount, []).append(t)
        for tx in new:
            for old in by_amount.get(tx.amount, ()):
                if (abs((tx.date - old.date).days) <= look_alike_days
                        and normalize_text(tx.text) != normalize_text(old.text)):
                    look_alikes.append((tx, old))
                    break
    return DuplicateCheck(new, dups, look_alikes)
