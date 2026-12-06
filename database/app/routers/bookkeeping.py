"""Bookkeeping: bank imports without duplicates, categorisation, the general ledger and reports.

Reading bank files, fingerprints, rules and the reports come from ``pyabf.bookkeeping`` (install
``pip install -e "..[excel]"``); without it these endpoints answer 501. Writing endpoints need the
board or administrator role.

    POST /accounts/default-chart          create the ABF chart of accounts for an association
    POST /categorization-rules/default    starting rules for common Danish payees
    POST /bank-imports                    upload an Excel/CSV bank export (dry_run=true to preview)
    GET  /bank-transactions               imported lines; PATCH one to set its account or ignore it
    POST /bank-transactions/categorize    apply the rules to new lines
    POST /bank-transactions/post          post categorised lines to the ledger
    POST /bank-transactions/{id}/post     post one line, optionally split (e.g. a mortgage payment)
    POST /journal-entries                 manual entry (opening balances, accruals, ...)
    POST /journal-entries/{id}/reverse    the only way to undo an entry
    POST /fiscal-years/{id}/close         closing entry and lock
    GET  /reports/trial-balance | /reports/bank-reconciliation | /reports/monthly | /reports/annual
"""

from __future__ import annotations

import hashlib
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal

import pandas as pd
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from .. import models as m
from .. import schemas as s
from ..access import Actor, get_actor
from ..crud import crud_router, get_or_404
from ..db import get_db


def _own_account(db: Session, association_id: int, account_id: int, kind: str | None = None) -> None:
    acc = db.get(m.Account, account_id)
    if acc is None or acc.association_id != association_id:
        raise ValueError(f"Account {account_id} does not belong to association {association_id}")
    if kind is not None and acc.kind != kind:
        raise ValueError(f"Account {acc.number} must be an {kind} account")


def _check_bank_account(db: Session, body: s.BankAccountIn) -> None:
    _own_account(db, body.association_id, body.ledger_account_id, "asset")


def _check_rule(db: Session, body: s.CategorizationRuleIn) -> None:
    _own_account(db, body.association_id, body.account_id)
    _bk().CategoryRule(body.pattern, str(body.account_id))      # ValueError for a bad regular expression


bank_accounts = crud_router(m.BankAccount, s.BankAccountIn, s.BankAccountOut, "/bank-accounts", "bookkeeping",
                            filters=("association_id",), delete=False, prepare=_check_bank_account)
rules = crud_router(m.CategorizationRule, s.CategorizationRuleIn, s.CategorizationRuleOut, "/categorization-rules",
                    "bookkeeping", filters=("association_id",), prepare=_check_rule)
extra = APIRouter(tags=["bookkeeping"])

_FALLBACK_GROUP = {"income": "andre_indtaegter", "expense": "drift", "asset": "tilgodehavender",
                   "liability": "kortfristet_gaeld", "equity": "overfoert_resultat"}


def _bk():
    try:
        import pyabf.bookkeeping as bk
    except ImportError:  # pragma: no cover - pyabf is installed in tests
        raise HTTPException(501, "Bookkeeping needs pyabf: pip install -e '..[excel]'") from None
    return bk


def _writer(actor: Actor) -> Actor:
    if not actor.can_write():
        raise HTTPException(403, "Only the board or the administrator can change the books")
    return actor


def writer(actor: Actor = Depends(get_actor)) -> Actor:
    return _writer(actor)


def _association(db: Session, association_id: int) -> m.Association:
    return get_or_404(db, m.Association, association_id)


# --- chart of accounts ------------------------------------------------------------------------

@extra.post("/accounts/default-chart", response_model=list[s.AccountOut], status_code=201)
def default_chart(association_id: int, actor: Actor = Depends(writer), db: Session = Depends(get_db)):
    """Create the accounts of pyabf's ABF chart that the association does not have (by number).
    Existing accounts with the same number get its report group, VAT code and tax class if they have
    no report group yet. Returns every account of the association."""
    bk = _bk()
    _association(db, association_id)
    have = {a.number: a for a in db.scalars(select(m.Account).where(m.Account.association_id == association_id))}
    for acc in bk.DEFAULT_CHART:
        existing = have.get(acc.number)
        if existing is None:
            db.add(m.Account(association_id=association_id, number=acc.number, name=acc.name, kind=acc.kind,
                             report_group=acc.group, vat_code=acc.vat, tax_class=acc.tax))
        elif existing.report_group is None and existing.kind == acc.kind:
            existing.report_group, existing.vat_code, existing.tax_class = acc.group, acc.vat, acc.tax
    db.commit()
    return db.scalars(select(m.Account).where(m.Account.association_id == association_id)
                      .order_by(m.Account.number)).all()


