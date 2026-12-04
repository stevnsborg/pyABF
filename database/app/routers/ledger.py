"""General ledger: settings, journal entries, posting of documents, statements and year-end close."""

from datetime import date, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .. import ledger as gl
from .. import models as m
from .. import schemas as s
from ..crud import _get_or_404
from ..db import get_db

router = APIRouter(tags=["ledger"])
ZERO = Decimal(0)
BALANCE_KINDS = ("asset", "liability", "equity")


# --- settings ----------------------------------------------------------------------------------

SETTING_KINDS = {
    "bank_account_id": "asset", "receivable_account_id": "asset", "payable_account_id": "liability",
    "vat_input_account_id": "asset", "vat_output_account_id": "liability",
    "retained_earnings_account_id": "equity",
}

DEFAULT_ACCOUNTS = [   # number, name, kind, setting
    ("5800", "Bank", "asset", "bank_account_id"),
    ("5600", "Tilgodehavender hos ejere", "asset", "receivable_account_id"),
    ("5700", "Købsmoms", "asset", "vat_input_account_id"),
    ("7000", "Overført resultat", "equity", "retained_earnings_account_id"),
    ("8100", "Leverandørgæld", "liability", "payable_account_id"),
    ("8200", "Salgsmoms", "liability", "vat_output_account_id"),
]


@router.get("/ledger/settings/{association_id}", response_model=s.LedgerSettingOut)
def get_settings(association_id: int, db: Session = Depends(get_db)):
    return _get_or_404(db, m.LedgerSetting, association_id)


@router.put("/ledger/settings", response_model=s.LedgerSettingOut)
def put_settings(body: s.LedgerSettingIn, db: Session = Depends(get_db)):
    _get_or_404(db, m.Association, body.association_id)
    for name, kind in SETTING_KINDS.items():
        if (acc_id := getattr(body, name)) is None:
            continue
        acc = db.get(m.Account, acc_id)
        if acc is None or acc.association_id != body.association_id:
            raise HTTPException(422, f"{name}: account {acc_id} not found in this association")
        if acc.kind != kind:
            raise HTTPException(422, f"{name}: account {acc.number} is {acc.kind}, expected {kind}")
    obj = db.get(m.LedgerSetting, body.association_id) or m.LedgerSetting(association_id=body.association_id)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(obj, k, v)
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


@router.post("/ledger/settings/{association_id}/defaults", response_model=s.LedgerSettingOut)
def default_settings(association_id: int, db: Session = Depends(get_db)):
    """Create the balance-sheet accounts the posting rules need (bank, receivables, VAT, payables,
    retained earnings) where the association has none with that number, and use them in the
    settings that are still empty."""
    _get_or_404(db, m.Association, association_id)
    obj = db.get(m.LedgerSetting, association_id) or m.LedgerSetting(association_id=association_id)
    for number, name, kind, setting in DEFAULT_ACCOUNTS:
        if getattr(obj, setting) is not None:
            continue
        acc = db.scalar(select(m.Account).where(m.Account.association_id == association_id,
                                                m.Account.number == number))
        if acc is None:
            acc = m.Account(association_id=association_id, number=number, name=name, kind=kind)
            db.add(acc)
            db.flush()
        elif acc.kind != kind:
            raise HTTPException(409, f"Account {number} exists as {acc.kind}; set {setting} yourself")
        setattr(obj, setting, acc.id)
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


# --- journal entries ---------------------------------------------------------------------------

