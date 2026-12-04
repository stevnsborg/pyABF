"""Expenditure (invoices), owner charges (income), payments and receipts, budget."""

import calendar
from datetime import date
from decimal import ROUND_DOWN, Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .. import models as m
from .. import schemas as s
from ..crud import _get_or_404, crud_router
from ..db import get_db

fiscal_years = crud_router(m.FiscalYear, s.FiscalYearIn, s.FiscalYearOut, "/fiscal-years", "finance",
                           filters=("association_id",))
accounts = crud_router(m.Account, s.AccountIn, s.AccountOut, "/accounts", "finance",
                       filters=("association_id", "kind"))
counterparties = crud_router(m.Counterparty, s.CounterpartyIn, s.CounterpartyOut, "/counterparties",
                             "finance", filters=("association_id", "kind"))
documents = crud_router(m.Document, s.DocumentIn, s.DocumentOut, "/documents", "documents",
                        filters=("association_id", "kind"))
work_orders = crud_router(m.WorkOrder, s.WorkOrderIn, s.WorkOrderOut, "/work-orders", "work orders",
                          filters=("association_id", "unit_id", "status", "type"))
def _invoice_vat(db: Session, body: s.InvoiceIn) -> None:
    """VAT not given on the invoice or a line: the association's default rate (25 %)."""
    a = db.get(m.Association, body.association_id)
    if a is None:
        raise ValueError(f"Association {body.association_id} not found")
    body.fill_vat(a.default_vat_rate)


invoices = crud_router(m.Invoice, s.InvoiceIn, s.InvoiceOut, "/invoices", "finance",
                       filters=("association_id", "counterparty_id", "status", "work_order_id"),
                       nested={"lines": m.InvoiceLine}, prepare=_invoice_vat)
charges = crud_router(m.Charge, s.ChargeIn, s.ChargeOut, "/charges", "finance",
                      filters=("unit_id", "fiscal_year_id", "kind"))
payments = crud_router(m.Payment, s.PaymentIn, s.PaymentOut, "/payments", "finance",
                       filters=("association_id", "direction", "unit_id", "counterparty_id"),
                       nested={"allocations": m.PaymentAllocation})

extra = APIRouter(tags=["finance"])


# --- budget ---------------------------------------------------------------------------

@extra.put("/budget-lines", response_model=s.BudgetLineOut)
def upsert_budget_line(body: s.BudgetLineIn, db: Session = Depends(get_db)):
    obj = db.get(m.BudgetLine, (body.fiscal_year_id, body.account_id)) or m.BudgetLine(
        fiscal_year_id=body.fiscal_year_id, account_id=body.account_id)
    obj.amount = body.amount
    db.add(obj)
    db.commit()
    return obj


class BudgetVsActual(BaseModel):
    account_id: int
    number: str
    name: str
    kind: str
    budget: Decimal
    actual: Decimal
    difference: Decimal


@extra.get("/fiscal-years/{fy_id}/budget-vs-actual", response_model=list[BudgetVsActual])
def budget_vs_actual(fy_id: int, db: Session = Depends(get_db)):
    """Actual expense = invoice lines (excl. VAT) by invoice date; actual income = charges raised (excl. VAT)."""
    _get_or_404(db, m.FiscalYear, fy_id)
    rows = db.execute(text("""
        WITH fy AS (SELECT * FROM oa.fiscal_year WHERE id = :fy),
        spent AS (
            SELECT l.account_id, sum(l.amount_excl_vat) AS amt
            FROM oa.invoice_line l
            JOIN oa.invoice i ON i.id = l.invoice_id
            JOIN fy ON i.association_id = fy.association_id
                   AND i.issue_date BETWEEN fy.start_date AND fy.end_date
            WHERE i.status <> 'cancelled'
            GROUP BY l.account_id),
        raised AS (
            SELECT account_id, sum(amount) AS amt FROM oa.charge WHERE fiscal_year_id = :fy
            GROUP BY account_id)
        SELECT a.id AS account_id, a.number, a.name, a.kind,
               coalesce(b.amount, 0)                                       AS budget,
               coalesce(sp.amt, 0) + coalesce(r.amt, 0)                    AS actual,
               coalesce(sp.amt, 0) + coalesce(r.amt, 0) - coalesce(b.amount, 0) AS difference
        FROM oa.account a
        JOIN fy ON fy.association_id = a.association_id
        LEFT JOIN oa.budget_line b ON b.fiscal_year_id = fy.id AND b.account_id = a.id
        LEFT JOIN spent sp  ON sp.account_id = a.id
        LEFT JOIN raised r  ON r.account_id = a.id
        WHERE b.amount IS NOT NULL OR sp.amt IS NOT NULL OR r.amt IS NOT NULL
        ORDER BY a.number
    """), {"fy": fy_id})
    return [r._mapping for r in rows]