def _chart(db: Session, association_id: int):
    """The association's accounts as a pyabf chart, plus id↔number maps and warnings."""
    bk = _bk()
    accounts = db.scalars(select(m.Account).where(m.Account.association_id == association_id)).all()
    warnings, chart_accounts = [], []
    for a in accounts:
        group = a.report_group
        if group is None:
            group = _FALLBACK_GROUP[a.kind]
            warnings.append(f"Account {a.number} ({a.name}) has no report_group; shown under '{group}'.")
        chart_accounts.append(bk.Account(a.number, a.name, group, a.vat_code, a.tax_class))
    return (bk.ChartOfAccounts(chart_accounts), {a.id: a.number for a in accounts},
            {a.number: a.id for a in accounts}, warnings)


# --- rules ------------------------------------------------------------------------------------

@extra.post("/categorization-rules/default", response_model=list[s.CategorizationRuleOut], status_code=201)
def default_rules(association_id: int, actor: Actor = Depends(writer), db: Session = Depends(get_db)):
    """Add pyabf's starting rules whose account number the association has. Run it once."""
    bk = _bk()
    accounts = db.scalars(select(m.Account).where(m.Account.association_id == association_id))
    by_number = {a.number: a.id for a in accounts}
    if not by_number:
        raise HTTPException(409, "The association has no accounts; POST /accounts/default-chart first")
    created = [m.CategorizationRule(association_id=association_id, pattern=r.pattern, account_id=by_number[r.account],
                                    direction=r.direction, priority=r.priority, note=r.note or None)
               for r in bk.DEFAULT_RULES if r.account in by_number]
    db.add_all(created)
    db.commit()
    return created


def _categorizer(db: Session, association_id: int):
    bk = _bk()
    rows = db.scalars(select(m.CategorizationRule).where(m.CategorizationRule.association_id == association_id,
                                                         m.CategorizationRule.active)).all()
    try:
        return bk.Categorizer(bk.CategoryRule(r.pattern, str(r.account_id), r.direction, r.min_amount, r.max_amount,
                                              r.priority) for r in rows)
    except ValueError as e:
        raise HTTPException(422, f"A categorization rule is invalid: {e}") from None


def _as_tx(bk, t: m.BankTransaction):
    return bk.Transaction(date=t.booking_date, amount=t.amount, text=t.text, counterparty=t.counterparty or "",
                          reference=t.reference or "", fingerprint=t.fingerprint, row=t.source_row or 0,
                          account=str(t.account_id) if t.account_id else None)


# --- import -----------------------------------------------------------------------------------

def _tx_json(t) -> dict[str, Any]:
    return {"row": t.row, "date": t.date.isoformat(), "amount": str(t.amount), "text": t.text}