@router.get("/journal-entries", response_model=list[s.JournalEntryOut])
def list_entries(association_id: int, fiscal_year_id: int | None = None, status: str | None = None,
                 source_type: str | None = None, account_id: int | None = None,
                 date_from: date | None = None, date_to: date | None = None,
                 limit: int = Query(200, le=2000), offset: int = 0, db: Session = Depends(get_db)):
    q = select(m.JournalEntry).where(m.JournalEntry.association_id == association_id)
    if fiscal_year_id is not None:
        q = q.where(m.JournalEntry.fiscal_year_id == fiscal_year_id)
    if status is not None:
        q = q.where(m.JournalEntry.status == status)
    if source_type is not None:
        q = q.where(m.JournalEntry.source_type == source_type)
    if date_from is not None:
        q = q.where(m.JournalEntry.entry_date >= date_from)
    if date_to is not None:
        q = q.where(m.JournalEntry.entry_date <= date_to)
    if account_id is not None:
        q = q.where(m.JournalEntry.id.in_(select(m.JournalLine.entry_id)
                                          .where(m.JournalLine.account_id == account_id)))
    q = q.order_by(m.JournalEntry.entry_date, m.JournalEntry.entry_no.nulls_last(), m.JournalEntry.id)
    return db.scalars(q.limit(limit).offset(offset)).all()


@router.get("/journal-entries/{entry_id}", response_model=s.JournalEntryOut)
def get_entry(entry_id: int, db: Session = Depends(get_db)):
    return _get_or_404(db, m.JournalEntry, entry_id)


@router.post("/journal-entries", response_model=s.JournalEntryOut, status_code=201)
def create_entry(body: s.JournalEntryIn, db: Session = Depends(get_db)):
    """A manual entry (or opening balances). Posted at once unless `post` is false."""
    _get_or_404(db, m.Association, body.association_id)
    lines = [gl.Line(**l.model_dump()) for l in body.lines]
    entry = gl.create_entry(db, association_id=body.association_id, entry_date=body.entry_date,
                            description=body.description, lines=lines, source_type=body.source_type,
                            document_id=body.document_id, post=body.post)
    db.commit()
    db.refresh(entry)
    return entry


@router.post("/journal-entries/{entry_id}/post", response_model=s.JournalEntryOut)
def post_entry(entry_id: int, db: Session = Depends(get_db)):
    _get_or_404(db, m.JournalEntry, entry_id)
    db.execute(text("SELECT oa.post_journal_entry(:id)"), {"id": entry_id})
    db.commit()
    entry = db.get(m.JournalEntry, entry_id)
    db.refresh(entry)
    return entry


@router.post("/journal-entries/{entry_id}/reverse", response_model=s.JournalEntryOut, status_code=201)
def reverse(entry_id: int, body: s.ReverseIn | None = None, db: Session = Depends(get_db)):
    """Correct a posted entry: a new entry with debit and credit swapped."""
    body = body or s.ReverseIn()
    entry = _get_or_404(db, m.JournalEntry, entry_id)
    if entry.source_type == "closing":
        raise HTTPException(409, "Reopen the fiscal year to reverse its closing entry")
    rev = gl.reverse_entry(db, entry, body.entry_date, body.description)
    db.commit()
    db.refresh(rev)
    return rev


@router.delete("/journal-entries/{entry_id}", status_code=204)
def delete_draft(entry_id: int, db: Session = Depends(get_db)):
    entry = _get_or_404(db, m.JournalEntry, entry_id)
    if entry.status == "posted":
        raise HTTPException(409, "A posted entry cannot be deleted; reverse it")
    db.delete(entry)
    db.commit()


@router.post("/ledger/post-documents")
def post_documents(body: s.PostDocumentsIn, db: Session = Depends(get_db)):
    """Post invoices, owner charges and payments not yet in the ledger, and reverse and re-post
    those changed, cancelled or deleted since they were posted. `dry_run` shows what would happen."""
    _get_or_404(db, m.Association, body.association_id)
    start = end = None
    if body.fiscal_year_id is not None:
        fy = _get_or_404(db, m.FiscalYear, body.fiscal_year_id)
        if fy.association_id != body.association_id:
            raise HTTPException(422, "Fiscal year belongs to another association")
        start, end = fy.start_date, fy.end_date
    if body.up_to is not None:
        end = min(end, body.up_to) if end else body.up_to
    result = gl.sync_documents(db, body.association_id, body.kinds, start, end)
    if body.dry_run:
        db.rollback()
        for e in result["posted"]:
            e["entry_id"] = e["entry_no"] = None
    else:
        db.commit()
    return {"dry_run": body.dry_run, **result}


