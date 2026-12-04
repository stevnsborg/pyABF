"""Turn database rows into the data of a document.

Each builder returns a :class:`Draft`: the document's fields in the data format of
``pyabf.documents`` (the same as a ``pyabf-doc`` TOML data file), the house style built from the
association, the list of fields it could not fill (``missing``) and the ids it used (``sources``).
A value that is missing from the database appears in the data as ``[[...]]``, so a rendered
draft shows the gap instead of inventing it.

Personal data: names, postal addresses and e-mails only come through ``Identities``, a lookup
that the API backs with the separate pii connection. Without it the builders still work and
write placeholders such as ``[[ejer af lejl. 3B]]``.

This module does not import pyabf; rendering is in :mod:`.rendering`.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from .. import models as m
from .texts import fmt_date, fmt_money, fmt_pct, fmt_period, texts

Identities = Callable[[Iterable[uuid.UUID]], dict[uuid.UUID, Any]]
RECURRING_CHARGES = ("common_charge", "reserve_fund", "heating_aconto", "water_aconto")


class BuildError(Exception):
    """The document cannot be built (unknown id, nothing to bill ...)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class Draft:
    kind: str                          # pyabf document kind
    data: dict[str, Any]
    style: dict[str, Any]
    missing: list[str] = field(default_factory=list)
    sources: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        self.data = _tidy(self.data)