@extra.post("/bank-imports")
def import_bank_file(association_id: int = Form(...), bank_account_id: int = Form(...),
                     file: UploadFile = File(..., description=".xlsx, .xlsm or .csv bank export"),
                     sheet: str | None = Form(None), dry_run: bool = Form(False), invert_sign: bool = Form(False),
                     auto_categorize: bool = Form(True), actor: Actor = Depends(writer),
                     db: Session = Depends(get_db)):
    """Import a bank export. Lines already imported (same fingerprint) are skipped; the database's
    UNIQUE (bank_account_id, fingerprint) guarantees it. With ``dry_run`` nothing is saved."""
    bk = _bk()
    ba: m.BankAccount = get_or_404(db, m.BankAccount, bank_account_id)
    if ba.association_id != association_id:
        raise HTTPException(422, "The bank account belongs to another association")
    data = file.file.read()
    sha = hashlib.sha256(data).hexdigest()
    try:
        result = bk.read_transactions(data, filename=file.filename or "", sheet=sheet, invert_sign=invert_sign)
    except ValueError as e:
        raise HTTPException(422, f"The file could not be read: {e}") from None
    txs = bk.assign_fingerprints(result.transactions, f"bank_account:{ba.id}")

    known = set(db.scalars(select(m.BankTransaction.fingerprint).where(
        m.BankTransaction.bank_account_id == ba.id,
        m.BankTransaction.fingerprint.in_([t.fingerprint for t in txs])))) if txs else set()
    nearby = []
    if result.date_range:
        lo, hi = result.date_range
        nearby = [_as_tx(bk, t) for t in db.scalars(select(m.BankTransaction).where(
            m.BankTransaction.bank_account_id == ba.id,
            m.BankTransaction.booking_date.between(lo - timedelta(days=3), hi + timedelta(days=3))))]
    check = bk.split_duplicates(txs, existing=nearby, known_fingerprints=known)
    new = _categorizer(db, association_id).categorize(check.new) if auto_categorize else check.new
    previous = db.scalar(select(m.ImportBatch.id).where(m.ImportBatch.bank_account_id == ba.id,
                                                        m.ImportBatch.file_sha256 == sha).limit(1))
    inserted = 0
    batch_id = None
    if not dry_run:
        batch = m.ImportBatch(association_id=association_id, bank_account_id=ba.id, file_name=file.filename or "upload",
                              file_sha256=sha, imported_by=actor.id, rows_read=len(txs),
                              rows_rejected=len(result.problems),
                              date_from=result.date_range[0] if result.date_range else None,
                              date_to=result.date_range[1] if result.date_range else None)
        db.add(batch)
        db.flush()
        batch_id = batch.id
        if new:
            stmt = pg_insert(m.BankTransaction).values([{
                "association_id": association_id, "bank_account_id": ba.id, "import_batch_id": batch.id,
                "booking_date": t.date, "value_date": t.value_date, "amount": t.amount, "text": t.text,
                "counterparty": t.counterparty or None, "reference": t.reference or None,
                "external_id": t.external_id or None, "balance_after": t.balance, "source_row": t.row,
                "fingerprint": t.fingerprint, "account_id": int(t.account) if t.account else None,
                "status": "categorized" if t.account else "new"} for t in new])
            stmt = stmt.on_conflict_do_nothing(index_elements=["bank_account_id", "fingerprint"])
            inserted = len(db.execute(stmt.returning(m.BankTransaction.id)).all())
        batch.rows_inserted = inserted
        batch.rows_duplicate = len(txs) - inserted
        db.commit()
    return {
        "dry_run": dry_run, "import_batch_id": batch_id, "file_sha256": sha,
        "same_file_imported_before_in_batch": previous,
        "rows_read": len(txs), "new": len(new), "inserted": inserted,
        "duplicates": len(check.duplicates) + (len(new) - inserted if not dry_run else 0),
        "categorized": sum(1 for t in new if t.account), "rejected": len(result.problems),
        "date_from": result.date_range[0] if result.date_range else None,
        "date_to": result.date_range[1] if result.date_range else None,
        "columns": result.columns.columns, "header_row": result.header_row, "sheet": result.sheet,
        "problems": [{"row": p.row, "message": p.message} for p in result.problems],
        "duplicate_rows": [_tx_json(t) for t in check.duplicates],
        "look_alikes": [{**_tx_json(n), "existing_date": o.date.isoformat(), "existing_text": o.text}
                        for n, o in check.look_alikes],
        "balance_breaks": [_tx_json(t) for t in result.balance_breaks()],
    }


@extra.get("/bank-imports", response_model=list[s.ImportBatchOut])
def list_imports(association_id: int, db: Session = Depends(get_db)):
    return db.scalars(select(m.ImportBatch).where(m.ImportBatch.association_id == association_id)
                      .order_by(m.ImportBatch.id.desc())).all()


# --- bank transactions ------------------------------------------------------------------------