# --- reports -----------------------------------------------------------------------------------

def _fy(db: Session, fy_id: int) -> m.FiscalYear:
    return _get_or_404(db, m.FiscalYear, fy_id)


def _accounts(db: Session, association_id: int) -> dict[int, m.Account]:
    return {a.id: a for a in db.scalars(select(m.Account).where(m.Account.association_id == association_id))}


def _normal(kind: str, dc: Decimal) -> Decimal:
    """Debit-minus-credit in the account's normal sign."""
    return dc if kind in ("asset", "expense") else -dc


class TrialBalanceRow(BaseModel):
    account_id: int | None
    number: str
    name: str
    kind: str
    opening: Decimal
    debit: Decimal
    credit: Decimal
    closing: Decimal
    normal_closing: Decimal


class TrialBalance(BaseModel):
    fiscal_year_id: int
    as_of: date
    rows: list[TrialBalanceRow]
    total_debit: Decimal
    total_credit: Decimal
    balanced: bool


@router.get("/ledger/trial-balance", response_model=TrialBalance)
def trial_balance(fiscal_year_id: int, as_of: date | None = None, include_closing: bool = True,
                  db: Session = Depends(get_db)):
    """Råbalance: opening balance, debits and credits in the year, closing balance per account.
    Balances are debit - credit; `normal_closing` has the account's normal sign. Opening balances
    are carried for balance-sheet accounts; a result of earlier years that were not closed is shown
    on its own row."""
    fy = _fy(db, fiscal_year_id)
    as_of = min(as_of or fy.end_date, fy.end_date)
    rows = db.execute(text("""
        SELECT account_id, account_kind,
               coalesce(sum(amount) FILTER (WHERE entry_date < :start), 0)                AS before,
               coalesce(sum(debit)  FILTER (WHERE entry_date >= :start), 0)               AS debit,
               coalesce(sum(credit) FILTER (WHERE entry_date >= :start), 0)               AS credit
        FROM oa.v_ledger_line
        WHERE association_id = :a AND entry_date <= :to AND (:closing OR NOT is_closing)
        GROUP BY account_id, account_kind"""),
        {"a": fy.association_id, "start": fy.start_date, "to": as_of, "closing": include_closing}).all()
    accounts = _accounts(db, fy.association_id)
    out, unclosed = [], ZERO
    for r in rows:
        opening = r.before if r.account_kind in BALANCE_KINDS else ZERO
        if r.account_kind not in BALANCE_KINDS:
            unclosed += r.before
        if opening == 0 and r.debit == 0 and r.credit == 0:
            continue
        a = accounts[r.account_id]
        closing = opening + r.debit - r.credit
        out.append(TrialBalanceRow(account_id=a.id, number=a.number, name=a.name, kind=a.kind, opening=opening,
                                   debit=r.debit, credit=r.credit, closing=closing,
                                   normal_closing=_normal(a.kind, closing)))
    if unclosed:
        out.append(TrialBalanceRow(account_id=None, number="", name="Resultat af tidligere år, ikke afsluttet",
                                   kind="equity", opening=unclosed, debit=ZERO, credit=ZERO, closing=unclosed,
                                   normal_closing=-unclosed))
    out.sort(key=lambda r: (r.number == "", r.number))
    td = sum((r.debit + max(r.opening, ZERO) for r in out), ZERO)
    tc = sum((r.credit + max(-r.opening, ZERO) for r in out), ZERO)
    return TrialBalance(fiscal_year_id=fy.id, as_of=as_of, rows=out, total_debit=td, total_credit=tc,
                        balanced=sum((r.closing for r in out), ZERO) == 0)


