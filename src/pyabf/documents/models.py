"""
models.py — The document types and their variable contents.

Every document is a dataclass. Its fields are the variables of the
document's template (``templates/<kind>.md.j2``); everything else (the
letterhead, the design, the fixed wording) comes from the
:class:`~pyabf.documents.style.HouseStyle` and the labels.

Document types:
    Invoice      — Faktura: recipient, line items, VAT, payment details
    Agenda       — Dagsorden: numbered items with sub-items and times
    Minutes      — Referat: attendance, decisions, votes, action items
    SalesNotice  — Salgsopslag for an andel: unit, price breakdown, viewing
    Notice       — Generic letter / stairwell notice: title, key facts, body

Each type can be built in Python or loaded from a dict / TOML / JSON file
with :func:`document_from_dict` / :func:`load_document`.
"""

from __future__ import annotations

import datetime as dt
import types
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, ClassVar, Union, get_args, get_origin, get_type_hints

from .formatting import to_date, to_time
from .style import HouseStyle, _load_data_file

DateLike = Union[dt.date, str, None]
TimeLike = Union[dt.time, str, None]


# ----------------------------------------------------------------------
# Base class
# ----------------------------------------------------------------------

@dataclass
class Document:
    """Base class: rendering and export shared by all document types."""

    kind: ClassVar[str] = "document"

    def context(self, style: HouseStyle) -> dict[str, Any]:
        """Extra template variables computed from the fields."""
        return {}

    def to_markdown(self, style: HouseStyle | None = None) -> str:
        """Render the document as Markdown (letterhead and footer included)."""
        from .render import render_markdown
        return render_markdown(self, style)

    def to_html(self, style: HouseStyle | None = None) -> str:
        """Render the document as a standalone, styled HTML page."""
        from .render import markdown_to_html
        return markdown_to_html(self.to_markdown(style), style)

    def to_pdf(self, path: str | Path, style: HouseStyle | None = None,
               backend: str = "auto") -> Path:
        """Export the document to PDF; see :func:`render.markdown_to_pdf`."""
        from .render import markdown_to_pdf
        return markdown_to_pdf(self.to_markdown(style), path, style,
                               backend=backend)

    def save(self, path: str | Path, style: HouseStyle | None = None,
             pdf: bool = False, backend: str = "auto") -> dict[str, Path]:
        """Write ``<path>.md`` (and ``<path>.pdf`` if ``pdf``).

        Returns:
            ``{"md": Path, "pdf": Path}`` with the files written.
        """
        base = Path(path)
        if base.suffix.lower() in (".md", ".pdf"):
            base = base.with_suffix("")
        base.parent.mkdir(parents=True, exist_ok=True)
        md_path = base.with_suffix(".md")
        md_text = self.to_markdown(style)
        md_path.write_text(md_text, encoding="utf-8")
        written = {"md": md_path}
        if pdf:
            from .render import markdown_to_pdf
            written["pdf"] = markdown_to_pdf(md_text, base.with_suffix(".pdf"),
                                             style, backend=backend)
        return written


# ----------------------------------------------------------------------
# Shared parts
# ----------------------------------------------------------------------

@dataclass
class Party:
    """A recipient (owner, tenant, company).

    Attributes:
        name: Name of the person or company.
        address_lines: Postal address, one line per item.
        unit: Unit / apartment number (lejlighedsnr.), if relevant.
        email: Email address.
        customer_number: Customer or member number.
    """

    name: str
    address_lines: list[str] = field(default_factory=list)
    unit: str | None = None
    email: str | None = None
    customer_number: str | None = None


MEETING_TYPES = {
    "board": "board_meeting",
    "general": "general_meeting",
    "extraordinary": "extraordinary_general_meeting",
}


def _meeting_name(meeting_type: str, t: dict[str, str]) -> str:
    key = MEETING_TYPES.get(meeting_type)
    return t[key] if key else meeting_type


# ----------------------------------------------------------------------
# Invoice
# ----------------------------------------------------------------------

@dataclass
class LineItem:
    """One line on an invoice.

    Attributes:
        description: What is billed.
        quantity: Number of units.
        unit_price: Price per unit (DKK, excl. VAT).
        uom: Unit of measure ("stk.", "md.", "timer"). Optional.
        vat_rate: VAT rate for this line (``0.25``); ``None`` uses the
            invoice's ``vat_rate``.
    """

    description: str
    quantity: float = 1
    unit_price: float = 0.0
    uom: str = ""
    vat_rate: float | None = None

    @property
    def amount(self) -> float:
        """Quantity × unit price (excl. VAT)."""
        return self.quantity * self.unit_price


