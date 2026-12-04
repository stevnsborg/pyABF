"""Expenses organised against the budget: budget with monthly phasing, budget report (to date,
committed, available, forecast, status) rolled up the chart of accounts, month by month view,
expense breakdowns and next year's budget.

Sign convention: budget and actual amounts are positive for both income and expenses, as in
/fiscal-years/{id}/budget-vs-actual. A positive `forecast_variance` is favourable (more income or
less expense than budgeted).

Actuals come from one of two bases:
  documents  purchase-invoice lines by invoice date (not cancelled) and owner charges by period
             start. An expense is counted excl. VAT if the association is VAT-registered,
             otherwise incl. VAT (VAT it can't deduct is a cost). Charges count excl. VAT.
  ledger     posted journal lines (closing entries left out), in the account's normal sign.
"""

import calendar
from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from .. import models as m
from .. import schemas as s
from ..crud import _get_or_404, crud_router
from ..db import get_db

router = APIRouter(tags=["budget"])
cost_centers = crud_router(m.CostCenter, s.CostCenterIn, s.CostCenterOut, "/cost-centers", "budget",
                           filters=("association_id", "active"))
ZERO = Decimal(0)
CENT = Decimal("0.01")
COMMITTED_STATUSES = ("approved", "approved_with_conditions", "ordered", "in_progress")
DEBIT_KINDS = ("expense", "asset")       # spending: more than budget is bad