class LedgerLine(BaseModel):
    entry_id: int
    entry_no: str
    entry_date: date
    description: str
    source_type: str
    source_id: int | None
    debit: Decimal
    credit: Decimal
    balance: Decimal


class AccountLedger(BaseModel):
    account_id: int
    number: str
    name: str
    kind: str
    date_from: date
    date_to: date
    opening: Decimal
    lines: list[LedgerLine]
    closing: Decimal


@router.get("/ledger/accounts/{account_id}", response_model=AccountLedger)
def account_ledger(account_id: int, date_from: date, date_to: date, db: Session = Depends(get_db)):
    """Kontokort: every posting on one account with a running balance in the account's normal sign.
    For income and expense accounts the opening balance starts at the fiscal year's start."""
    a: m.Account = _get_or_404(db, m.Account, account_id)
    since = None
    if a.kind not in BALANCE_KINDS:
        since = db.scalar(select(m.FiscalYear.start_date).where(
            m.FiscalYear.association_id == a.association_id, m.FiscalYear.start_date <= date_from,
            m.FiscalYear.end_date >= date_from)) or date_from
    opening = db.scalar(text("""SELECT coalesce(sum(normal_amount), 0) FROM oa.v_ledger_line
                                WHERE account_id = :acc AND entry_date < :f
                                  AND (CAST(:since AS date) IS NULL OR entry_date >= :since)"""),
                        {"acc": account_id, "f": date_from, "since": since})
    balance, lines = opening, []
    for r in db.execute(text("""SELECT entry_id, entry_no, entry_date, coalesce(description, entry_description)
                                       AS description, source_type, source_id, debit, credit, normal_amount
                                FROM oa.v_ledger_line WHERE account_id = :acc AND entry_date BETWEEN :f AND :t
                                ORDER BY entry_date, entry_no, line_id"""),
                        {"acc": account_id, "f": date_from, "t": date_to}):
        balance += r.normal_amount
        lines.append(LedgerLine(**{k: v for k, v in r._mapping.items() if k != "normal_amount"},
                                balance=balance))
    return AccountLedger(account_id=a.id, number=a.number, name=a.name, kind=a.kind, date_from=date_from,
                         date_to=date_to, opening=opening, lines=lines, closing=balance)


class StatementLine(BaseModel):
    account_id: int | None
    number: str
    name: str
    amount: Decimal
    budget: Decimal | None = None
    variance: Decimal | None = None
    prior_year: Decimal | None = None


class StatementSection(BaseModel):
    kind: str
    lines: list[StatementLine]
    total: Decimal
    budget: Decimal | None = None
    prior_year: Decimal | None = None


class IncomeStatement(BaseModel):
    fiscal_year_id: int
    label: str
    date_from: date
    date_to: date
    income: StatementSection
    expense: StatementSection
    result: Decimal
    budget_result: Decimal
    prior_year_result: Decimal | None


def _pl_amounts(db: Session, association_id: int, start: date, end: date) -> dict[int, Decimal]:
    rows = db.execute(text("""SELECT account_id, sum(normal_amount) FROM oa.v_ledger_line
                              WHERE association_id = :a AND entry_date BETWEEN :s AND :e
                                AND account_kind IN ('income','expense') AND NOT is_closing
                              GROUP BY account_id"""), {"a": association_id, "s": start, "e": end})
    return dict(rows.all())