# --- owner charges --------------------------------------------------------------------

def split_by_key(total: Decimal, keys: dict[int, Decimal]) -> dict[int, Decimal]:
    """Split `total` by weights, rounded to øre, remainder by largest fraction, so parts sum exactly."""
    weight = sum(keys.values())
    if weight <= 0:
        raise ValueError("allocation keys sum to zero")
    raw = {k: total * w / weight for k, w in keys.items()}
    parts = {k: v.quantize(Decimal("0.01"), rounding=ROUND_DOWN) for k, v in raw.items()}
    left = int((total - sum(parts.values())) * 100)
    for k in sorted(raw, key=lambda k: raw[k] - parts[k], reverse=True)[:left]:
        parts[k] += Decimal("0.01")
    return parts


@extra.post("/charges/generate", response_model=list[s.ChargeOut], status_code=201)
def generate_charges(body: s.ChargeGenerate, db: Session = Depends(get_db)):
    """Raise a fiscal year's charges for every active unit, split by fordelingstal.
    `annual_amount` is excl. VAT; VAT is added at `vat_rate` (default: the association's, 25 %)."""
    fy: m.FiscalYear = _get_or_404(db, m.FiscalYear, body.fiscal_year_id)
    if fy.association_id != body.association_id or fy.closed:
        raise HTTPException(409, "Fiscal year is closed or belongs to another association")
    units = db.scalars(select(m.Unit).where(m.Unit.association_id == body.association_id,
                                            m.Unit.active)).all()
    if not units:
        raise HTTPException(422, "No active units")
    per_unit = split_by_key(body.annual_amount, {u.id: u.allocation_numerator for u in units})

    months = 12 // body.instalments
    created = []
    for unit_id, annual in per_unit.items():
        instalments = split_by_key(annual, dict.fromkeys(range(body.instalments), Decimal(1)))
        for i, amount in instalments.items():
            y, mo = divmod(fy.start_date.month - 1 + i * months, 12)
            start = date(fy.start_date.year + y, mo + 1, 1)
            ey, emo = divmod(mo + months - 1, 12)
            end_year, end_month = start.year + ey, emo + 1
            end = date(end_year, end_month, calendar.monthrange(end_year, end_month)[1])
            if amount == 0:
                continue
            created.append(m.Charge(unit_id=unit_id, fiscal_year_id=fy.id, account_id=body.account_id,
                                    kind=body.kind, period_start=start, period_end=end,
                                    due_date=start.replace(day=body.due_day), amount=amount,
                                    description=body.description,
                                    **({"vat_rate": body.vat_rate} if body.vat_rate is not None else {})))
    db.add_all(created)
    db.commit()
    return created


@extra.get("/reports/balances", response_model=list[s.UnitBalance])
def balances(association_id: int, only_overdue: bool = False, db: Session = Depends(get_db)):
    """Charged, paid and outstanding per unit (restancer)."""
    sql = """SELECT b.* FROM oa.v_unit_balance b JOIN oa.unit u ON u.id = b.unit_id
             WHERE u.association_id = :a""" + (" AND b.overdue > 0" if only_overdue else "")
    return [r._mapping for r in db.execute(text(sql + " ORDER BY b.unit_no"), {"a": association_id})]


class InvoiceStatus(BaseModel):
    invoice_id: int
    counterparty_id: int
    invoice_no: str
    issue_date: date
    due_date: date | None
    amount_total: Decimal
    paid: Decimal
    open_amount: Decimal
    lines_balance: bool


@extra.get("/reports/open-invoices", response_model=list[InvoiceStatus])
def open_invoices(association_id: int, db: Session = Depends(get_db)):
    rows = db.execute(text("""SELECT * FROM oa.v_invoice_status
                              WHERE association_id = :a AND open_amount <> 0
                              ORDER BY due_date NULLS LAST"""), {"a": association_id})
    return [r._mapping for r in rows]


routers = [extra, fiscal_years, accounts, counterparties, documents, work_orders, invoices, charges, payments]