@extra.get("/bank-transactions", response_model=list[s.BankTransactionOut])
def list_transactions(association_id: int, bank_account_id: int | None = None,
                      status: Literal["new", "categorized", "posted", "ignored"] | None = None,
                      date_from: date | None = None, date_to: date | None = None,
                      limit: int = Query(500, le=5000), offset: int = 0, db: Session = Depends(get_db)):
    q = select(m.BankTransaction).where(m.BankTransaction.association_id == association_id)
    if bank_account_id is not None:
        q = q.where(m.BankTransaction.bank_account_id == bank_account_id)
    if status is not None:
        q = q.where(m.BankTransaction.status == status)
    if date_from is not None:
        q = q.where(m.BankTransaction.booking_date >= date_from)
    if date_to is not None:
        q = q.where(m.BankTransaction.booking_date <= date_to)
    q = q.order_by(m.BankTransaction.booking_date, m.BankTransaction.id).limit(limit).offset(offset)
    return db.scalars(q).all()


@extra.patch("/bank-transactions/{tx_id}", response_model=s.BankTransactionOut)
def update_transaction(tx_id: int, body: s.BankTransactionPatch, actor: Actor = Depends(writer),
                       db: Session = Depends(get_db)):
    """Set the account (the line becomes 'categorized'), ignore a line, or link a payment.
    A posted line cannot change: reverse its journal entry first."""
    t: m.BankTransaction = get_or_404(db, m.BankTransaction, tx_id)
    if t.status == "posted":
        raise HTTPException(409, "The line is posted; reverse journal entry first "
                                 f"(POST /journal-entries/{t.journal_entry_id}/reverse)")
    data = body.model_dump(exclude_unset=True)
    if data.get("account_id") is not None:
        acc = get_or_404(db, m.Account, data["account_id"])
        if acc.association_id != t.association_id:
            raise HTTPException(422, "The account belongs to another association")
    for k, v in data.items():
        setattr(t, k, v)
    if "status" not in data:
        t.status = "categorized" if t.account_id else "new"
    elif t.status == "categorized" and t.account_id is None:
        raise HTTPException(422, "A categorized line needs an account_id")
    db.commit()
    return t


@extra.post("/bank-transactions/categorize")
def categorize(association_id: int, actor: Actor = Depends(writer), db: Session = Depends(get_db)):
    """Apply the active rules to lines with status 'new'."""
    bk = _bk()
    cat = _categorizer(db, association_id)
    rows = db.scalars(select(m.BankTransaction).where(m.BankTransaction.association_id == association_id,
                                                      m.BankTransaction.status == "new")).all()
    n = 0
    for t in rows:
        rule = cat.match(_as_tx(bk, t))
        if rule:
            t.account_id, t.status = int(rule.account), "categorized"
            n += 1
    db.commit()
    return {"categorized": n, "still_new": len(rows) - n}


# --- ledger -------------------------------------------------------------------------------------

def _post(db: Session, association_id: int, entry_date: date, description: str, source: str,
          lines: list[tuple[int, Decimal, int | None, str | None]], actor: Actor, *,
          bank_transaction_id: int | None = None, reverses_id: int | None = None,
          document_id: int | None = None) -> m.JournalEntry:
    """Insert a balanced entry with the next voucher number. Raises HTTPException on bad input."""
    lines = [ln for ln in lines if ln[1] != 0]
    if len(lines) < 2:
        raise HTTPException(422, "A journal entry needs at least two non-zero lines")
    total = sum((ln[1] for ln in lines), Decimal(0))
    if total != 0:
        raise HTTPException(422, f"The entry does not balance: lines sum to {total}")
    ids = {ln[0] for ln in lines}
    found = dict(db.execute(select(m.Account.id, m.Account.association_id).where(m.Account.id.in_(ids))).all())
    if set(found) != ids or set(found.values()) != {association_id}:
        raise HTTPException(422, "Every account must exist and belong to the association")
    closed = db.scalar(select(m.FiscalYear.label).where(
        m.FiscalYear.association_id == association_id, m.FiscalYear.closed,
        m.FiscalYear.start_date <= entry_date, m.FiscalYear.end_date >= entry_date))
    if closed:
        raise HTTPException(409, f"Fiscal year {closed} is closed; post in an open year")
    voucher = db.scalar(text("SELECT oa.next_number(:a, 'voucher', :y)"), {"a": association_id, "y": entry_date.year})
    entry = m.JournalEntry(association_id=association_id, voucher_no=voucher, entry_date=entry_date,
                           description=description, source=source, bank_transaction_id=bank_transaction_id,
                           reverses_id=reverses_id, document_id=document_id, created_by=actor.id)
    db.add(entry)
    db.flush()
    db.add_all(m.JournalLine(journal_entry_id=entry.id, account_id=a, amount=amt, unit_id=u, description=d)
               for a, amt, u, d in lines)
    db.flush()
    return entry