def _tidy(value: Any) -> Any:
    """'... 1.234 kr..' -> '... 1.234 kr.' where an amount ends a sentence."""
    if isinstance(value, str):
        return value.replace("kr..", "kr.")
    if isinstance(value, dict):
        return {k: _tidy(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_tidy(v) for v in value]
    return value


def no_identities(_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Any]:
    return {}


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _get(db: Session, model: type, item_id: Any, what: str):
    obj = db.get(model, item_id)
    if obj is None:
        raise BuildError(404, f"{what} {item_id} not found")
    return obj


def _f(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _split_address(address: str | None) -> list[str]:
    if not address:
        return []
    parts = re.split(r"\n|,\s*(?=\d{4}\s)", address)       # newline, or ", 2100 København"
    return [p.strip() for p in parts if p.strip()]


def house_style(db: Session, association_id: int) -> dict[str, Any]:
    """HouseStyle fields from the association row, then its document_style overrides."""
    a: m.Association = _get(db, m.Association, association_id, "Association")
    style = {
        "name": a.name,
        "address_lines": _split_address(a.address),
        "cvr": a.cvr,
        "email": a.email,
        "phone": a.phone,
        "website": a.website,
        "bank_reg": a.bank_reg,
        "bank_account": a.bank_account,
    }
    style = {k: v for k, v in style.items() if v not in (None, [])}
    style.update(a.document_style or {})
    return style


def _lang(style: dict) -> str:
    return style.get("language", "da")


def _owners_on(db: Session, unit_id: int, on: date) -> list[m.Ownership]:
    return db.scalars(select(m.Ownership).where(
        m.Ownership.unit_id == unit_id, m.Ownership.valid_from <= on,
        (m.Ownership.valid_to.is_(None)) | (m.Ownership.valid_to > on),
    ).order_by(m.Ownership.share.desc(), m.Ownership.valid_from)).all()


def _names(who: Identities, party_ids: list[uuid.UUID]) -> dict[uuid.UUID, Any]:
    ids = [p for p in party_ids if p is not None]
    return who(ids) if ids else {}


def _name(idents: dict, party_id: uuid.UUID | None, fallback: str) -> str:
    ident = idents.get(party_id) if party_id else None
    return ident.full_name if ident is not None else fallback


def _recipient(db: Session, who: Identities, unit: m.Unit, on: date, t: dict,
               missing: list[str]) -> dict[str, Any]:
    """Current owner(s) of a unit as a pyabf Party: names joined, first postal address."""
    owners = _owners_on(db, unit.id, on)
    idents = _names(who, [o.party_id for o in owners])
    placeholder = f"[[{t['owner_of'].format(unit=unit.unit_no)}]]"
    if not owners:
        missing.append(f"recipient: no owner of unit {unit.unit_no} registered on {on}")
    elif not idents:
        missing.append("recipient: owner's name and address (identity store not available)")
    names = [idents[o.party_id].full_name for o in owners if o.party_id in idents]
    first = next((idents[o.party_id] for o in owners if o.party_id in idents), None)
    address = _split_address(first.postal_address) if first is not None else []
    if not address:
        address = _split_address(unit.address) or _split_address(_building_address(db, unit))
    party = {
        "name": f" {t['and']} ".join(names) if names else placeholder,
        "address_lines": address,
        "unit": unit.unit_no,
    }
    if first is not None and first.email:
        party["email"] = first.email
    return party


def _building_address(db: Session, unit: m.Unit) -> str | None:
    if unit.building_id is None:
        return None
    return db.get(m.Building, unit.building_id).address


def _unit_address(db: Session, unit: m.Unit) -> str | None:
    if unit.address:
        return unit.address
    base = _building_address(db, unit)
    if base is None:
        return None
    extra = " ".join(x for x in (unit.floor, unit.door) if x)
    return f"{base}, {extra}" if extra else base


def _allocated(db: Session, charge_ids: list[int]) -> dict[int, Decimal]:
    if not charge_ids:
        return {}
    rows = db.execute(text("""SELECT charge_id, sum(amount) FROM oa.payment_allocation
                              WHERE charge_id = ANY(:ids) GROUP BY charge_id"""), {"ids": charge_ids})
    return {cid: amt for cid, amt in rows}


def _charge_label(c: m.Charge, t: dict, lang: str) -> str:
    label = c.description or t["charge_kind"].get(c.kind, c.kind)
    return f"{label}, {fmt_period(c.period_start, c.period_end, lang)}"


def _fiscal_year(db: Session, association_id: int, on: date) -> m.FiscalYear | None:
    return db.scalars(select(m.FiscalYear).where(
        m.FiscalYear.association_id == association_id,
        m.FiscalYear.start_date <= on, m.FiscalYear.end_date >= on)).first()


def _contact(a: m.Association, t: dict) -> str | None:
    return t["board_contact"].format(email=a.email) if a.email else None


# ---------------------------------------------------------------------------
# Invoice to an owner (charges)
# ---------------------------------------------------------------------------

def select_charges(db: Session, unit_id: int, charge_ids: list[int] | None = None,
                   due_from: date | None = None, due_to: date | None = None,
                   issue_date: date | None = None, include_billed: bool = False) -> list[m.Charge]:
    """The charges an invoice covers: the given ids, or the unit's charges due in a window
    (default: from the issue date and 92 days on) that are not on an invoice yet."""
    stmt = select(m.Charge).where(m.Charge.unit_id == unit_id)
    if charge_ids:
        charges = db.scalars(stmt.where(m.Charge.id.in_(charge_ids))).all()
        if len(charges) != len(set(charge_ids)):
            raise BuildError(422, "Some charge_ids do not exist or belong to another unit")
    else:
        start = due_from or issue_date or date.today()
        end = due_to or start + timedelta(days=92)
        stmt = stmt.where(m.Charge.due_date >= start, m.Charge.due_date <= end)
        if not include_billed:
            stmt = stmt.where(m.Charge.owner_invoice_id.is_(None))
        charges = db.scalars(stmt).all()
    return sorted(charges, key=lambda c: (c.due_date, c.id))


def owner_invoice(db: Session, who: Identities, unit_id: int, charges: list[m.Charge],
                  issue_date: date | None = None, number: str | None = None,
                  due_date: date | None = None) -> Draft:
    """An invoice (opkrævning) to the unit's owners for the given charges."""
    unit: m.Unit = _get(db, m.Unit, unit_id, "Unit")
    a: m.Association = db.get(m.Association, unit.association_id)
    style = house_style(db, a.id)
    lang = _lang(style)
    t = texts(lang)
    if not charges:
        raise BuildError(422, f"No charges to invoice for unit {unit.unit_no}")
    issue = issue_date or date.today()
    missing: list[str] = []
    if number is None:
        missing.append("number: assigned when the invoice is issued (POST /owner-invoices/issue)")

    paid = _allocated(db, [c.id for c in charges])
    # Charges are excl. VAT with their own rate; payments already made are incl. VAT (no VAT).
    items = [{"description": _charge_label(c, t, lang), "quantity": 1, "unit_price": float(c.amount),
              "vat_rate": float(c.vat_rate)} for c in charges]
    already = sum(paid.values(), Decimal(0))
    if already:
        items.append({"description": t["already_paid"], "quantity": 1, "unit_price": -float(already),
                      "vat_rate": 0.0})

    earliest = min(c.due_date for c in charges)
    due = due_date or max(earliest, issue + timedelta(days=a.payment_days if earliest < issue else 0))

    # Arrears on other charges are mentioned, not added.
    other_overdue = db.execute(text("""
        SELECT coalesce(sum(c.amount_total - coalesce(p.paid, 0)), 0) FROM oa.charge c
        LEFT JOIN (SELECT charge_id, sum(amount) paid FROM oa.payment_allocation GROUP BY charge_id) p
               ON p.charge_id = c.id
        WHERE c.unit_id = :u AND c.due_date < :d AND NOT (c.id = ANY(:ids))
          AND c.amount_total > coalesce(p.paid, 0)"""),
        {"u": unit.id, "d": issue, "ids": [c.id for c in charges]}).scalar_one()
    notes = t["earlier_arrears"].format(amount=fmt_money(other_overdue, lang)) if other_overdue else None

    if not (a.bank_reg and a.bank_account):
        missing.append("style.bank_reg / bank_account: set them on the association")
    data = {
        "number": number or t["number_pending"],
        "issue_date": issue.isoformat(),
        "due_date": due.isoformat(),
        "vat_rate": float(a.default_vat_rate),
        "reference": f"{number} / {unit.unit_no}" if number else None,
        "recipient": _recipient(db, who, unit, issue, t, missing),
        "items": items,
        "notes": notes,
    }
    data = {k: v for k, v in data.items() if v is not None}
    return Draft("invoice", data, style, missing,
                 {"unit_id": unit.id, "charge_ids": [c.id for c in charges]})


def stored_owner_invoice(db: Session, who: Identities, invoice_id: int) -> Draft:
    """Rebuild an issued invoice from oa.owner_invoice (same number, dates and charges)."""
    inv: m.OwnerInvoice = _get(db, m.OwnerInvoice, invoice_id, "Owner invoice")
    draft = owner_invoice(db, who, inv.unit_id, list(inv.charges), inv.issue_date,
                          inv.invoice_no, inv.due_date)
    if inv.notes:
        draft.data["notes"] = "\n\n".join(x for x in (draft.data.get("notes"), inv.notes) if x)
    draft.sources["owner_invoice_id"] = inv.id
    return draft


# ---------------------------------------------------------------------------
# Payment reminder (rykker)
# ---------------------------------------------------------------------------

def payment_reminder(db: Session, who: Identities, unit_id: int, as_of: date | None = None,
                     reminder_no: int = 1, reminder_fee: Decimal | None = None,
                     pay_within_days: int = 10) -> Draft:
    unit: m.Unit = _get(db, m.Unit, unit_id, "Unit")
    a: m.Association = db.get(m.Association, unit.association_id)
    style = house_style(db, a.id)
    lang = _lang(style)
    t = texts(lang)
    today = as_of or date.today()
    charges = db.scalars(select(m.Charge).where(m.Charge.unit_id == unit.id,
                                                m.Charge.due_date < today)
                         .order_by(m.Charge.due_date, m.Charge.id)).all()
    paid = _allocated(db, [c.id for c in charges])
    overdue = [(c, paid.get(c.id, Decimal(0))) for c in charges
               if c.amount_total > paid.get(c.id, Decimal(0))]
    if not overdue:
        raise BuildError(422, f"Unit {unit.unit_no} has nothing overdue on {today}")
    deadline = today + timedelta(days=pay_within_days)
    missing: list[str] = []

    rows = [t["reminder_table"], "|---|---|--:|--:|--:|"]
    total = Decimal(0)
    for c, p in overdue:
        rest = c.amount_total - p
        total += rest
        rows.append(f"| {fmt_date(c.due_date, lang)} | {_charge_label(c, t, lang)} | "
                    f"{fmt_money(c.amount_total, lang)} | {fmt_money(p, lang)} | {fmt_money(rest, lang)} |")
    if reminder_fee:
        total += reminder_fee
        rows.append(f"| | {t['reminder_fee']} | | | {fmt_money(reminder_fee, lang)} |")
    rows.append(f"| | **{t['reminder_total']}** | | | **{fmt_money(total, lang)}** |")

    if a.bank_reg and a.bank_account:
        pay = t["reminder_pay"].format(reg=a.bank_reg, account=a.bank_account, unit=unit.unit_no)
    else:
        pay = "[[bank details]]"
        missing.append("bank details: set bank_reg / bank_account on the association")
    body = "\n\n".join([
        t["reminder_intro"].format(unit=unit.unit_no, deadline=fmt_date(deadline, lang)),
        "\n".join(rows), pay, t["reminder_close"]])
    title = t["reminder_title"] if reminder_no <= 1 else t["reminder_nth"].format(n=reminder_no)
    data = {
        "title": title,
        "date": today.isoformat(),
        "recipient": _recipient(db, who, unit, today, t, missing),
        "facts": {t["fact_unit"]: unit.unit_no,
                  t["fact_arrears"]: fmt_money(total, lang),
                  t["fact_deadline"]: fmt_date(deadline, lang)},
        "body": body,
    }
    return Draft("notice", data, style, missing,
                 {"unit_id": unit.id, "charge_ids": [c.id for c, _ in overdue]})


# ---------------------------------------------------------------------------
# Sales notice
# ---------------------------------------------------------------------------

def _valuation_report(db: Session, unit_id: int, sale: m.Sale | None, on: date) -> m.ValuationReport | None:
    """The final valuation report for the sale, else the unit's latest final report up to `on`."""
    stmt = select(m.ValuationReport).where(m.ValuationReport.unit_id == unit_id,
                                           m.ValuationReport.status == "final")
    order = (m.ValuationReport.report_date.desc(), m.ValuationReport.id.desc())
    if sale is not None:
        linked = db.scalars(stmt.where(m.ValuationReport.sale_id == sale.id).order_by(*order)).first()
        if linked is not None:
            return linked
    return db.scalars(stmt.where(m.ValuationReport.report_date <= on).order_by(*order)).first()


def _deduction(title: str, amount: Decimal, ref: str | None, t: dict) -> dict:
    d = {"description": title, "amount": float(amount)}
    if ref:
        d["reference"] = t["item_ref"].format(ref=ref)
    return d


def _valuation_text(db: Session, report: m.ValuationReport, t: dict, lang: str) -> str:
    out = t["valuation"].format(date=fmt_date(report.report_date, lang))
    if report.valuer_id is not None:
        out += t["valuation_by"].format(valuer=db.get(m.Counterparty, report.valuer_id).name)
    if report.reference:
        out += t["valuation_ref"].format(ref=report.reference)
    return out


def sales_notice(db: Session, who: Identities, unit_id: int, sale_id: int | None = None,
                 as_of: date | None = None) -> Draft:
    unit: m.Unit = _get(db, m.Unit, unit_id, "Unit")
    a: m.Association = db.get(m.Association, unit.association_id)
    utype: m.UnitType = db.get(m.UnitType, unit.unit_type_id)
    style = house_style(db, a.id)
    lang = _lang(style)
    t = texts(lang)
    today = as_of or date.today()
    missing: list[str] = []

    if sale_id is not None:
        sale = _get(db, m.Sale, sale_id, "Sale")
        if sale.unit_id != unit.id:
            raise BuildError(422, "The sale belongs to another unit")
    else:
        sale = db.scalars(select(m.Sale).where(m.Sale.unit_id == unit.id, m.Sale.status == "agreed")
                          .order_by(m.Sale.takeover_date.desc())).first()
    amounts: dict[str, Decimal] = {}
    if sale is not None:
        for amt in sale.amounts:
            amounts[amt.kind] = amounts.get(amt.kind, Decimal(0)) + amt.amount
    if "purchase_price" not in amounts:
        missing.append("share_value: no agreed sale with a purchase_price amount")

    # Improvements, chattels and deductions: the sale's amounts if it has them, else the
    # registered items of the unit's latest final valuation report.
    report = _valuation_report(db, unit.id, sale, today)
    report_items = [i for i in report.items if i.status == "registered"] if report else []
    deductions: list[dict] = []
    deduction_rows = [a for a in sale.amounts if a.kind == "deduction"] if sale is not None else []
    if deduction_rows:
        for a_ in deduction_rows:
            item = db.get(m.ValuationItem, a_.valuation_item_id) if a_.valuation_item_id else None
            deductions.append(_deduction(item.title if item else (a_.description or t["deduction"]),
                                         a_.amount, item.item_ref if item else None, t))
        covered = {db.get(m.ValuationItem, a_.valuation_item_id).deficit_id
                   for a_ in deduction_rows if a_.valuation_item_id}
    else:
        picked = [i for i in report_items if i.kind == "deduction"]
        deductions = [_deduction(i.title, i.amount, i.item_ref, t) for i in picked]
        covered = {i.deficit_id for i in picked}
    for kind, key in (("improvement", "improvements"), ("chattels", "chattels")):
        if key not in amounts:
            vals = [i.amount for i in report_items if i.kind == kind]
            if vals:
                amounts[key] = sum(vals, Decimal(0))
    if report is None:
        missing.append("deductions: no final valuation report for the unit (POST /valuation-reports)")

    # Monthly charge: recurring charges of the fiscal year that contains `as_of`, per month.
    monthly = None
    fy = _fiscal_year(db, a.id, today)
    if fy is not None:
        total = db.scalar(select(func.coalesce(func.sum(m.Charge.amount_total), 0)).where(
            m.Charge.unit_id == unit.id, m.Charge.fiscal_year_id == fy.id,
            m.Charge.kind.in_(RECURRING_CHARGES)))
        months = (fy.end_date.year - fy.start_date.year) * 12 + fy.end_date.month - fy.start_date.month + 1
        monthly = float(total) / months if total else None
    if monthly is None:
        missing.append("monthly_charge: no recurring charges in the current fiscal year")

    improvements = db.scalars(select(m.UnitImprovement).where(
        m.UnitImprovement.unit_id == unit.id, m.UnitImprovement.approved)
        .order_by(m.UnitImprovement.completed_date.desc())).all()
    highlights = [t["improvement_hl"].format(title=i.title, year=i.completed_date.year)
                  for i in improvements if (today - i.completed_date).days < 15 * 365]

    open_states = ("resolved", "wont_fix")
    unit_defs = db.scalars(select(m.Deficit).where(m.Deficit.unit_id == unit.id,
                                                   m.Deficit.status.not_in(open_states),
                                                   m.Deficit.id.not_in(covered - {None}))
                           .order_by(m.Deficit.identified_date)).all()
    disclosures = []
    for d in unit_defs:
        cost = t["deficit_cost"].format(amount=fmt_money(d.estimated_cost, lang, 0)) if d.estimated_cost else ""
        disclosures.append(t["deficit_unit"].format(title=d.title, component=d.component,
                                                    resp=t["responsibility"][d.responsibility], cost=cost))
    if unit.building_id is not None:
        common = db.scalars(select(m.Deficit).where(
            m.Deficit.building_id == unit.building_id, m.Deficit.unit_id.is_(None),
            m.Deficit.status.not_in(open_states), m.Deficit.severity.in_(("high", "critical")))).all()
        for d in common:
            due = t["deficit_due"].format(date=fmt_date(d.due_date, lang)) if d.due_date else ""
            disclosures.append(t["deficit_common"].format(title=d.title, component=d.component, due=due))

    description = t["unit_type"].format(code=utype.code, name=utype.name)
    if utype.description:
        description += " " + utype.description
    contact = _contact(a, t)
    if contact is None:
        missing.append("contact")
    missing += ["viewings", "deadline", "how_to_apply"]

    data = {
        "unit_number": unit.unit_no,
        "address": _unit_address(db, unit) or "[[address]]",
        "floor": unit.floor,
        "area": _f(sale.area_m2_at_sale if sale and sale.area_m2_at_sale else unit.area_m2),
        "rooms": unit.rooms if unit.rooms is not None else utype.rooms,
        "share_value": _f(amounts.get("purchase_price")),
        "improvements": _f(amounts.get("improvements", Decimal(0))),
        "chattels": _f(amounts.get("chattels", Decimal(0))),
        "deductions": deductions,
        "valuation": _valuation_text(db, report, t, lang) if report else None,
        "monthly_charge": round(monthly, 2) if monthly else None,
        "available_from": sale.takeover_date.isoformat() if sale else None,
        "viewings": ["[[viewing time]]"],
        "deadline": "[[deadline]]",
        "contact": contact or "[[contact]]",
        "description": description,
        "highlights": highlights,
        "disclosures": disclosures,
        "how_to_apply": "[[how to apply]]",
        "title": t["for_sale"],
        "price_label": t["price_label"],
        "price_note": "",
        "date": today.isoformat(),
    }
    if sale is None:
        missing.append("available_from: no agreed sale")
    data = {k: v for k, v in data.items() if v is not None}
    return Draft("sales_notice", data, style, missing,
                 {"unit_id": unit.id, "sale_id": sale.id if sale else None,
                  "improvement_ids": [i.id for i in improvements],
                  "deficit_ids": [d.id for d in unit_defs],
                  "valuation_report_id": report.id if report else None})


# ---------------------------------------------------------------------------
# Agenda: from a meeting, or suggested from the state of the database
# ---------------------------------------------------------------------------

@dataclass
class SuggestedItem:
    title: str
    kind: str | None = None
    duration: int | None = None
    description: str | None = None
    work_order_id: int | None = None
    deficit_id: int | None = None
    sale_id: int | None = None
    sub_items: list[SuggestedItem] = field(default_factory=list)


def suggest_agenda_items(db: Session, association_id: int, on: date,
                         meeting_type: str = "board", language: str = "da") -> list[SuggestedItem]:
    """Agenda items from what is pending in the database on `on`."""
    t = texts(language)
    if meeting_type in ("general", "extraordinary"):
        items = [SuggestedItem(title, kind) for title, kind in t["general_items"]]
        if meeting_type == "extraordinary":
            items = [items[0], items[4], items[-1]]
        return items

    items = [SuggestedItem(t["item_approve"], "decision", 5)]

    # Finance
    lines = []
    fy = _fiscal_year(db, association_id, on)
    if fy is not None:
        rows = db.execute(text("""
            SELECT a.name, b.amount AS budget, coalesce(sum(l.amount_excl_vat), 0) AS actual
            FROM oa.budget_line b JOIN oa.account a ON a.id = b.account_id
            LEFT JOIN oa.invoice_line l ON l.account_id = a.id
            LEFT JOIN oa.invoice i ON i.id = l.invoice_id AND i.status <> 'cancelled'
                 AND i.issue_date BETWEEN :s AND :e
            WHERE b.fiscal_year_id = :fy AND a.kind = 'expense' AND b.amount > 0
            GROUP BY a.name, b.amount"""), {"fy": fy.id, "s": fy.start_date, "e": fy.end_date}).all()
        elapsed = max(0.0, min(1.0, (on - fy.start_date).days / ((fy.end_date - fy.start_date).days + 1)))
        dev = sorted(rows, key=lambda r: float(r.actual) / float(r.budget) - elapsed, reverse=True)[:3]
        if dev:
            budget_lines = ", ".join(t["finance_budget_line"].format(
                name=r.name, pct=fmt_pct(float(r.actual) / float(r.budget), language)) for r in dev)
            lines.append(t["finance_budget"].format(fy=fy.label, lines=budget_lines))
    inv = db.execute(text("""SELECT count(*), coalesce(sum(open_amount), 0) FROM oa.v_invoice_status
                             WHERE association_id = :a AND open_amount > 0"""), {"a": association_id}).one()
    if inv[0]:
        lines.append(t["finance_invoices"].format(n=inv[0], amount=fmt_money(inv[1], language, 0)))
    arr = db.execute(text("""
        SELECT count(*), coalesce(sum(o), 0) FROM (
            SELECT c.unit_id, sum(c.amount_total - coalesce(p.paid, 0)) o FROM oa.charge c
            JOIN oa.unit u ON u.id = c.unit_id AND u.association_id = :a
            LEFT JOIN (SELECT charge_id, sum(amount) paid FROM oa.payment_allocation GROUP BY charge_id) p
                   ON p.charge_id = c.id
            WHERE c.due_date < :d AND c.amount_total > coalesce(p.paid, 0) GROUP BY c.unit_id) x"""),
        {"a": association_id, "d": on}).one()
    if arr[0]:
        lines.append(t["finance_arrears"].format(n=arr[0], amount=fmt_money(arr[1], language, 0)))
    items.append(SuggestedItem(t["item_finance"], "orientation", 15,
                               "\n".join(f"- {x}" for x in lines) or None))

    # Changes of ownership
    sales = db.execute(select(m.Sale, m.Unit.unit_no).join(m.Unit, m.Unit.id == m.Sale.unit_id).where(
        m.Unit.association_id == association_id, m.Sale.status == "agreed")
        .order_by(m.Sale.takeover_date)).all()
    if sales:
        items.append(SuggestedItem(t["item_sales"], "orientation", 5, sub_items=[
            SuggestedItem(t["sale_line"].format(unit=no, date=fmt_date(s.takeover_date, language)),
                          sale_id=s.id) for s, no in sales]))

    # Work orders waiting for the board
    waiting = db.execute(select(m.WorkOrder, m.Unit.unit_no).outerjoin(m.Unit, m.Unit.id == m.WorkOrder.unit_id)
                         .where(m.WorkOrder.association_id == association_id,
                                m.WorkOrder.status.in_(("received", "under_review", "info_requested",
                                                        "quote_requested")))
                         .order_by(m.WorkOrder.received_date)).all()
    if waiting:
        subs = []
        for wo, no in waiting:
            where = t["unit_short"].format(unit=no) if no else t["common_area"]
            cost = t["wo_cost"].format(amount=fmt_money(wo.est_cost, language, 0)) if wo.est_cost else ""
            subs.append(SuggestedItem(t["wo_line"].format(ref=wo.ref, where=where, title=wo.title) + cost,
                                      work_order_id=wo.id))
        items.append(SuggestedItem(t["item_work_orders"], "decision", 5 + 5 * len(subs), sub_items=subs))

    # Serious open deficits
    defs = db.execute(text("""
        SELECT d.id, d.title, d.component, u.unit_no, b.name AS building FROM oa.deficit d
        LEFT JOIN oa.unit u ON u.id = d.unit_id
        LEFT JOIN oa.building b ON b.id = coalesce(d.building_id, u.building_id)
        WHERE coalesce(u.association_id, b.association_id) = :a
          AND d.status IN ('open','planned') AND d.severity IN ('high','critical')
        ORDER BY d.severity DESC, d.identified_date"""), {"a": association_id}).all()
    if defs:
        subs = [SuggestedItem(t["deficit_line"].format(
            where=t["unit_short"].format(unit=d.unit_no) if d.unit_no else (d.building or t["common_area"]),
            title=d.title, component=d.component), deficit_id=d.id) for d in defs]
        items.append(SuggestedItem(t["item_deficits"], "discussion", 10, sub_items=subs))

    items.append(SuggestedItem(t["item_aob"], None, 10))
    return items


def _suggested_to_data(items: list[SuggestedItem]) -> list[dict]:
    out = []
    for it in items:
        d = {"title": it.title, "kind": it.kind, "duration": it.duration, "description": it.description,
             "sub_items": [{"title": s.title} for s in it.sub_items]}
        out.append({k: v for k, v in d.items() if v not in (None, [])})
    return out


def _board_on(db: Session, association_id: int, on: date) -> list[m.BoardMembership]:
    order = ["chair", "vice_chair", "treasurer", "secretary", "member", "alternate"]
    rows = db.scalars(select(m.BoardMembership).where(
        m.BoardMembership.association_id == association_id, m.BoardMembership.valid_from <= on,
        (m.BoardMembership.valid_to.is_(None)) | (m.BoardMembership.valid_to > on))).all()
    return sorted(rows, key=lambda b: order.index(b.role))


def _meeting_items(db: Session, meeting_id: int) -> list[tuple[m.MeetingItem, list[m.MeetingItem]]]:
    rows = db.scalars(select(m.MeetingItem).where(m.MeetingItem.meeting_id == meeting_id)
                      .order_by(m.MeetingItem.position)).all()
    tops = [r for r in rows if r.parent_id is None]
    return [(top, [r for r in rows if r.parent_id == top.id]) for top in tops]


def agenda(db: Session, who: Identities, meeting_id: int | None = None,
           association_id: int | None = None, meeting_type: str = "board",
           meeting_date: date | None = None, suggest: bool = True) -> Draft:
    """Agenda of a stored meeting, or a suggested agenda for a new one."""
    meeting = _get(db, m.Meeting, meeting_id, "Meeting") if meeting_id is not None else None
    if meeting is None and association_id is None:
        raise BuildError(422, "Give meeting_id, or association_id for a suggested agenda")
    assoc_id = meeting.association_id if meeting else association_id
    a: m.Association = _get(db, m.Association, assoc_id, "Association")
    style = house_style(db, a.id)
    lang = _lang(style)
    t = texts(lang)
    mtype = meeting.meeting_type if meeting else meeting_type
    on = meeting.meeting_date if meeting else (meeting_date or date.today())
    missing: list[str] = []
    sources: dict[str, Any] = {"meeting_id": meeting.id if meeting else None}

    board = _board_on(db, a.id, on)
    presenters = []
    stored = _meeting_items(db, meeting.id) if meeting else []
    presenters = [top.presenter_party for top, _ in stored]
    idents = _names(who, [b.party_id for b in board] + presenters)

    if stored:
        items = []
        for top, subs in stored:
            d = {"title": top.title, "description": top.description, "kind": top.kind,
                 "presenter": _name(idents, top.presenter_party, None) if top.presenter_party else None,
                 "duration": top.duration_minutes,
                 "sub_items": [{k: v for k, v in {"title": s.title, "description": s.description}.items() if v}
                               for s in subs]}
            items.append({k: v for k, v in d.items() if v not in (None, [])})
        sources["meeting_item_ids"] = [top.id for top, _ in stored]
    elif suggest:
        suggested = suggest_agenda_items(db, a.id, on, mtype, lang)
        items = _suggested_to_data(suggested)
        missing.append("items: suggested from the database; review them or store them with "
                       "POST /meetings/{id}/items/suggest")
    else:
        items = []
        missing.append("items")

    if mtype in ("general", "extraordinary"):
        invited = [t["all_owners"]]
    else:
        invited = [f"{_name(idents, b.party_id, '[[?]]')} ({t['board_roles'][b.role]})" for b in board]
        if not board:
            missing.append("invited: no board members registered (POST /board-memberships)")
        elif not idents:
            missing.append("invited: names (identity store not available)")

    data = {
        "meeting_type": mtype,
        "title": meeting.title if meeting else None,
        "date": on.isoformat(),
        "start_time": meeting.start_time.strftime("%H:%M") if meeting and meeting.start_time else None,
        "end_time": meeting.end_time.strftime("%H:%M") if meeting and meeting.end_time else None,
        "place": (meeting.place if meeting else None) or "[[place]]",
        "sent_date": meeting.notice_sent_date.isoformat() if meeting and meeting.notice_sent_date else None,
        "intro": meeting.intro if meeting else None,
        "invited": invited,
        "items": items,
        "contact": (meeting.contact if meeting else None) or _contact(a, t),
    }
    if data["place"] == "[[place]]":
        missing.append("place")
    if data["start_time"] is None:
        missing.append("start_time")
    data = {k: v for k, v in data.items() if v not in (None, [])}
    return Draft("agenda", data, style, missing, sources)


# ---------------------------------------------------------------------------
# Minutes
# ---------------------------------------------------------------------------

def minutes(db: Session, who: Identities, meeting_id: int) -> Draft:
    meeting: m.Meeting = _get(db, m.Meeting, meeting_id, "Meeting")
    a: m.Association = db.get(m.Association, meeting.association_id)
    style = house_style(db, a.id)
    lang = _lang(style)
    t = texts(lang)
    missing: list[str] = []

    att = db.scalars(select(m.MeetingAttendance).where(m.MeetingAttendance.meeting_id == meeting.id)
                     .order_by(m.MeetingAttendance.id)).all()
    stored = _meeting_items(db, meeting.id)
    actions = db.scalars(select(m.ActionItem).join(m.MeetingItem, m.MeetingItem.id == m.ActionItem.meeting_item_id)
                         .where(m.MeetingItem.meeting_id == meeting.id).order_by(m.ActionItem.id)).all()
    board = {b.party_id: b.role for b in _board_on(db, a.id, meeting.meeting_date)}
    party_ids = [x.party_id for x in att] + [x.proxy_holder_party for x in att] + [x.owner_party for x in actions]
    idents = _names(who, party_ids)
    if any(party_ids) and not idents:
        missing.append("names (identity store not available)")
    units = {u.id: u.unit_no for u in db.scalars(select(m.Unit).where(m.Unit.association_id == a.id))}

    def label(x: m.MeetingAttendance) -> str:
        if x.counterparty_id is not None:
            base = db.get(m.Counterparty, x.counterparty_id).name
        else:
            base = _name(idents, x.party_id, "[[?]]")
        extra = []
        role = t["meeting_roles"].get(x.role) or (t["board_roles"][board[x.party_id]]
                                                  if x.party_id in board else "")
        if role and x.role not in ("chair", "minute_taker"):
            extra.append(role)
        if x.represents_unit_id:
            extra.append(t["for_unit"].format(unit=units.get(x.represents_unit_id, "?")))
        if x.attendance == "proxy":
            extra.append(t["proxy"].format(holder=_name(idents, x.proxy_holder_party, "[[?]]")))
        return f"{base} ({', '.join(extra)})" if extra else base

    guests = ("administrator", "auditor", "guest")
    present = [label(x) for x in att if x.attendance in ("present", "proxy") and x.role not in guests]
    absent = [label(x) for x in att if x.attendance == "absent"]
    also = [label(x) for x in att if x.attendance == "present" and x.role in guests]
    chair = next((x for x in att if x.role == "chair"), None)
    taker = next((x for x in att if x.role == "minute_taker"), None)
    if not att:
        missing.append("present: no attendance registered")

    def one(it: m.MeetingItem, needs_decision: bool) -> dict:
        d = {"title": it.title, "notes": it.notes, "decision": it.decision,
             "votes_for": it.votes_for, "votes_against": it.votes_against,
             "votes_abstain": it.votes_abstain, "majority": it.majority}
        if needs_decision and not it.decision:
            d["decision"] = "[[decision?]]"
            missing.append(f"decision for item '{it.title}'")
        return {k: v for k, v in d.items() if v is not None}

    items = []
    for top, subs in stored:
        # A decision item with sub-items is decided per sub-item (one proposal, one decision).
        decide = top.kind == "decision"
        d = one(top, decide and not subs)
        if subs:
            d["sub_items"] = [one(sub, decide or sub.kind == "decision") for sub in subs]
        items.append(d)
    if not stored:
        missing.append("items: the meeting has no items")

    next_meeting = db.scalars(select(m.Meeting).where(
        m.Meeting.association_id == a.id, m.Meeting.meeting_type == meeting.meeting_type,
        m.Meeting.meeting_date > meeting.meeting_date, m.Meeting.status != "cancelled")
        .order_by(m.Meeting.meeting_date)).first()

    if meeting.meeting_type in ("general", "extraordinary"):
        chair_role = t["meeting_roles"]["chair"]
        signers = [f"{label(chair)}, {chair_role}" if chair else f"[[?]], {chair_role}"]
    else:
        signers = [f"{_name(idents, x.party_id, '[[?]]')}, {t['board_roles'][board[x.party_id]]}"
                   for x in att if x.party_id in board and x.attendance == "present"]

    data = {
        "meeting_type": meeting.meeting_type,
        "title": meeting.title,
        "date": meeting.meeting_date.isoformat(),
        "start_time": meeting.start_time.strftime("%H:%M") if meeting.start_time else None,
        "end_time": meeting.end_time.strftime("%H:%M") if meeting.end_time else None,
        "place": meeting.place,
        "present": present,
        "absent": absent,
        "also_present": also,
        "chair": label(chair) if chair else None,
        "minute_taker": label(taker) if taker else None,
        "quorum": meeting.quorum,
        "items": items,
        "actions": [{k: v for k, v in {"action": x.title,
                                       "owner": _name(idents, x.owner_party, None) if x.owner_party else None,
                                       "due": x.due_date.isoformat() if x.due_date else None}.items()
                     if v is not None} for x in actions],
        "next_meeting": next_meeting.meeting_date.isoformat() if next_meeting else None,
        "signatures": signers,
    }
    if meeting.meeting_type in ("general", "extraordinary") and not meeting.quorum:
        missing.append("quorum")
    data = {k: v for k, v in data.items() if v not in (None, [])}
    return Draft("minutes", data, style, missing,
                 {"meeting_id": meeting.id, "meeting_item_ids": [t_.id for t_, _ in stored],
                  "action_item_ids": [x.id for x in actions]})


# ---------------------------------------------------------------------------
# Letters: work-order decision, deficit notice
# ---------------------------------------------------------------------------

def work_order_letter(db: Session, who: Identities, work_order_id: int, on: date | None = None) -> Draft:
    """Letter to the person who asked: approval, conditions, rejection or request for information."""
    wo: m.WorkOrder = _get(db, m.WorkOrder, work_order_id, "Work order")
    a: m.Association = db.get(m.Association, wo.association_id)
    style = house_style(db, a.id)
    lang = _lang(style)
    t = texts(lang)
    today = on or date.today()
    missing: list[str] = []
    unit = db.get(m.Unit, wo.unit_id) if wo.unit_id else None

    if wo.requested_by_party is not None:
        idents = _names(who, [wo.requested_by_party])
        ident = idents.get(wo.requested_by_party)
        if ident is None:
            missing.append("recipient: requester's name (identity store not available)")
        recipient = {"name": ident.full_name if ident else "[[requester]]",
                     "address_lines": (_split_address(ident.postal_address) if ident else [])
                     or (_split_address(_unit_address(db, unit)) if unit else [])}
        if unit:
            recipient["unit"] = unit.unit_no
    elif unit is not None:
        recipient = _recipient(db, who, unit, today, t, missing)
    else:
        recipient = None
        missing.append("recipient: the work order has no requester or unit")

    title = t["wo_title"].get(wo.status, t["wo_title_default"]).format(title=wo.title)
    body = t["wo_body"].get(wo.status) or t["wo_body_default"].format(
        status=t["status"].get(wo.status, wo.status))
    if "[[" in body:
        missing.append("body: " + body[body.index("[["):body.index("]]") + 2])
    if wo.next_action:
        body += "\n\n" + t["wo_next"].format(text=wo.next_action)
    facts = {t["fact_case"]: wo.ref}
    if unit:
        facts[t["fact_unit"]] = unit.unit_no
    if wo.approval_ref:
        facts[t["fact_decision"]] = wo.approval_ref
    elif wo.status.startswith("approved") or wo.status == "rejected":
        missing.append("approval_ref: the board decision the letter refers to")
    if wo.payer:
        facts[t["fact_payer"]] = t["payer"][wo.payer]
    data = {"title": title, "date": today.isoformat(), "recipient": recipient, "facts": facts, "body": body}
    data = {k: v for k, v in data.items() if v is not None}
    return Draft("notice", data, style, missing, {"work_order_id": wo.id})


def deficit_notice(db: Session, who: Identities, deficit_id: int, on: date | None = None) -> Draft:
    """Letter to the unit's owners about a defect, or a stairwell notice for a common-area defect."""
    d: m.Deficit = _get(db, m.Deficit, deficit_id, "Deficit")
    unit = db.get(m.Unit, d.unit_id) if d.unit_id else None
    building = db.get(m.Building, d.building_id or (unit.building_id if unit else None)) \
        if (d.building_id or (unit and unit.building_id)) else None
    assoc_id = unit.association_id if unit else building.association_id
    a: m.Association = db.get(m.Association, assoc_id)
    style = house_style(db, a.id)
    lang = _lang(style)
    t = texts(lang)
    today = on or date.today()
    missing: list[str] = []

    facts = {t["fact_what"]: f"{d.title} ({d.component})"}
    if unit is not None:
        recipient = _recipient(db, who, unit, today, t, missing)
        facts[t["fact_where"]] = t["unit_short"].format(unit=unit.unit_no)
        key = "deficit_body_owner" if d.responsibility == "owner" else "deficit_body_assoc"
        body = t[key].format(unit=unit.unit_no, source=t["source"].get(d.source, d.source))
    else:
        recipient = None
        facts[t["fact_where"]] = building.address or building.name
        body = t["deficit_body_common"].format(component=d.component)
    if d.description:
        body += "\n\n" + d.description
    facts[t["fact_severity"]] = t["severity"][d.severity]
    facts[t["fact_resp"]] = t["responsibility"][d.responsibility]
    if d.due_date:
        facts[t["fact_when"]] = fmt_date(d.due_date, lang)
    elif d.responsibility == "owner":
        missing.append("due_date: by when the owner must fix it")
    if d.estimated_cost and d.responsibility in ("owner", "shared"):
        facts[t["fact_cost"]] = fmt_money(d.estimated_cost, lang, 0)
    data = {"title": t["deficit_title"].format(title=d.title), "date": today.isoformat(),
            "recipient": recipient, "facts": facts, "body": body}
    data = {k: v for k, v in data.items() if v is not None}
    return Draft("notice", data, style, missing, {"deficit_id": d.id})