@dataclass
class Invoice(Document):
    """An invoice (faktura).

    Attributes:
        number: Invoice number (fakturanummer), unique and sequential.
        recipient: Who is billed.
        items: The invoice lines.
        issue_date: Invoice date; defaults to today.
        due_date: Due date; defaults to ``issue_date + payment_days``.
        payment_days: Payment terms in days.
        vat_rate: Default VAT rate for the lines: 25 % moms (``0.25``)
            unless set. Use ``0`` for supplies that are exempt or an
            association that is not VAT-registered.
        reference: Payment reference; defaults to the invoice number.
        title: Heading; defaults to "Faktura <number>".
        notes: Free text (Markdown) shown under the totals.

    >>> inv = Invoice("2026-014", Party("Jens Hansen", unit="12"),
    ...               [LineItem("Nøgle", 2, 150), LineItem("Leje af festlokale", 1, 500)],
    ...               issue_date="2026-12-04")
    >>> inv.subtotal, inv.vat_total, inv.total, str(inv.due)
    (800.0, 200.0, 1000.0, '2026-12-18')
    """

    kind: ClassVar[str] = "invoice"

    number: str
    recipient: Party
    items: list[LineItem] = field(default_factory=list)
    issue_date: DateLike = None
    due_date: DateLike = None
    payment_days: int = 14
    vat_rate: float = 0.25
    reference: str | None = None
    title: str | None = None
    notes: str | None = None

    @property
    def issued(self) -> dt.date:
        return to_date(self.issue_date) or dt.date.today()

    @property
    def due(self) -> dt.date:
        return to_date(self.due_date) or self.issued + dt.timedelta(
            days=self.payment_days)

    def _rate(self, item: LineItem) -> float:
        return self.vat_rate if item.vat_rate is None else item.vat_rate

    @property
    def subtotal(self) -> float:
        return float(sum(i.amount for i in self.items))

    @property
    def vat_by_rate(self) -> dict[float, float]:
        """VAT amount per rate (only rates above zero). Each line's VAT is
        rounded to øre, half away from zero."""
        out: dict[float, float] = {}
        for item in self.items:
            rate = self._rate(item)
            if rate:
                vat = (Decimal(str(item.amount)) * Decimal(str(rate))).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP)
                out[rate] = round(out.get(rate, 0.0) + float(vat), 2)
        return out

    @property
    def vat_total(self) -> float:
        return float(sum(self.vat_by_rate.values()))

    @property
    def total(self) -> float:
        return self.subtotal + self.vat_total

    def context(self, style: HouseStyle) -> dict[str, Any]:
        t = style.t
        return {
            "title": self.title or f"{t['invoice']} {self.number}",
            "issued": self.issued,
            "due": self.due,
            "reference": self.reference or self.number,
            "has_vat": bool(self.vat_by_rate),
        }


# ----------------------------------------------------------------------
# Agenda
# ----------------------------------------------------------------------

@dataclass
class AgendaItem:
    """One agenda item.

    Attributes:
        title: Item heading.
        description: Background or what is to be decided (Markdown).
        kind: ``"decision"``, ``"orientation"`` or ``"discussion"``.
        presenter: Who leads the item.
        duration: Minutes allotted (used to compute start times).
        sub_items: Sub-items, numbered ``5.1``, ``5.2`` ...
        attachments: Names of attachments for this item.
    """

    title: str
    description: str | None = None
    kind: str | None = None
    presenter: str | None = None
    duration: int | None = None
    sub_items: list["AgendaItem"] = field(default_factory=list)
    attachments: list[str] = field(default_factory=list)


@dataclass
class _Meeting:
    meeting_type: str = "board"
    date: DateLike = None
    start_time: TimeLike = None
    end_time: TimeLike = None
    place: str | None = None
    title: str | None = None