def _post_bank(db: Session, t: m.BankTransaction, actor: Actor,
               split: list[s.JournalLineIn] | None = None) -> m.JournalEntry:
    ba: m.BankAccount = db.get(m.BankAccount, t.bank_account_id)
    if split:
        counter = [(ln.account_id, ln.amount, ln.unit_id, ln.description) for ln in split]
    elif t.account_id:
        counter = [(t.account_id, -t.amount, None, None)]
    else:
        raise HTTPException(422, f"Bank line {t.id} has no account; set one or give a split")
    description = t.text + (f" ({t.reference})" if t.reference else "")
    entry = _post(db, t.association_id, t.booking_date, description or "Banklinje", "bank",
                  [(ba.ledger_account_id, t.amount, None, None), *counter], actor, bank_transaction_id=t.id)
    t.status, t.journal_entry_id = "posted", entry.id
    return entry


@extra.post("/bank-transactions/post")
def post_transactions(association_id: int, bank_account_id: int | None = None, until: date | None = None,
                      actor: Actor = Depends(writer), db: Session = Depends(get_db)):
    """Post every categorised line (up to ``until``) as a journal entry. Lines that cannot be posted
    (closed year, ...) are reported and left as they are."""
    q = select(m.BankTransaction).where(m.BankTransaction.association_id == association_id,
                                        m.BankTransaction.status == "categorized")
    if bank_account_id is not None:
        q = q.where(m.BankTransaction.bank_account_id == bank_account_id)
    if until is not None:
        q = q.where(m.BankTransaction.booking_date <= until)
    posted, skipped = [], []
    for t in db.scalars(q.order_by(m.BankTransaction.booking_date, m.BankTransaction.id)).all():
        try:
            with db.begin_nested():
                posted.append(_post_bank(db, t, actor).voucher_no)
        except HTTPException as e:
            skipped.append({"id": t.id, "date": t.booking_date.isoformat(), "reason": e.detail})
    db.commit()
    return {"posted": len(posted), "vouchers": posted, "skipped": skipped}


@extra.post("/bank-transactions/{tx_id}/post", response_model=s.JournalEntryOut, status_code=201)
def post_transaction(tx_id: int, body: s.SplitIn | None = None, actor: Actor = Depends(writer),
                     db: Session = Depends(get_db)):
    """Post one line. A split gives the counter lines yourself (debit positive, summing to minus the
    line's amount), e.g. a mortgage payment as interest, fee and repayment."""
    t: m.BankTransaction = get_or_404(db, m.BankTransaction, tx_id)
    if t.status == "posted":
        raise HTTPException(409, f"Already posted as journal entry {t.journal_entry_id}")
    if t.status == "ignored":
        raise HTTPException(409, "The line is ignored; set its status to 'new' first")
    entry = _post_bank(db, t, actor, body.lines if body else None)
    db.commit()
    db.refresh(entry)
    return entry


@extra.post("/journal-entries", response_model=s.JournalEntryOut, status_code=201)
def create_entry(body: s.JournalEntryIn, actor: Actor = Depends(writer), db: Session = Depends(get_db)):
    entry = _post(db, body.association_id, body.entry_date, body.description, body.source,
                  [(ln.account_id, ln.amount, ln.unit_id, ln.description) for ln in body.lines], actor,
                  document_id=body.document_id)
    db.commit()
    db.refresh(entry)
    return entry


