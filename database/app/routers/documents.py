"""Document generation: prefill a document from the database, render it, issue owner invoices.

Every document template has two endpoints:

    POST /generate/<template>/prefill           -> JSON draft: data, style, missing fields, sources
    POST /generate/<template>?format=pdf        -> the rendered file (md, html or pdf)

The render endpoint takes the same body as prefill plus ``overrides`` (merged into the data, e.g.
viewing times or a decision the database doesn't hold) and ``style`` (merged into the house style).
``POST /generate/render`` renders any data, e.g. a draft that was edited by a person or an agent.

Names and addresses come from the identity store (PII_DATABASE_URL). Without it, or with
``personal_data=false``, recipients appear as placeholders such as [[ejer af lejl. 3B]].
"""

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field, create_model
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from .. import db as dbmod
from .. import models as m
from .. import schemas as s
from ..access import Actor, get_actor
from ..crud import _get_or_404
from ..db import get_db
from ..documents import builders as b
from ..documents import rendering

router = APIRouter(prefix="/generate", tags=["document generation"])
invoices = APIRouter(prefix="/owner-invoices", tags=["document generation"])

Format = Literal["md", "html", "pdf"]


# --- dependencies ------------------------------------------------------------------------------

def get_identities(personal_data: bool = Query(
        True, description="Fill in names and addresses from the identity store (if configured). "
                          "Board and administrator only; others get placeholders."),
        actor: Actor = Depends(get_actor)) -> b.Identities:
    # Names and addresses are re-identification: only for those who send letters and invoices
    # (need to know, GDPR art. 5(1)(c), 32). Owners and auditors get [[placeholders]].
    if not personal_data or dbmod.PiiSessionLocal is None or not actor.can_write():
        return b.no_identities

    def lookup(ids):
        ids = list(ids)
        with dbmod.PiiSessionLocal() as pii:
            rows = pii.scalars(select(m.PartyIdentity).where(m.PartyIdentity.party_id.in_(ids))).all()
            return {r.party_id: r for r in rows}

    return lookup


# --- request and response models ---------------------------------------------------------------

class _Req(BaseModel):
    model_config = {"extra": "forbid"}


class OwnerInvoiceRequest(_Req):
    """Charges of one unit to put on an invoice: charge_ids, or charges due between due_from
    and due_to (default: from issue_date and 92 days on) that are not invoiced yet."""

    unit_id: int
    charge_ids: list[int] | None = None
    due_from: date | None = None
    due_to: date | None = None
    issue_date: date | None = None
    include_billed: bool = False


class PaymentReminderRequest(_Req):
    unit_id: int
    as_of: date | None = None
    reminder_no: int = Field(1, ge=1, le=3)
    reminder_fee: Decimal | None = Field(None, ge=0, le=100, description="max. 100 kr. (renteloven § 9 b)")
    pay_within_days: int = Field(10, ge=1, le=60)


class SalesNoticeRequest(_Req):
    unit_id: int
    sale_id: int | None = Field(None, description="Default: the unit's latest agreed sale")
    as_of: date | None = None


class AgendaRequest(_Req):
    """A stored meeting (meeting_id), or a suggested agenda (association_id + meeting_date)."""

    meeting_id: int | None = None
    association_id: int | None = None
    meeting_type: s.MeetingType = "board"
    meeting_date: date | None = None
    suggest: bool = Field(True, description="Suggest items from the database when the meeting has none")


class MinutesRequest(_Req):
    meeting_id: int


class WorkOrderLetterRequest(_Req):
    work_order_id: int
    letter_date: date | None = None


class DeficitNoticeRequest(_Req):
    deficit_id: int
    letter_date: date | None = None


class DraftOut(BaseModel):
    kind: str = Field(description="pyabf.documents kind; also the 'kind' of a pyabf-doc data file")
    data: dict[str, Any]
    style: dict[str, Any]
    missing: list[str] = Field(description="Fields the database could not fill; [[...]] in the data")
    sources: dict[str, Any] = Field(description="Ids of the rows the draft was built from")


class RenderRequest(_Req):
    kind: Literal["invoice", "agenda", "minutes", "sales_notice", "notice"]
    data: dict[str, Any]
    style: dict[str, Any] = {}
    association_id: int | None = Field(None, description="Start from this association's house style")


# --- builders by template name -----------------------------------------------------------------

def _owner_invoice(db: Session, who: b.Identities, r: OwnerInvoiceRequest) -> b.Draft:
    charges = b.select_charges(db, r.unit_id, r.charge_ids, r.due_from, r.due_to, r.issue_date,
                               r.include_billed)
    return b.owner_invoice(db, who, r.unit_id, charges, r.issue_date)