@router.get("/ledger/income-statement", response_model=IncomeStatement)
def income_statement(fiscal_year_id: int, as_of: date | None = None, db: Session = Depends(get_db)):
    """Resultatopgørelse from the ledger, with the year's budget and the prior year's figures.
    Positive amounts: income earned, expenses incurred. Variance is favourable when positive."""
    fy = _fy(db, fiscal_year_id)
    end = min(as_of or fy.end_date, fy.end_date)
    accounts = _accounts(db, fy.association_id)
    actual = _pl_amounts(db, fy.association_id, fy.start_date, end)
    budget = dict(db.execute(select(m.BudgetLine.account_id, m.BudgetLine.amount)
                             .where(m.BudgetLine.fiscal_year_id == fy.id)).all())
    prior_fy = db.scalar(select(m.FiscalYear).where(m.FiscalYear.association_id == fy.association_id,
                                                    m.FiscalYear.end_date < fy.start_date)
                         .order_by(m.FiscalYear.end_date.desc()).limit(1))
    prior = _pl_amounts(db, fy.association_id, prior_fy.start_date, prior_fy.end_date) if prior_fy else {}

    sections = {}
    for kind in ("income", "expense"):
        ids = sorted({i for i in (*actual, *budget, *prior) if accounts.get(i) and accounts[i].kind == kind},
                     key=lambda i: accounts[i].number)
        lines = []
        for i in ids:
            amt, bud = actual.get(i, ZERO), budget.get(i, ZERO)
            lines.append(StatementLine(account_id=i, number=accounts[i].number, name=accounts[i].name,
                                       amount=amt, budget=bud,
                                       variance=(amt - bud) if kind == "income" else (bud - amt),
                                       prior_year=prior.get(i, ZERO) if prior_fy else None))
        sections[kind] = StatementSection(
            kind=kind, lines=lines, total=sum((l.amount for l in lines), ZERO),
            budget=sum((l.budget for l in lines), ZERO),
            prior_year=sum((l.prior_year for l in lines), ZERO) if prior_fy else None)
    inc, exp = sections["income"], sections["expense"]
    return IncomeStatement(fiscal_year_id=fy.id, label=fy.label, date_from=fy.start_date, date_to=end,
                           income=inc, expense=exp, result=inc.total - exp.total,
                           budget_result=inc.budget - exp.budget,
                           prior_year_result=(inc.prior_year - exp.prior_year) if prior_fy else None)


class BalanceSheet(BaseModel):
    association_id: int
    as_of: date
    assets: StatementSection
    liabilities: StatementSection
    equity: StatementSection
    total_liabilities_and_equity: Decimal
    balanced: bool


@router.get("/ledger/balance-sheet", response_model=BalanceSheet)
def balance_sheet(association_id: int, as_of: date, db: Session = Depends(get_db)):
    """Balance: assets = liabilities + equity at a date. The result not yet closed into equity
    (the running year, and earlier years not closed) is shown as its own equity line."""
    _get_or_404(db, m.Association, association_id)
    accounts = _accounts(db, association_id)
    rows = dict(db.execute(text("""SELECT account_id, sum(normal_amount) FROM oa.v_ledger_line
                                   WHERE association_id = :a AND entry_date <= :d
                                   GROUP BY account_id"""), {"a": association_id, "d": as_of}).all())
    sections = {}
    for kind in BALANCE_KINDS:
        lines = [StatementLine(account_id=i, number=accounts[i].number, name=accounts[i].name, amount=amt)
                 for i, amt in sorted(rows.items(), key=lambda kv: accounts[kv[0]].number)
                 if accounts[i].kind == kind and amt != 0]
        if kind == "equity":
            result = (sum((a for i, a in rows.items() if accounts[i].kind == "income"), ZERO)
                      - sum((a for i, a in rows.items() if accounts[i].kind == "expense"), ZERO))
            if result:
                lines.append(StatementLine(account_id=None, number="", name="Resultat, ikke afsluttet",
                                           amount=result))
        sections[kind] = StatementSection(kind=kind, lines=lines, total=sum((l.amount for l in lines), ZERO))
    le = sections["liability"].total + sections["equity"].total
    return BalanceSheet(association_id=association_id, as_of=as_of, assets=sections["asset"],
                        liabilities=sections["liability"], equity=sections["equity"],
                        total_liabilities_and_equity=le, balanced=sections["asset"].total == le)