@extra.get("/journal-entries", response_model=list[s.JournalEntryOut])
def list_entries(association_id: int, date_from: date | None = None, date_to: date | None = None,
                 limit: int = Query(500, le=5000), offset: int = 0, db: Session = Depends(get_db)):
    q = select(m.JournalEntry).where(m.JournalEntry.association_id == association_id)
    if date_from is not None:
        q = q.where(m.JournalEntry.entry_date >= date_from)
    if date_to is not None:
        q = q.where(m.JournalEntry.entry_date <= date_to)
    return db.scalars(q.order_by(m.JournalEntry.entry_date, m.JournalEntry.id).limit(limit).offset(offset)).all()


@extra.get("/journal-entries/{entry_id}", response_model=s.JournalEntryOut)
def get_entry(entry_id: int, db: Session = Depends(get_db)):
    return get_or_404(db, m.JournalEntry, entry_id)


@extra.post("/journal-entries/{entry_id}/reverse", response_model=s.JournalEntryOut, status_code=201)
def reverse_entry(entry_id: int, body: s.ReverseIn, actor: Actor = Depends(writer), db: Session = Depends(get_db)):
    """Post the opposite entry. A reversed bank posting puts its line back to 'categorized' so it can be
    corrected and posted again."""
    e: m.JournalEntry = get_or_404(db, m.JournalEntry, entry_id)
    if db.scalar(select(m.JournalEntry.id).where(m.JournalEntry.reverses_id == e.id)):
        raise HTTPException(409, "The entry is already reversed")
    if e.reverses_id is not None:
        raise HTTPException(409, "A reversal cannot be reversed; post a new entry")
    rev = _post(db, e.association_id, body.entry_date, body.description or f"Tilbageførsel af {e.voucher_no}: "
                f"{e.description}", "reversal", [(ln.account_id, -ln.amount, ln.unit_id, ln.description)
                                                 for ln in e.lines], actor, reverses_id=e.id)
    if e.bank_transaction_id is not None:
        t = db.get(m.BankTransaction, e.bank_transaction_id)
        if t.journal_entry_id == e.id:
            t.status = "categorized" if t.account_id else "new"
            t.journal_entry_id = None
    db.commit()
    db.refresh(rev)
    return rev


@extra.post("/fiscal-years/{fy_id}/close", response_model=s.FiscalYearOut)
def close_year(fy_id: int, force: bool = False, actor: Actor = Depends(writer), db: Session = Depends(get_db)):
    """Transfer the year's result to retained earnings (report group 'overfoert_resultat') with a closing
    entry, and lock the year. Refused while bank lines in the year are unhandled, unless ``force``."""
    fy: m.FiscalYear = get_or_404(db, m.FiscalYear, fy_id)
    if fy.closed:
        raise HTTPException(409, "The fiscal year is already closed")
    pending = db.scalar(select(func.count()).select_from(m.BankTransaction).where(
        m.BankTransaction.association_id == fy.association_id,
        m.BankTransaction.status.in_(["new", "categorized"]),
        m.BankTransaction.booking_date.between(fy.start_date, fy.end_date)))
    if pending and not force:
        raise HTTPException(409, f"{pending} bank lines in the year are not posted; post or ignore them first")
    result_account = db.scalar(select(m.Account.id).where(
        m.Account.association_id == fy.association_id, m.Account.report_group == "overfoert_resultat")
        .order_by(m.Account.number).limit(1))
    rows = db.execute(text("""
        SELECT l.account_id, sum(l.amount) AS amount
        FROM oa.journal_line l JOIN oa.journal_entry e ON e.id = l.journal_entry_id
        JOIN oa.account a ON a.id = l.account_id
        WHERE e.association_id = :a AND e.entry_date BETWEEN :s AND :e AND e.source <> 'closing'
          AND a.kind IN ('income', 'expense')
        GROUP BY l.account_id HAVING sum(l.amount) <> 0"""),
        {"a": fy.association_id, "s": fy.start_date, "e": fy.end_date}).all()
    if rows:
        if result_account is None:
            raise HTTPException(409, "No account with report_group 'overfoert_resultat' to take the result")
        lines = [(r.account_id, -r.amount, None, None) for r in rows]
        lines.append((result_account, sum((r.amount for r in rows), Decimal(0)), None, "Årets resultat"))
        _post(db, fy.association_id, fy.end_date, f"Årsafslutning {fy.label}", "closing", lines, actor)
    fy.closed = True
    db.commit()
    return fy