TEMPLATES: dict[str, tuple[type[_Req], Any, str]] = {
    "owner-invoice": (OwnerInvoiceRequest, _owner_invoice,
                      "Invoice (opkrævning) to a unit's owners for its charges. Preview only: "
                      "POST /owner-invoices/issue assigns the number."),
    "payment-reminder": (PaymentReminderRequest,
                         lambda db, who, r: b.payment_reminder(db, who, r.unit_id, r.as_of, r.reminder_no,
                                                               r.reminder_fee, r.pay_within_days),
                         "Payment reminder (rykker) for a unit's overdue charges."),
    "sales-notice": (SalesNoticeRequest,
                     lambda db, who, r: b.sales_notice(db, who, r.unit_id, r.sale_id, r.as_of),
                     "Sales notice for a unit: facts, price from the agreed sale, monthly charge, "
                     "improvements and known defects."),
    "agenda": (AgendaRequest,
               lambda db, who, r: b.agenda(db, who, r.meeting_id, r.association_id, r.meeting_type,
                                           r.meeting_date, r.suggest),
               "Agenda of a meeting, or a suggested agenda from pending work orders, defects, "
               "sales, arrears and the budget."),
    "minutes": (MinutesRequest, lambda db, who, r: b.minutes(db, who, r.meeting_id),
                "Minutes of a meeting: attendance, decisions, votes, action items."),
    "work-order-letter": (WorkOrderLetterRequest,
                          lambda db, who, r: b.work_order_letter(db, who, r.work_order_id, r.letter_date),
                          "Letter about a work order / alteration request: approval, conditions, "
                          "rejection or information needed."),
    "deficit-notice": (DeficitNoticeRequest,
                       lambda db, who, r: b.deficit_notice(db, who, r.deficit_id, r.letter_date),
                       "Letter to a unit's owners about a defect, or a stairwell notice for a "
                       "common-area defect."),
}


def _build(fn, db, who, req) -> b.Draft:
    try:
        return fn(db, who, req)
    except b.BuildError as exc:
        raise HTTPException(exc.status, exc.message) from None


def _draft_out(d: b.Draft) -> DraftOut:
    return DraftOut(kind=d.kind, data=d.data, style=d.style, missing=d.missing, sources=d.sources)


def _file(kind: str, data: dict, style: dict, fmt: str, filename: str) -> Response:
    try:
        content, media = rendering.render(kind, data, style, fmt)
    except rendering.RenderingUnavailable as exc:
        raise HTTPException(501, str(exc)) from None
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, f"Cannot render: {exc}") from None
    except RuntimeError as exc:          # no PDF backend
        raise HTTPException(501, str(exc)) from None
    return Response(content, media_type=media,
                    headers={"Content-Disposition": f'inline; filename="{filename}.{fmt}"'})


def _register(name: str, req_model: type[_Req], fn: Any, summary: str) -> None:
    render_model = create_model(
        f"{req_model.__name__}Render", __base__=req_model,
        overrides=(dict[str, Any], Field(default_factory=dict,
                                         description="Merged into the data (dicts merge, lists replace)")),
        style=(dict[str, Any], Field(default_factory=dict, description="Merged into the house style")),
    )

    def prefill(body: req_model, db: Session = Depends(get_db),  # type: ignore[valid-type]
                who: b.Identities = Depends(get_identities)) -> DraftOut:
        return _draft_out(_build(fn, db, who, body))

    def render(body: render_model, format: Format = "pdf",  # type: ignore[valid-type]
               db: Session = Depends(get_db), who: b.Identities = Depends(get_identities)) -> Response:
        req = req_model(**body.model_dump(exclude={"overrides", "style"}, exclude_unset=True))
        draft = _build(fn, db, who, req)
        data = rendering.deep_merge(draft.data, body.overrides)
        style = rendering.deep_merge(draft.style, body.style)
        return _file(draft.kind, data, style, format, name)

    router.add_api_route(f"/{name}/prefill", prefill, methods=["POST"], response_model=DraftOut,
                         summary=f"Prefill: {summary}", name=f"prefill_{name}")
    router.add_api_route(f"/{name}", render, methods=["POST"], response_class=Response,
                         summary=f"Render: {summary}", name=f"render_{name}",
                         responses={200: {"content": {v: {} for v in rendering.FORMATS.values()}}})


@router.get("/templates")
def list_templates():
    """The document templates, what each builds and whether rendering is available."""
    return {"rendering_available": rendering.available(),
            "templates": {name: {"summary": summary,
                                 "request": req.model_json_schema()}
                          for name, (req, _, summary) in TEMPLATES.items()}}


@router.get("/style", response_model=dict[str, Any])
def get_style(association_id: int, db: Session = Depends(get_db)):
    """The association's house style: sender details plus its document_style overrides."""
    try:
        return b.house_style(db, association_id)
    except b.BuildError as exc:
        raise HTTPException(exc.status, exc.message) from None


@router.post("/render", response_class=Response,
             responses={200: {"content": {v: {} for v in rendering.FORMATS.values()}}})