class VatReturn(BaseModel):
    association_id: int
    date_from: date
    date_to: date
    output_vat: Decimal
    input_vat: Decimal
    payable: Decimal


@router.get("/ledger/vat", response_model=VatReturn)
def vat_return(association_id: int, date_from: date, date_to: date, db: Session = Depends(get_db)):
    """Momsangivelse for a period: output VAT (salgsmoms) - input VAT (købsmoms) = VAT payable."""
    st = gl.settings(db, association_id)

    def moved(acc_id, sign):
        if acc_id is None:
            return ZERO
        return ZERO + sign * db.scalar(text("""SELECT coalesce(sum(amount), 0) FROM oa.v_ledger_line
                                        WHERE account_id = :acc AND entry_date BETWEEN :f AND :t"""),
                                {"acc": acc_id, "f": date_from, "t": date_to})
    out, inp = moved(st.vat_output_account_id, -1), moved(st.vat_input_account_id, 1)
    return VatReturn(association_id=association_id, date_from=date_from, date_to=date_to,
                     output_vat=out, input_vat=inp, payable=out - inp)


# --- year end ----------------------------------------------------------------------------------

@router.post("/fiscal-years/{fy_id}/close", response_model=s.FiscalYearOut)
def close_year(fy_id: int, body: s.FiscalYearCloseIn | None = None, db: Session = Depends(get_db)):
    """Årsafslutning: move the year's income and expense balances to retained earnings in a
    closing entry, then close the year (no more postings, no new charges)."""
    fy = _fy(db, fy_id)
    if fy.closed:
        raise HTTPException(409, f"Fiscal year {fy.label} is already closed")
    drafts = db.scalar(select(m.JournalEntry.id).where(m.JournalEntry.fiscal_year_id == fy.id,
                                                       m.JournalEntry.status == "draft").limit(1))
    if drafts:
        raise HTTPException(409, "Post or delete the year's draft entries first")
    st = gl.settings(db, fy.association_id)
    if st.retained_earnings_account_id is None:
        raise HTTPException(409, "No retained earnings account in the ledger settings")
    when = body.entry_date if body and body.entry_date else fy.end_date
    balances = db.execute(text("""SELECT account_id, sum(amount) FROM oa.v_ledger_line
                                  WHERE fiscal_year_id = :fy AND account_kind IN ('income','expense')
                                  GROUP BY account_id HAVING sum(amount) <> 0 ORDER BY account_id"""),
                          {"fy": fy.id}).all()
    if balances:
        lines = [l for acc, dc in balances for l in gl.signed(acc, -dc)]
        result = sum((dc for _, dc in balances), ZERO)     # debit - credit: negative = surplus
        lines += gl.signed(st.retained_earnings_account_id, result, description="Årets resultat")
        gl.create_entry(db, association_id=fy.association_id, entry_date=when,
                        description=f"Årsafslutning {fy.label}", lines=lines, source_type="closing")
    fy.closed = True
    db.commit()
    return fy


@router.post("/fiscal-years/{fy_id}/reopen", response_model=s.FiscalYearOut)
def reopen_year(fy_id: int, db: Session = Depends(get_db)):
    """Reopen a closed year (e.g. for the auditor's adjustments): its closing entry is reversed."""
    fy = _fy(db, fy_id)
    if not fy.closed:
        raise HTTPException(409, f"Fiscal year {fy.label} is not closed")
    fy.closed = False
    db.flush()
    closing = db.scalar(select(m.JournalEntry).where(m.JournalEntry.fiscal_year_id == fy.id,
                                                     m.JournalEntry.source_type == "closing",
                                                     m.JournalEntry.reversed_by_id.is_(None)))
    if closing is not None:
        gl.reverse_entry(db, closing, description=f"Genåbning af {fy.label}")
    db.commit()
    return fy


routers = [router]