def _q(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


# --- fiscal-year calendar --------------------------------------------------------------------

def months_of(fy: m.FiscalYear) -> list[tuple[date, date]]:
    """The fiscal year's months as (first day, last day), clipped to the year."""
    out, y, mo = [], fy.start_date.year, fy.start_date.month
    while date(y, mo, 1) <= fy.end_date:
        first = max(date(y, mo, 1), fy.start_date)
        last = min(date(y, mo, calendar.monthrange(y, mo)[1]), fy.end_date)
        out.append((first, last))
        y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
    return out


def _elapsed(first: date, last: date, as_of: date) -> Decimal:
    """Fraction of [first, last] that has passed at the end of `as_of`."""
    if as_of < first:
        return ZERO
    if as_of >= last:
        return Decimal(1)
    return Decimal((as_of - first).days + 1) / Decimal((last - first).days + 1)


def phase(fy: m.FiscalYear, amount: Decimal, periods: list[Decimal] | None) -> list[Decimal]:
    """A budget amount per month: the stored phasing, or evenly by day, rounded so it sums exactly."""
    months = months_of(fy)
    if periods:
        return list(periods)
    days = (fy.end_date - fy.start_date).days + 1
    parts = [_q(amount * ((last - first).days + 1) / days) for first, last in months]
    parts[-1] += amount - sum(parts, ZERO)
    return parts


def budget_to_date(fy: m.FiscalYear, monthly: list[Decimal], as_of: date) -> Decimal:
    return _q(sum((amt * _elapsed(f, l, as_of) for amt, (f, l) in zip(monthly, months_of(fy))), ZERO))


# --- budget ----------------------------------------------------------------------------------

def _budget_rows(db: Session, fy: m.FiscalYear) -> list[s.BudgetEntryOut]:
    periods: dict[int, dict[int, Decimal]] = defaultdict(dict)
    for p in db.scalars(select(m.BudgetLinePeriod).where(m.BudgetLinePeriod.fiscal_year_id == fy.id)):
        periods[p.account_id][p.period] = p.amount
    rows = db.execute(select(m.BudgetLine, m.Account).join(m.Account, m.Account.id == m.BudgetLine.account_id)
                      .where(m.BudgetLine.fiscal_year_id == fy.id).order_by(m.Account.number)).all()
    return [s.BudgetEntryOut(account_id=a.id, number=a.number, name=a.name, kind=a.kind, amount=b.amount,
                             notes=b.notes,
                             periods=[periods[a.id][k] for k in sorted(periods[a.id])] if a.id in periods else None)
            for b, a in rows]


def _budget_out(db: Session, fy: m.FiscalYear) -> s.BudgetOut:
    lines = _budget_rows(db, fy)
    inc = sum((l.amount for l in lines if l.kind == "income"), ZERO)
    exp = sum((l.amount for l in lines if l.kind == "expense"), ZERO)
    return s.BudgetOut(fiscal_year_id=fy.id, label=fy.label, months=len(months_of(fy)), lines=lines,
                       total_income=inc, total_expense=exp, result=inc - exp)


@router.get("/fiscal-years/{fy_id}/budget", response_model=s.BudgetOut)
def get_budget(fy_id: int, db: Session = Depends(get_db)):
    return _budget_out(db, _get_or_404(db, m.FiscalYear, fy_id))


def _open_year(db: Session, fy_id: int) -> m.FiscalYear:
    fy = _get_or_404(db, m.FiscalYear, fy_id)
    if fy.closed:
        raise HTTPException(409, f"Fiscal year {fy.label} is closed")
    return fy


def _write_budget(db: Session, fy: m.FiscalYear, lines: list[s.BudgetEntryIn], replace: bool) -> None:
    accounts = {a.id: a for a in db.scalars(select(m.Account).where(m.Account.association_id == fy.association_id))}
    n_months = len(months_of(fy))
    seen = set()
    for line in lines:
        if line.account_id not in accounts:
            raise HTTPException(422, f"Account {line.account_id} is not in this association")
        if line.account_id in seen:
            raise HTTPException(422, f"Account {accounts[line.account_id].number} is listed twice")
        seen.add(line.account_id)
        if line.periods is not None:
            if len(line.periods) != n_months:
                raise HTTPException(422, f"Account {accounts[line.account_id].number}: {len(line.periods)} "
                                         f"periods given, the fiscal year has {n_months} months")
            if sum(line.periods, ZERO) != line.amount:
                raise HTTPException(422, f"Account {accounts[line.account_id].number}: periods sum to "
                                         f"{sum(line.periods, ZERO)}, not {line.amount}")
    if replace:
        db.execute(delete(m.BudgetLine).where(m.BudgetLine.fiscal_year_id == fy.id,
                                              m.BudgetLine.account_id.not_in(seen or {0})))
    for line in lines:
        obj = db.get(m.BudgetLine, (fy.id, line.account_id)) or m.BudgetLine(fiscal_year_id=fy.id,
                                                                             account_id=line.account_id)
        obj.amount = line.amount
        if "notes" in line.model_fields_set:
            obj.notes = line.notes
        db.add(obj)
        db.flush()
        db.execute(delete(m.BudgetLinePeriod).where(m.BudgetLinePeriod.fiscal_year_id == fy.id,
                                                    m.BudgetLinePeriod.account_id == line.account_id))
        for i, amount in enumerate(line.periods or [], start=1):
            db.add(m.BudgetLinePeriod(fiscal_year_id=fy.id, account_id=line.account_id, period=i, amount=amount))
    db.commit()


@router.put("/fiscal-years/{fy_id}/budget", response_model=s.BudgetOut)
def put_budget(fy_id: int, body: s.BudgetIn, db: Session = Depends(get_db)):
    """Set the year's budget in one go, optionally phased by month (`periods`)."""
    fy = _open_year(db, fy_id)
    _write_budget(db, fy, body.lines, body.replace)
    return _budget_out(db, fy)


# --- actuals and commitments -----------------------------------------------------------------

def actuals(db: Session, fy: m.FiscalYear, as_of: date, basis: str) -> dict[int, Decimal]:
    if basis == "ledger":
        q = """SELECT account_id, sum(normal_amount) FROM oa.v_ledger_line
               WHERE fiscal_year_id = :fy AND entry_date <= :to AND NOT is_closing GROUP BY account_id"""
        return dict(db.execute(text(q), {"fy": fy.id, "to": as_of}).all())
    rows = db.execute(text("""
        WITH a AS (SELECT vat_registered FROM oa.association WHERE id = :a)
        SELECT account_id, sum(amt) FROM (
            SELECT l.account_id,
                   l.amount_excl_vat + CASE WHEN (SELECT vat_registered FROM a) THEN 0 ELSE l.vat_amount END AS amt
            FROM oa.invoice_line l JOIN oa.invoice i ON i.id = l.invoice_id
            WHERE i.association_id = :a AND i.status <> 'cancelled' AND i.issue_date BETWEEN :s AND :to
            UNION ALL
            SELECT account_id, amount FROM oa.charge WHERE fiscal_year_id = :fy AND period_start <= :to
        ) x GROUP BY account_id"""),
        {"a": fy.association_id, "fy": fy.id, "s": fy.start_date, "to": as_of})
    return dict(rows.all())


def commitments(db: Session, association_id: int, as_of: date) -> tuple[dict[int, Decimal], dict[int, list]]:
    """Approved work orders with a budget account: estimate - invoiced so far (not below zero)."""
    rows = db.execute(text("""
        SELECT w.id, w.ref, w.title, w.status, w.account_id, w.est_cost,
               coalesce((SELECT sum(l.amount_excl_vat + CASE WHEN a.vat_registered THEN 0 ELSE l.vat_amount END)
                         FROM oa.invoice i JOIN oa.invoice_line l ON l.invoice_id = i.id
                         WHERE i.work_order_id = w.id AND i.status <> 'cancelled'), 0) AS invoiced
        FROM oa.work_order w JOIN oa.association a ON a.id = w.association_id
        WHERE w.association_id = :a AND w.account_id IS NOT NULL AND w.est_cost IS NOT NULL
          AND w.status = ANY(:st) AND w.received_date <= :d
          AND coalesce(w.payer, 'association') IN ('association', 'shared')"""),
        {"a": association_id, "st": list(COMMITTED_STATUSES), "d": as_of}).all()
    total: dict[int, Decimal] = defaultdict(lambda: ZERO)
    detail: dict[int, list] = defaultdict(list)
    for r in rows:
        left = max(r.est_cost - r.invoiced, ZERO)
        if left:
            total[r.account_id] += left
            detail[r.account_id].append({"work_order_id": r.id, "ref": r.ref, "title": r.title,
                                         "status": r.status, "est_cost": r.est_cost, "invoiced": r.invoiced,
                                         "committed": left})
    return dict(total), dict(detail)


# --- budget report ---------------------------------------------------------------------------

class Figures(BaseModel):
    budget: Decimal = ZERO
    budget_to_date: Decimal = ZERO
    actual: Decimal = ZERO
    committed: Decimal = ZERO
    forecast: Decimal = ZERO

    def __add__(self, o: "Figures") -> "Figures":
        return Figures(**{k: getattr(self, k) + getattr(o, k) for k in Figures.model_fields})


class ReportRow(BaseModel):
    account_id: int
    number: str
    name: str
    kind: str
    parent_id: int | None
    level: int
    is_group: bool
    budget: Decimal
    budget_to_date: Decimal
    actual: Decimal
    committed: Decimal
    available: Decimal
    variance_to_date: Decimal
    utilisation: Decimal | None
    run_rate: Decimal | None
    forecast: Decimal
    forecast_variance: Decimal
    status: Literal["ok", "warning", "at_risk", "over", "unbudgeted", "short"]
    commitments: list[dict] = []


class KindTotal(BaseModel):
    kind: str
    budget: Decimal
    budget_to_date: Decimal
    actual: Decimal
    committed: Decimal
    forecast: Decimal


class BudgetReport(BaseModel):
    fiscal_year_id: int
    label: str
    as_of: date
    basis: str
    elapsed: Decimal
    rows: list[ReportRow]
    totals: list[KindTotal]
    result_budget: Decimal
    result_actual: Decimal
    result_forecast: Decimal
    flagged: int


def _row(a: m.Account, f: Figures, level: int, is_group: bool, elapsed: Decimal, warn_at: Decimal,
         detail: list) -> ReportRow:
    spending = a.kind in DEBIT_KINDS
    forecast = f.forecast
    variance = (f.budget - forecast) if spending else (forecast - f.budget)
    if spending:
        if f.budget <= 0 and (f.actual or f.committed):
            status = "unbudgeted"
        elif f.actual > f.budget:
            status = "over"
        elif forecast > f.budget:
            status = "at_risk"
        elif f.budget > 0 and f.actual + f.committed >= warn_at * f.budget:
            status = "warning"
        else:
            status = "ok"
    else:
        status = "short" if forecast < f.budget else "ok"
    return ReportRow(
        account_id=a.id, number=a.number, name=a.name, kind=a.kind, parent_id=a.parent_id, level=level,
        is_group=is_group, **f.model_dump(exclude={"forecast"}),
        available=f.budget - f.actual - f.committed,
        variance_to_date=f.actual - f.budget_to_date,
        utilisation=(f.actual / f.budget).quantize(Decimal("0.0001")) if f.budget else None,
        run_rate=_q(f.actual / elapsed) if elapsed > 0 else None,
        forecast=forecast, forecast_variance=variance, status=status, commitments=detail)


def forecast_of(f: Figures) -> Decimal:
    """Year-end figure for one account. What is still to come is the budget not yet used, counting
    spending ahead of plan as timing (a premium paid in January) and behind plan as a saving;
    for spending, at least what is committed."""
    still = max(f.budget - max(f.actual, f.budget_to_date), ZERO)
    return f.actual + max(f.committed, still)


def build_report(db: Session, fy: m.FiscalYear, as_of: date | None, basis: str,
                 warn_at: Decimal = Decimal("0.9"), with_commitments: bool = True) -> BudgetReport:
    as_of = min(max(as_of or date.today(), fy.start_date - timedelta(days=1)), fy.end_date)
    accounts = {a.id: a for a in db.scalars(select(m.Account).where(m.Account.association_id == fy.association_id))}
    budget = {l.account_id: l for l in _budget_rows(db, fy)}
    actual = actuals(db, fy, as_of, basis)
    committed, detail = commitments(db, fy.association_id, as_of) if with_commitments else ({}, {})

    own: dict[int, Figures] = {}
    for acc_id in set(budget) | set(actual) | set(committed):
        b = budget.get(acc_id)
        f = Figures(
            budget=b.amount if b else ZERO,
            budget_to_date=budget_to_date(fy, phase(fy, b.amount, b.periods), as_of) if b else ZERO,
            actual=actual.get(acc_id, ZERO), committed=committed.get(acc_id, ZERO))
        f.forecast = forecast_of(f)
        own[acc_id] = f

    children: dict[int | None, list[int]] = defaultdict(list)
    for a in accounts.values():
        parent = a.parent_id if a.parent_id in accounts else None
        children[parent].append(a.id)
    for ids in children.values():
        ids.sort(key=lambda i: accounts[i].number)

    rolled: dict[int, Figures] = {}

    def roll(i: int) -> Figures:
        f = own.get(i, Figures())
        for c in children.get(i, []):
            f = f + roll(c)
        rolled[i] = f
        return f

    for root in children[None]:
        roll(root)

    elapsed = _elapsed(fy.start_date, fy.end_date, as_of)
    rows: list[ReportRow] = []

    def walk(i: int, level: int):
        f = rolled[i]
        if any(getattr(f, k) for k in Figures.model_fields):
            kids = [c for c in children.get(i, []) if any(getattr(rolled[c], k) for k in Figures.model_fields)]
            rows.append(_row(accounts[i], f, level, bool(kids), elapsed, warn_at, detail.get(i, [])))
            for c in kids:
                walk(c, level + 1)

    for root in children[None]:
        walk(root, 0)

    totals = []
    for kind in ("income", "expense", "asset", "liability", "equity"):
        figs = [(accounts[i], f) for i, f in own.items() if accounts[i].kind == kind]
        if not figs:
            continue
        total = sum((f for _, f in figs), Figures())
        totals.append(KindTotal(kind=kind, **total.model_dump()))
    by = {t.kind: t for t in totals}
    zero = KindTotal(kind="", budget=ZERO, budget_to_date=ZERO, actual=ZERO, committed=ZERO, forecast=ZERO)
    inc, exp = by.get("income", zero), by.get("expense", zero)
    return BudgetReport(
        fiscal_year_id=fy.id, label=fy.label, as_of=as_of, basis=basis, elapsed=elapsed.quantize(Decimal("0.0001")),
        rows=rows, totals=totals, result_budget=inc.budget - exp.budget, result_actual=inc.actual - exp.actual,
        result_forecast=inc.forecast - exp.forecast,
        flagged=sum(1 for r in rows if not r.is_group and r.status != "ok"))


@router.get("/fiscal-years/{fy_id}/budget-report", response_model=BudgetReport)
def budget_report(fy_id: int, as_of: date | None = None,
                  basis: Literal["documents", "ledger"] = "documents",
                  warn_at: Decimal = Query(Decimal("0.9"), gt=0, le=1),
                  only_flagged: bool = False, db: Session = Depends(get_db)):
    """Budget, budget to date (phased), actual, committed (approved work orders not yet invoiced),
    available, forecast for the year and a status per account, rolled up the account tree.

    forecast: actual + what is still to come = max(committed, budget - max(actual, budget to date));
    a group's forecast is the sum of its accounts'. status: `over` (actual above budget), `at_risk`
    (forecast above budget), `warning` (actual + committed at `warn_at` of budget or more), `unbudgeted`, `short` (income forecast
    below budget), `ok`."""
    report = build_report(db, _get_or_404(db, m.FiscalYear, fy_id), as_of, basis, warn_at)
    if only_flagged:
        report.rows = [r for r in report.rows if not r.is_group and r.status != "ok"]
    return report


class MonthFigures(BaseModel):
    month: str
    budget: Decimal
    actual: Decimal
    cumulative_budget: Decimal
    cumulative_actual: Decimal


class MonthlyRow(BaseModel):
    account_id: int
    number: str
    name: str
    kind: str
    months: list[MonthFigures]


@router.get("/fiscal-years/{fy_id}/budget-report/monthly", response_model=list[MonthlyRow])
def budget_monthly(fy_id: int, basis: Literal["documents", "ledger"] = "documents",
                   kind: str | None = None, account_id: int | None = None, db: Session = Depends(get_db)):
    """Budget (phased) and actual per month and account, with running totals."""
    fy = _get_or_404(db, m.FiscalYear, fy_id)
    months = months_of(fy)
    budget = {l.account_id: l for l in _budget_rows(db, fy)}
    if basis == "ledger":
        q = """SELECT account_id, date_trunc('month', entry_date)::date AS mo, sum(normal_amount)
               FROM oa.v_ledger_line WHERE fiscal_year_id = :fy AND NOT is_closing GROUP BY 1, 2"""
    else:
        q = """SELECT account_id, mo, sum(amt) FROM (
                 SELECT l.account_id, date_trunc('month', i.issue_date)::date AS mo,
                        l.amount_excl_vat + CASE WHEN a.vat_registered THEN 0 ELSE l.vat_amount END AS amt
                 FROM oa.invoice_line l JOIN oa.invoice i ON i.id = l.invoice_id
                 JOIN oa.association a ON a.id = i.association_id
                 WHERE i.association_id = :a AND i.status <> 'cancelled' AND i.issue_date BETWEEN :s AND :e
                 UNION ALL
                 SELECT account_id, date_trunc('month', period_start)::date, amount
                 FROM oa.charge WHERE fiscal_year_id = :fy) x GROUP BY 1, 2"""
    act: dict[int, dict[date, Decimal]] = defaultdict(dict)
    for acc, mo, amt in db.execute(text(q), {"fy": fy.id, "a": fy.association_id,
                                             "s": fy.start_date, "e": fy.end_date}):
        act[acc][mo] = amt
    accounts = {a.id: a for a in db.scalars(select(m.Account).where(m.Account.association_id == fy.association_id))}
    out = []
    for acc_id in sorted(set(budget) | set(act), key=lambda i: accounts[i].number):
        a = accounts[acc_id]
        if (kind and a.kind != kind) or (account_id and acc_id != account_id):
            continue
        b = budget.get(acc_id)
        monthly = phase(fy, b.amount, b.periods) if b else [ZERO] * len(months)
        cb = ca = ZERO
        figs = []
        for (first, _), bud in zip(months, monthly):
            actual = act[acc_id].get(first.replace(day=1), ZERO)
            cb, ca = cb + bud, ca + actual
            figs.append(MonthFigures(month=first.strftime("%Y-%m"), budget=bud, actual=actual,
                                     cumulative_budget=cb, cumulative_actual=ca))
        out.append(MonthlyRow(account_id=a.id, number=a.number, name=a.name, kind=a.kind, months=figs))
    return out


# --- expense breakdown -----------------------------------------------------------------------

class ExpenseGroup(BaseModel):
    key: str | None
    label: str
    amount_excl_vat: Decimal
    vat_amount: Decimal
    amount_total: Decimal
    cost: Decimal
    lines: int
    invoices: int
    share: Decimal


GROUPS = {
    "account": ("a.number", "a.number || ' ' || a.name"),
    "counterparty": ("i.counterparty_id::text", "cp.name"),
    "month": ("to_char(i.issue_date, 'YYYY-MM')", "to_char(i.issue_date, 'YYYY-MM')"),
    "cost_center": ("cc.code", "coalesce(cc.code || ' ' || cc.name, 'Uden omkostningssted')"),
    "work_order": ("w.ref", "coalesce(w.ref || ' ' || w.title, 'Uden arbejdsordre')"),
    "unit": ("u.unit_no", "coalesce('Lejl. ' || u.unit_no, 'Fællesudgift')"),
    "status": ("i.status", "i.status"),
}


@router.get("/fiscal-years/{fy_id}/expenses", response_model=list[ExpenseGroup])
def expenses(fy_id: int, group_by: Literal["account", "counterparty", "month", "cost_center", "work_order",
                                           "unit", "status"] = "account",
             account_id: int | None = None, counterparty_id: int | None = None,
             cost_center_id: int | None = None, work_order_id: int | None = None,
             date_from: date | None = None, date_to: date | None = None, db: Session = Depends(get_db)):
    """The year's purchase-invoice lines (not cancelled) on expense accounts, grouped. `cost` is
    what the expense costs the association: excl. VAT if VAT-registered, else incl. VAT."""
    fy = _get_or_404(db, m.FiscalYear, fy_id)
    key, label = GROUPS[group_by]
    rows = db.execute(text(f"""
        SELECT {key} AS key, {label} AS label,
               sum(l.amount_excl_vat) AS amount_excl_vat, sum(l.vat_amount) AS vat_amount,
               sum(l.amount_excl_vat + l.vat_amount) AS amount_total,
               sum(l.amount_excl_vat + CASE WHEN asn.vat_registered THEN 0 ELSE l.vat_amount END) AS cost,
               count(*) AS lines, count(DISTINCT i.id) AS invoices
        FROM oa.invoice_line l
        JOIN oa.invoice i       ON i.id = l.invoice_id
        JOIN oa.association asn ON asn.id = i.association_id
        JOIN oa.account a       ON a.id = l.account_id
        JOIN oa.counterparty cp ON cp.id = i.counterparty_id
        LEFT JOIN oa.cost_center cc ON cc.id = l.cost_center_id
        LEFT JOIN oa.work_order w   ON w.id = i.work_order_id
        LEFT JOIN oa.unit u         ON u.id = l.unit_id
        WHERE i.association_id = :a AND i.status <> 'cancelled' AND a.kind = 'expense'
          AND i.issue_date BETWEEN :f AND :t
          AND (CAST(:acc AS bigint) IS NULL OR l.account_id = :acc)
          AND (CAST(:cp AS bigint) IS NULL OR i.counterparty_id = :cp)
          AND (CAST(:cc AS bigint) IS NULL OR l.cost_center_id = :cc)
          AND (CAST(:wo AS bigint) IS NULL OR i.work_order_id = :wo)
        GROUP BY 1, 2 ORDER BY cost DESC, 1"""),
        {"a": fy.association_id, "f": max(date_from or fy.start_date, fy.start_date),
         "t": min(date_to or fy.end_date, fy.end_date), "acc": account_id, "cp": counterparty_id,
         "cc": cost_center_id, "wo": work_order_id}).all()
    total = sum((r.cost for r in rows), ZERO)
    return [ExpenseGroup(**r._mapping, share=(r.cost / total).quantize(Decimal("0.0001")) if total else ZERO)
            for r in rows]


# --- next year's budget ----------------------------------------------------------------------

@router.post("/fiscal-years/{fy_id}/budget/roll-forward", response_model=s.BudgetOut, status_code=201)
def roll_forward(fy_id: int, body: s.BudgetRollForward, db: Session = Depends(get_db)):
    """Make this year's budget from another year's budget, actual or forecast, adjusted by
    inflation (or a rate per account) and rounded. Phasing is not copied."""
    fy = _open_year(db, fy_id)
    src = _get_or_404(db, m.FiscalYear, body.source_fiscal_year_id)
    if src.association_id != fy.association_id or src.id == fy.id:
        raise HTTPException(422, "The source must be another fiscal year of the same association")
    if not body.replace and db.scalar(select(m.BudgetLine.account_id)
                                      .where(m.BudgetLine.fiscal_year_id == fy.id).limit(1)):
        raise HTTPException(409, f"Fiscal year {fy.label} already has a budget; set replace to overwrite it")
    if body.basis == "budget":
        base = {l.account_id: l.amount for l in _budget_rows(db, src)}
    else:
        report = build_report(db, src, None if body.basis == "forecast" else src.end_date, "documents",
                              with_commitments=body.basis == "forecast")
        base = {r.account_id: (r.forecast if body.basis == "forecast" else r.actual)
                for r in report.rows if not r.is_group}
        accounts = {a.id: a for a in db.scalars(select(m.Account).where(m.Account.association_id == fy.association_id))}
        base = {i: v for i, v in base.items() if accounts[i].kind in ("income", "expense")}
    lines = []
    for acc_id, amount in base.items():
        rate = body.account_rates.get(acc_id, body.inflation_rate)
        new = (amount * (1 + rate) / body.round_to).quantize(Decimal(1), rounding=ROUND_HALF_UP) * body.round_to
        lines.append(s.BudgetEntryIn(account_id=acc_id, amount=_q(new)))
    _write_budget(db, fy, lines, replace=True)
    return _budget_out(db, fy)


routers = [router, cost_centers]