@dataclass
class Agenda(_Meeting, Document):
    """A meeting agenda (dagsorden), also used for a notice of meeting.

    Attributes:
        meeting_type: ``"board"``, ``"general"``, ``"extraordinary"`` or
            any custom name ("Byggeudvalgsmøde").
        date, start_time, end_time, place: When and where.
        items: The agenda items, numbered automatically.
        intro: Text above the agenda (Markdown), e.g. the formal notice.
        invited: Who is invited.
        attachments: Attachments to the whole agenda.
        contact: Who to contact (apologies, questions).
        sent_date: Date the agenda is sent; shown in the header.
        signature: Closing signature; defaults to the style's signature.

    >>> a = Agenda(date="2026-12-10", start_time="19:00",
    ...            items=[AgendaItem("Godkendelse af dagsorden", duration=5),
    ...                   AgendaItem("Økonomi", duration=20)])
    >>> [(i["number"], i["start"]) for i in a.numbered_items()]
    [('1', '19:00'), ('2', '19:05')]
    """

    kind: ClassVar[str] = "agenda"

    items: list[AgendaItem] = field(default_factory=list)
    intro: str | None = None
    invited: list[str] = field(default_factory=list)
    attachments: list[str] = field(default_factory=list)
    contact: str | None = None
    sent_date: DateLike = None
    signature: str | None = None

    def numbered_items(self) -> list[dict[str, Any]]:
        """Items with their number and (if times are known) start time."""
        clock = None
        start = to_time(self.start_time)
        if start is not None:
            clock = dt.datetime.combine(dt.date(2000, 1, 1), start)
        out = []
        for n, item in enumerate(self.items, start=1):
            started = clock.strftime("%H:%M") if clock else None
            if clock is not None:
                clock = clock + dt.timedelta(minutes=item.duration) \
                    if item.duration else None
            out.append({
                "number": str(n),
                "start": started,
                "item": item,
                "sub_items": [
                    {"number": f"{n}.{m}", "item": sub}
                    for m, sub in enumerate(item.sub_items, start=1)
                ],
            })
        return out

    def context(self, style: HouseStyle) -> dict[str, Any]:
        t = style.t
        name = _meeting_name(self.meeting_type, t)
        return {
            "meeting_name": name,
            "title": self.title or f"{t['agenda']}: {name}",
            "numbered": self.numbered_items(),
        }


# ----------------------------------------------------------------------
# Minutes
# ----------------------------------------------------------------------

@dataclass
class MinutesItem:
    """What happened under one agenda item.

    Attributes:
        title: Item heading (as on the agenda).
        notes: Background and discussion, short (Markdown).
        decision: The exact resolution.
        votes_for, votes_against, votes_abstain: Vote counts, if voted.
        majority: Majority required ("simpelt flertal", "2/3").
        sub_items: Sub-items (proposals under "Indkomne forslag").
    """

    title: str
    notes: str | None = None
    decision: str | None = None
    votes_for: int | None = None
    votes_against: int | None = None
    votes_abstain: int | None = None
    majority: str | None = None
    sub_items: list["MinutesItem"] = field(default_factory=list)

    @property
    def has_vote(self) -> bool:
        return any(v is not None for v in
                   (self.votes_for, self.votes_against, self.votes_abstain))


@dataclass
class ActionItem:
    """A follow-up: what, who, by when."""

    action: str
    owner: str | None = None
    due: DateLike = None


@dataclass
class Minutes(_Meeting, Document):
    """Meeting minutes (referat).

    Attributes:
        meeting_type, date, start_time, end_time, place: As on the agenda.
        present, absent, also_present: Attendance.
        chair, minute_taker: Dirigent and referent.
        quorum: Quorum statement (general meetings).
        items: One :class:`MinutesItem` per agenda item.
        actions: Action items.
        next_meeting: Date (or text) of the next meeting.
        signatures: Roles/names to sign (blank lines are printed).
    """

    kind: ClassVar[str] = "minutes"

    present: list[str] = field(default_factory=list)
    absent: list[str] = field(default_factory=list)
    also_present: list[str] = field(default_factory=list)
    chair: str | None = None
    minute_taker: str | None = None
    quorum: str | None = None
    items: list[MinutesItem] = field(default_factory=list)
    actions: list[ActionItem] = field(default_factory=list)
    next_meeting: DateLike = None
    signatures: list[str] = field(default_factory=list)

    @classmethod
    def from_agenda(cls, agenda: Agenda, **kwargs: Any) -> "Minutes":
        """Start the minutes from an agenda: same meeting, same items."""
        items = [
            MinutesItem(i.title, sub_items=[MinutesItem(s.title)
                                            for s in i.sub_items])
            for i in agenda.items
        ]
        base = dict(meeting_type=agenda.meeting_type, date=agenda.date,
                    start_time=agenda.start_time, end_time=agenda.end_time,
                    place=agenda.place, items=items)
        base.update(kwargs)
        return cls(**base)

    def context(self, style: HouseStyle) -> dict[str, Any]:
        t = style.t
        name = _meeting_name(self.meeting_type, t)
        return {
            "meeting_name": name,
            "title": self.title or f"{t['minutes']}: {name}",
        }