# --- reports ------------------------------------------------------------------------------------

def _postings(db: Session, association_id: int) -> pd.DataFrame:
    rows = db.execute(text("SELECT date, voucher, account, amount, text, source FROM oa.v_journal_posting "
                           "WHERE association_id = :a ORDER BY date, journal_entry_id"), {"a": association_id})
    df = pd.DataFrame([r._mapping for r in rows], columns=["date", "voucher", "account", "amount", "text", "source"])
    df["amount"] = df["amount"].astype(float)
    return df


def _budget(db: Session, fiscal_year_id: int | None) -> dict[str, float]:
    if fiscal_year_id is None:
        return {}
    rows = db.execute(select(m.Account.number, m.BudgetLine.amount).join(m.Account)
                      .where(m.BudgetLine.fiscal_year_id == fiscal_year_id)).all()
    return {n: float(a) for n, a in rows}


def _status_counts(db: Session, association_id: int, until: date | None = None) -> dict[str, int]:
    q = select(m.BankTransaction.status, func.count()).where(m.BankTransaction.association_id == association_id)
    if until is not None:
        q = q.where(m.BankTransaction.booking_date <= until)
    return dict(db.execute(q.group_by(m.BankTransaction.status)).all())


def _respond(report, fmt: str, lang: str, name: str):
    if fmt == "md":
        return Response(report.to_markdown(lang), media_type="text/markdown; charset=utf-8")
    if fmt == "xlsx":
        return Response(report.to_excel(lang=lang),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{name}.xlsx"'})
    return report.to_dict()


@extra.get("/reports/trial-balance")
def trial_balance(association_id: int, date_from: date | None = None, date_to: date | None = None,
                  db: Session = Depends(get_db)):
    """Saldobalance: balance per account for the period (all time without dates), debit positive."""
    rows = db.execute(text("""
        SELECT a.number AS account, a.name, a.kind, a.report_group, sum(p.amount) AS balance
        FROM oa.v_journal_posting p JOIN oa.account a ON a.association_id = p.association_id AND a.number = p.account
        WHERE p.association_id = :a AND (CAST(:f AS date) IS NULL OR p.date >= :f)
          AND (CAST(:t AS date) IS NULL OR p.date <= :t)
        GROUP BY a.number, a.name, a.kind, a.report_group ORDER BY a.number"""),
        {"a": association_id, "f": date_from, "t": date_to})
    lines = [dict(r._mapping) for r in rows]
    return {"lines": lines, "total": sum((r["balance"] for r in lines), Decimal(0))}


@extra.get("/reports/bank-reconciliation")
def bank_reconciliation(association_id: int, db: Session = Depends(get_db)):
    """Per bank account: the statement's latest balance against the book balance."""
    rows = db.execute(text("SELECT * FROM oa.v_bank_reconciliation WHERE association_id = :a ORDER BY name"),
                      {"a": association_id})
    out = []
    for r in rows:
        d = dict(r._mapping)
        d["difference"] = (d["statement_balance"] - d["book_balance"]) if d["statement_balance"] is not None else None
        d["reconciled"] = d["difference"] == 0 and d["unposted"] == 0
        out.append(d)
    return out


@extra.get("/reports/monthly", response_model=None)
def report_monthly(association_id: int, year: int, month: int = Query(ge=1, le=12),
                   format: Literal["json", "md", "xlsx"] = "json", lang: Literal["da", "en"] = "da",
                   threshold_pct: float = 10.0, db: Session = Depends(get_db)):
    """Monthly report: the month and the fiscal year to date against the budget, cash, largest expenses
    and health signals."""
    bk = _bk()
    a = _association(db, association_id)
    chart, _, _, warnings = _chart(db, association_id)
    fy_start = bk.reports.fiscal_year_start(year, month, a.fiscal_year_start_month)
    fy_id = db.scalar(select(m.FiscalYear.id).where(m.FiscalYear.association_id == association_id,
                                                    m.FiscalYear.start_date == fy_start))
    counts = _status_counts(db, association_id)
    try:
        report = bk.monthly_report(chart, _postings(db, association_id), year, month, budget=_budget(db, fy_id),
                                   fiscal_start_month=a.fiscal_year_start_month, association=a.name,
                                   threshold_pct=threshold_pct, uncategorized=counts.get("new", 0),
                                   unposted=counts.get("categorized", 0))
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    out = _respond(report, format, lang, f"maanedsrapport-{year}-{month:02d}")
    if isinstance(out, dict):
        out["warnings"] = warnings
    return out


@extra.get("/reports/annual", response_model=None)
def report_annual(fiscal_year_id: int, format: Literal["json", "md", "xlsx"] = "json",
                  lang: Literal["da", "en"] = "da",
                  share_area_m2: float | None = Query(None, description="andels-m²; default: active residential "
                                                                        "units"),
                  total_area_m2: float | None = None, commercial_let_area_m2: float | None = None,
                  residential_let_area_m2: float = 0.0,
                  principle: Literal["anskaffelsespris", "valuarvurdering", "offentlig_vurdering"] = "valuarvurdering",
                  property_value: float | None = None, gf_reserves: float | None = None,
                  maintenance_plan: bool | None = None, db: Session = Depends(get_db)):
    """Annual report: income statement against budget and last year, balance sheet, next year's budget,
    key figures (nøgleoplysninger), a corporate-tax estimate, the year-end checklist and health signals.
    Areas default to the units' areas; arrears to the overdue charges."""
    bk = _bk()
    fy: m.FiscalYear = get_or_404(db, m.FiscalYear, fiscal_year_id)
    a = _association(db, fy.association_id)
    chart, _, _, warnings = _chart(db, fy.association_id)
    areas = dict(db.execute(text("""
        SELECT t.category, sum(u.area_m2) FROM oa.unit u JOIN oa.unit_type t ON t.id = u.unit_type_id
        WHERE u.association_id = :a AND u.active GROUP BY t.category"""), {"a": fy.association_id}).all())
    share = share_area_m2 or float(areas.get("residential") or 0)
    key_inputs = None
    if share > 0:
        key_inputs = bk.KeyFigureInputs(
            share, total_area_m2=total_area_m2 or float(sum(areas.values())) or None,
            commercial_let_area_m2=commercial_let_area_m2 if commercial_let_area_m2 is not None
            else float(areas.get("commercial") or 0),
            residential_let_area_m2=residential_let_area_m2, principle=principle, property_value=property_value,
            gf_reserves=gf_reserves, maintenance_plan=maintenance_plan)
    else:
        warnings.append("No residential units and no share_area_m2: key figures left out.")
    next_fy = db.scalar(select(m.FiscalYear.id).where(m.FiscalYear.association_id == fy.association_id,
                                                      m.FiscalYear.start_date == fy.end_date + timedelta(days=1)))
    arrears = db.scalar(text("""SELECT coalesce(sum(b.overdue), 0) FROM oa.v_unit_balance b
                                JOIN oa.unit u ON u.id = b.unit_id WHERE u.association_id = :a"""),
                        {"a": fy.association_id})
    statement = db.scalar(text("""
        SELECT sum(x.balance_after) FROM (
            SELECT DISTINCT ON (t.bank_account_id) t.balance_after FROM oa.bank_transaction t
            WHERE t.association_id = :a AND t.balance_after IS NOT NULL AND t.booking_date <= :e
            ORDER BY t.bank_account_id, t.booking_date DESC, t.source_row DESC NULLS LAST, t.id DESC) x"""),
        {"a": fy.association_id, "e": fy.end_date})
    counts = _status_counts(db, fy.association_id, fy.end_date)
    try:
        report = bk.annual_report(
            chart, _postings(db, fy.association_id), fy.start_date, fy.end_date, budget=_budget(db, fy.id),
            next_budget=_budget(db, next_fy), key_inputs=key_inputs, association=a.name, label=fy.label,
            arrears=float(arrears) if arrears else None, vat_registered=a.vat_registered,
            uncategorized=counts.get("new", 0), unposted=counts.get("categorized", 0),
            bank_statement_balance=float(statement) if statement is not None else None)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    out = _respond(report, format, lang, f"aarsrapport-{fy.label.replace('/', '-')}")
    if isinstance(out, dict):
        out["warnings"] = warnings
    return out


routers = [extra, bank_accounts, rules]