def render_data(body: RenderRequest, format: Format = "pdf", db: Session = Depends(get_db)):
    """Render document data (e.g. an edited draft) in the house style."""
    style = b.house_style(db, body.association_id) if body.association_id else {}
    return _file(body.kind, body.data, rendering.deep_merge(style, body.style), format, body.kind)


for _name, (_req, _fn, _summary) in TEMPLATES.items():
    _register(_name, _req, _fn, _summary)


# --- owner invoices: issue with a gap-free number, list, re-render -------------------------------

@invoices.post("/issue", response_model=s.OwnerInvoiceOut, status_code=201)
def issue_owner_invoice(body: OwnerInvoiceRequest, db: Session = Depends(get_db),
                        who: b.Identities = Depends(get_identities)):
    """Create the invoice: next number in the association's series, charges linked to it.
    Fails with 409 if a charge is already on another invoice."""
    charges = b.select_charges(db, body.unit_id, body.charge_ids, body.due_from, body.due_to,
                               body.issue_date, include_billed=bool(body.charge_ids))
    draft = _build(lambda db, who, r: b.owner_invoice(db, who, body.unit_id, charges, body.issue_date),
                   db, who, body)
    unit = db.get(m.Unit, body.unit_id)
    issue = date.fromisoformat(draft.data["issue_date"])
    number = db.scalar(text("SELECT oa.next_number(:a, 'owner_invoice', :y)"),
                       {"a": unit.association_id, "y": issue.year})
    inv = m.OwnerInvoice(association_id=unit.association_id, unit_id=unit.id, invoice_no=number,
                         issue_date=issue, due_date=date.fromisoformat(draft.data["due_date"]))
    db.add(inv)
    db.flush()
    ids = [c.id for c in charges]
    linked = db.execute(update(m.Charge).where(m.Charge.id.in_(ids), m.Charge.owner_invoice_id.is_(None))
                        .values(owner_invoice_id=inv.id)).rowcount
    if linked != len(ids):
        db.rollback()      # also rolls back the number, so the series has no gap
        raise HTTPException(409, "Some charges are already on another invoice")
    db.commit()
    db.refresh(inv)
    return inv


@invoices.get("", response_model=list[s.OwnerInvoiceOut])
def list_owner_invoices(association_id: int | None = None, unit_id: int | None = None,
                        status: str | None = None, db: Session = Depends(get_db),
                        limit: int = Query(100, le=1000), offset: int = 0):
    stmt = select(m.OwnerInvoice)
    for col, val in ((m.OwnerInvoice.association_id, association_id), (m.OwnerInvoice.unit_id, unit_id),
                     (m.OwnerInvoice.status, status)):
        if val is not None:
            stmt = stmt.where(col == val)
    return db.scalars(stmt.order_by(m.OwnerInvoice.id).limit(limit).offset(offset)).all()


@invoices.get("/{invoice_id}", response_model=s.OwnerInvoiceOut)
def get_owner_invoice(invoice_id: int, db: Session = Depends(get_db)):
    return _get_or_404(db, m.OwnerInvoice, invoice_id)


@invoices.patch("/{invoice_id}", response_model=s.OwnerInvoiceOut)
def patch_owner_invoice(invoice_id: int, body: s.OwnerInvoicePatch, db: Session = Depends(get_db)):
    """Cancel an invoice (its charges are released for a new one) or attach the sent PDF."""
    inv = _get_or_404(db, m.OwnerInvoice, invoice_id)
    changes = body.model_dump(exclude_unset=True)
    for key, value in changes.items():
        setattr(inv, key, value)
    if changes.get("status") == "cancelled":
        db.execute(update(m.Charge).where(m.Charge.owner_invoice_id == inv.id).values(owner_invoice_id=None))
    db.commit()
    db.refresh(inv)
    return inv


@invoices.get("/{invoice_id}/document", response_class=Response,
              responses={200: {"content": {v: {} for v in rendering.FORMATS.values()}}})
def owner_invoice_document(invoice_id: int, format: Format = "pdf", db: Session = Depends(get_db),
                           who: b.Identities = Depends(get_identities)):
    """Render an issued invoice again: same number, dates and charges."""
    inv = _get_or_404(db, m.OwnerInvoice, invoice_id)
    if not inv.charges:
        raise HTTPException(409, "The invoice has no charges (cancelled?)")
    draft = _build(lambda db, who, r: b.stored_owner_invoice(db, who, invoice_id), db, who, None)
    return _file(draft.kind, draft.data, draft.style, format, f"faktura-{inv.invoice_no}")


@invoices.get("/{invoice_id}/draft", response_model=DraftOut)
def owner_invoice_draft(invoice_id: int, db: Session = Depends(get_db),
                        who: b.Identities = Depends(get_identities)):
    return _draft_out(_build(lambda db, who, r: b.stored_owner_invoice(db, who, invoice_id), db, who, None))


routers = [router, invoices]