# ----------------------------------------------------------------------
# Sales notice
# ----------------------------------------------------------------------

@dataclass
class Deduction:
    """A deduction (fradrag) in the price of an andel, e.g. for a defect or
    poor maintenance found by the valuer.

    Attributes:
        description: What the deduction is for.
        amount: Amount deducted (DKK, positive).
        reference: Where it comes from ("Vurderingsrapport pkt. 4.2").
    """

    description: str
    amount: float = 0.0
    reference: str | None = None


@dataclass
class SalesNotice(Document):
    """A sales notice for an andel (salgsopslag).

    Attributes:
        unit_number: The unit's number in the association.
        address: Street address of the unit.
        area: Floor area in m².
        rooms: Number of rooms.
        floor: Floor ("2. sal").
        share_value: Andelsværdi (DKK).
        improvements: Value of improvements (DKK).
        chattels: Price of chattels / løsøre (DKK).
        deductions: Deductions (fradrag) in the price, e.g. from the
            valuation report; subtracted from the total.
        valuation: The valuation the improvements and deductions come from
            ("vurderingsrapport af 12. marts 2026 ved Vurdering ApS"),
            shown under the price.
        monthly_charge: Boligafgift per month (DKK).
        available_from: Takeover date (overtagelse).
        viewings: Viewing times (free text, one per item).
        deadline: Last day to register interest.
        contact: Who to contact (name, phone, email).
        description: Description of the unit (Markdown).
        highlights: Short selling points, one per item.
        how_to_apply: How the unit is allocated (waiting list etc.).
        price_note: Override the standard note under the price; ``""``
            hides it.
        price_label: Label of the main price line; defaults to
            "Andelsværdi". Use "Købesum" for an owner-occupied flat.
        disclosures: Known defects or other conditions a buyer must know
            about, one per item (shown under "Kendte forhold").
        title: Heading; defaults to "Andel til salg".
        date: Date of the notice; defaults to today.

    >>> n = SalesNotice("12", "Street 1, 2. tv.", area=72, rooms=3,
    ...                 share_value=450_000, improvements=35_000, chattels=5_000)
    >>> n.total_price
    490000.0
    >>> n.deductions = [Deduction("Utæt bruseniche", 12_000)]
    >>> n.total_price
    478000.0
    """

    kind: ClassVar[str] = "sales_notice"

    unit_number: str
    address: str
    area: float | None = None
    rooms: int | None = None
    floor: str | None = None
    share_value: float | None = None
    improvements: float = 0.0
    chattels: float = 0.0
    deductions: list[Deduction] = field(default_factory=list)
    valuation: str | None = None
    monthly_charge: float | None = None
    available_from: DateLike = None
    viewings: list[str] = field(default_factory=list)
    deadline: DateLike = None
    contact: str | None = None
    description: str | None = None
    highlights: list[str] = field(default_factory=list)
    how_to_apply: str | None = None
    price_note: str | None = None
    price_label: str | None = None
    disclosures: list[str] = field(default_factory=list)
    title: str | None = None
    date: DateLike = None

    @property
    def total_price(self) -> float:
        """Share value + improvements + chattels - deductions."""
        return float((self.share_value or 0) + self.improvements + self.chattels
                     - self.deduction_total)

    @property
    def deduction_total(self) -> float:
        return float(sum(d.amount for d in self.deductions))

    @classmethod
    def from_unit(cls, unit: Any, unit_number: str, current_year: int,
                  **kwargs: Any) -> "SalesNotice":
        """Fill in area, rooms, share value, improvements and charge from
        a :class:`~pyabf.units.CooperativeUnit`.

        The unit's ``share_value`` must be computed first (see
        ``HousingCooperative.compute_and_update_shares``). Improvements
        are valued at ``current_year``. The monthly charge is the unit's
        annual charge / 12. Keyword arguments override anything.
        """
        if unit.share_value is None:
            raise ValueError("The unit's share_value is not set; compute the "
                             "share values first.")
        data = dict(
            unit_number=unit_number,
            address=unit.address,
            area=unit.area,
            rooms=unit.rooms,
            share_value=unit.share_value,
            improvements=unit.improvements_value(current_year),
            monthly_charge=(unit.annual_charge / 12) or None,
        )
        data.update(kwargs)
        return cls(**data)

    def context(self, style: HouseStyle) -> dict[str, Any]:
        t = style.t
        return {
            "title": self.title or t["for_sale"],
            "price_note": t["price_note"] if self.price_note is None
            else self.price_note,
            "price_label": self.price_label or t["share_value"],
        }


# ----------------------------------------------------------------------
# Generic notice / letter
# ----------------------------------------------------------------------

@dataclass
class Notice(Document):
    """A generic notice or letter (opslag, meddelelse, brev).

    Attributes:
        title: Heading.
        body: The text (Markdown).
        date: Date of the notice; defaults to today.
        recipient: Addressee for a letter; omit for a stairwell notice.
        facts: Key facts shown as a table under the title, e.g.
            ``{"Hvad": "Vandet lukkes", "Hvornår": "...", "Hvor": "..."}``.
        attachments: Names of attachments.
        signature: Closing signature; defaults to the style's signature.
    """

    kind: ClassVar[str] = "notice"

    title: str
    body: str = ""
    date: DateLike = None
    recipient: Party | None = None
    facts: dict[str, str] = field(default_factory=dict)
    attachments: list[str] = field(default_factory=list)
    signature: str | None = None


# ----------------------------------------------------------------------
# Loading from data files
# ----------------------------------------------------------------------

DOCUMENT_TYPES: dict[str, type[Document]] = {
    cls.kind: cls for cls in (Invoice, Agenda, Minutes, SalesNotice, Notice)
}


def _convert(tp: Any, value: Any) -> Any:
    origin = get_origin(tp)
    if origin is list:
        (arg,) = get_args(tp)
        return [_convert(arg, v) for v in value]
    if origin is dict:
        return dict(value)
    if origin in (Union, types.UnionType):
        if value is None:
            return None
        for arg in get_args(tp):
            if is_dataclass(arg):
                return _convert(arg, value)
        return value
    if is_dataclass(tp):
        if isinstance(value, dict):
            return _build(tp, value)
        if isinstance(value, str):
            return tp(value)        # "Godkendelse af dagsorden" → AgendaItem
    return value


def _build(cls: type, data: dict[str, Any]) -> Any:
    hints = get_type_hints(cls)
    known = {f.name for f in fields(cls) if f.init}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"{cls.__name__}: unknown fields {sorted(unknown)}")
    return cls(**{k: _convert(hints[k], v) for k, v in data.items()})


def document_from_dict(data: dict[str, Any]) -> Document:
    """Build a document from a dict with a ``kind`` key.

    A ``style`` key, if present, is ignored here (see
    :func:`load_document`).

    >>> doc = document_from_dict({"kind": "notice", "title": "Vandet lukkes"})
    >>> type(doc).__name__, doc.title
    ('Notice', 'Vandet lukkes')
    """
    data = dict(data)
    data.pop("style", None)
    kind = data.pop("kind", None)
    if kind not in DOCUMENT_TYPES:
        raise ValueError(f"Unknown or missing kind {kind!r}; expected one of "
                         f"{sorted(DOCUMENT_TYPES)}")
    return _build(DOCUMENT_TYPES[kind], data)


def load_document(path: str | Path) -> tuple[Document, HouseStyle | None]:
    """Load a document from a ``.toml`` or ``.json`` data file.

    The file may carry its own ``[style]`` table (or a ``style = "path"``
    pointing to a style file, relative to the data file).

    Returns:
        ``(document, style or None)``.
    """
    path = Path(path)
    data = _load_data_file(path)
    style = None
    raw = data.get("style")
    if isinstance(raw, str):
        style = HouseStyle.from_file(path.parent / raw)
    elif isinstance(raw, dict):
        style = HouseStyle.from_dict(raw, base_dir=path.parent)
    return document_from_dict(data), style
