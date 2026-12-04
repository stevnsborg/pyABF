"""Double-entry bookkeeping: creating, posting and reversing journal entries, and the rules that
turn invoices, owner charges and payments into entries.

Posting rules (accounts from oa.ledger_setting):

    purchase invoice   Dr  expense account of each line   amount excl. VAT (incl. VAT if the
                                                          association is not VAT-registered)
                       Dr  input VAT                      the lines' VAT (VAT-registered only)
                       Cr  supplier payables              invoice total
    owner charge       Dr  receivables from owners        amount incl. VAT
                       Cr  the charge's income account    amount excl. VAT
                       Cr  output VAT                     VAT
    payment in         Dr  bank / Cr receivables          (Cr payables if it settles invoices only:
                                                          a refund from a supplier)
    payment out        Dr  payables / Cr bank             (Dr receivables if it settles charges
                                                          only: a refund to an owner)

Credit notes (negative amounts) swap sides. The database enforces balance, immutability and
periods (db/migrations/0005_ledger_and_budget.sql); this module only builds the lines.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from . import models as m

ZERO = Decimal(0)
CHARGE_LABELS = {"common_charge": "fællesudgifter", "reserve_fund": "grundfond", "extra_charge": "ekstraopkrævning",
                 "heating_aconto": "a conto varme", "water_aconto": "a conto vand", "fee": "gebyr", "other": "andet"}


@dataclass(frozen=True)
class Line:
    account_id: int
    debit: Decimal = ZERO
    credit: Decimal = ZERO
    description: str | None = None
    unit_id: int | None = None
    counterparty_id: int | None = None
    cost_center_id: int | None = None

    def key(self) -> tuple:
        return (self.account_id, self.debit, self.credit, self.unit_id, self.counterparty_id,
                self.cost_center_id)


def signed(account_id: int, amount: Decimal, **tags) -> list[Line]:
    """A debit for a positive amount, a credit for a negative one, nothing for zero."""
    if amount == 0:
        return []
    if amount > 0:
        return [Line(account_id, debit=amount, **tags)]
    return [Line(account_id, credit=-amount, **tags)]


@dataclass
class Draft:
    """An entry the posting rules want in the ledger, or the reason it can't be posted."""

    source_type: str
    source_id: int
    entry_date: date | None
    description: str
    lines: list[Line] = field(default_factory=list)
    document_id: int | None = None
    skip: str | None = None

    def key(self) -> tuple:
        return (self.entry_date, sorted(l.key() for l in self.lines))


# --- entries -----------------------------------------------------------------------------------

def create_entry(db: Session, *, association_id: int, entry_date: date, description: str,
                 lines: list[Line], source_type: str = "manual", source_id: int | None = None,
                 reverses_id: int | None = None, document_id: int | None = None,
                 post: bool = True) -> m.JournalEntry:
    entry = m.JournalEntry(
        association_id=association_id, entry_date=entry_date, description=description,
        source_type=source_type, source_id=source_id, reverses_id=reverses_id, document_id=document_id,
        lines=[m.JournalLine(account_id=l.account_id, debit=l.debit, credit=l.credit,
                             description=l.description, unit_id=l.unit_id,
                             counterparty_id=l.counterparty_id, cost_center_id=l.cost_center_id)
               for l in lines])
    db.add(entry)
    db.flush()
    if post:
        db.execute(text("SELECT oa.post_journal_entry(:id)"), {"id": entry.id})
    db.refresh(entry)
    return entry


def reverse_entry(db: Session, entry: m.JournalEntry, entry_date: date | None = None,
                  description: str | None = None) -> m.JournalEntry:
    if entry.status != "posted":
        raise HTTPException(409, "Only a posted entry can be reversed; delete a draft instead")
    if entry.reversed_by_id is not None:
        raise HTTPException(409, f"Entry {entry.entry_no} is already reversed")
    lines = [Line(l.account_id, debit=l.credit, credit=l.debit, description=l.description,
                  unit_id=l.unit_id, counterparty_id=l.counterparty_id, cost_center_id=l.cost_center_id)
             for l in entry.lines]
    rev = create_entry(db, association_id=entry.association_id, entry_date=entry_date or entry.entry_date,
                       description=description or f"Tilbageførsel af {entry.entry_no}: {entry.description}",
                       lines=lines, source_type="reversal", reverses_id=entry.id,
                       document_id=entry.document_id)
    entry.reversed_by_id = rev.id
    db.flush()
    return rev


# --- settings and periods ----------------------------------------------------------------------

def settings(db: Session, association_id: int) -> m.LedgerSetting:
    s = db.get(m.LedgerSetting, association_id)
    if s is None:
        raise HTTPException(409, "No ledger settings for this association: PUT /ledger/settings first")
    return s


class Periods:
    """Which dates can take a posting: inside an open fiscal year and after the lock date."""

    def __init__(self, db: Session, association_id: int):
        self.years = db.scalars(select(m.FiscalYear).where(m.FiscalYear.association_id == association_id)
                                .order_by(m.FiscalYear.start_date)).all()
        s = db.get(m.LedgerSetting, association_id)
        self.lock_date = s.lock_date if s else None

    def year_of(self, d: date) -> m.FiscalYear | None:
        return next((fy for fy in self.years if fy.start_date <= d <= fy.end_date), None)

    def why_not(self, d: date) -> str | None:
        fy = self.year_of(d)
        if fy is None:
            return f"no fiscal year covers {d}"
        if fy.closed:
            return f"fiscal year {fy.label} is closed"
        if self.lock_date and d <= self.lock_date:
            return f"the ledger is locked up to {self.lock_date}"
        return None


# --- posting rules -----------------------------------------------------------------------------

def _need(account_id: int | None, what: str) -> int:
    if account_id is None:
        raise _Skip(f"no {what} account in the ledger settings")
    return account_id


class _Skip(Exception):
    pass


def invoice_draft(inv: m.Invoice, s: m.LedgerSetting, vat_registered: bool) -> Draft:
    d = Draft("invoice", inv.id, inv.issue_date, f"Faktura {inv.invoice_no}", document_id=inv.document_id)
    try:
        if inv.status == "cancelled":
            raise _Skip("invoice is cancelled")
        if not inv.lines:
            raise _Skip("invoice has no lines (accounts); add lines before posting")
        total = sum((l.amount_excl_vat + l.vat_amount for l in inv.lines), ZERO)
        if total != inv.amount_total:
            raise _Skip(f"invoice lines sum to {total}, the invoice total is {inv.amount_total}")
        tags = {"counterparty_id": inv.counterparty_id}
        vat = ZERO
        for l in inv.lines:
            cost = l.amount_excl_vat if vat_registered else l.amount_excl_vat + l.vat_amount
            vat += l.vat_amount
            d.lines += signed(l.account_id, cost, description=l.description, unit_id=l.unit_id,
                              cost_center_id=l.cost_center_id, **tags)
        if vat_registered and vat != 0:
            d.lines += signed(_need(s.vat_input_account_id, "input VAT"), vat, **tags)
        d.lines += signed(_need(s.payable_account_id, "supplier payables"), -total, **tags)
    except _Skip as e:
        d.skip = str(e)
    return d


def charge_draft(c: m.Charge, fy: m.FiscalYear, s: m.LedgerSetting) -> Draft:
    # Income belongs to the charge's period, inside the fiscal year it was raised in.
    when = min(max(c.period_start, fy.start_date), fy.end_date)
    label = CHARGE_LABELS.get(c.kind, c.kind)
    d = Draft("charge", c.id, when, f"Opkrævning {label} {c.period_start:%d.%m.%Y}–{c.period_end:%d.%m.%Y}")
    try:
        tags = {"unit_id": c.unit_id}
        d.lines += signed(_need(s.receivable_account_id, "receivables"), c.amount_total, **tags)
        d.lines += signed(c.account_id, -c.amount, description=c.description, **tags)
        if c.vat_amount:
            d.lines += signed(_need(s.vat_output_account_id, "output VAT"), -c.vat_amount, **tags)
    except _Skip as e:
        d.skip = str(e)
    return d


def payment_draft(p: m.Payment, s: m.LedgerSetting, charge_units: dict[int, int]) -> Draft:
    d = Draft("payment", p.id, p.paid_date,
              f"{'Indbetaling' if p.direction == 'in' else 'Betaling'} {p.bank_reference or ''}".strip(),
              document_id=p.receipt_document_id)
    try:
        on_charges = [a for a in p.allocations if a.charge_id is not None]
        on_invoices = [a for a in p.allocations if a.invoice_id is not None]
        units = {charge_units[a.charge_id] for a in on_charges if a.charge_id in charge_units}
        unit_id = p.unit_id or (units.pop() if len(units) == 1 else None)
        if on_charges and not on_invoices:
            other, tags = _need(s.receivable_account_id, "receivables"), {"unit_id": unit_id}
        elif on_invoices or p.direction == "out":
            other, tags = _need(s.payable_account_id, "supplier payables"), {"counterparty_id": p.counterparty_id}
        elif p.unit_id is not None:
            other, tags = _need(s.receivable_account_id, "receivables"), {"unit_id": unit_id}
        else:
            raise _Skip("incoming payment with no unit and no allocation: post it as a manual entry")
        bank = _need(s.bank_account_id, "bank")
        amount = p.amount if p.direction == "in" else -p.amount
        d.lines += signed(bank, amount, description=p.notes)
        d.lines += signed(other, -amount, **tags)
    except _Skip as e:
        d.skip = str(e)
    return d


def drafts_for(db: Session, association_id: int, kinds: list[str], start: date | None,
               end: date | None) -> list[Draft]:
    """What the posting rules make of every invoice, charge and payment dated in [start, end]."""
    s = settings(db, association_id)
    vat_registered = db.get(m.Association, association_id).vat_registered
    drafts: list[Draft] = []

    def in_range(col):
        cond = []
        if start:
            cond.append(col >= start)
        if end:
            cond.append(col <= end)
        return cond

    if "invoice" in kinds:
        for inv in db.scalars(select(m.Invoice).where(m.Invoice.association_id == association_id,
                                                      *in_range(m.Invoice.issue_date))
                              .order_by(m.Invoice.issue_date, m.Invoice.id)):
            drafts.append(invoice_draft(inv, s, vat_registered))
    if "charge" in kinds:
        rows = db.execute(select(m.Charge, m.FiscalYear)
                          .join(m.FiscalYear, m.FiscalYear.id == m.Charge.fiscal_year_id)
                          .where(m.FiscalYear.association_id == association_id)
                          .order_by(m.Charge.period_start, m.Charge.id)).all()
        for c, fy in rows:
            dr = charge_draft(c, fy, s)
            if (start is None or dr.entry_date >= start) and (end is None or dr.entry_date <= end):
                drafts.append(dr)
    if "payment" in kinds:
        payments = db.scalars(select(m.Payment).where(m.Payment.association_id == association_id,
                                                      *in_range(m.Payment.paid_date))
                              .order_by(m.Payment.paid_date, m.Payment.id)).all()
        charge_ids = {a.charge_id for p in payments for a in p.allocations if a.charge_id}
        charge_units = dict(db.execute(select(m.Charge.id, m.Charge.unit_id)
                                       .where(m.Charge.id.in_(charge_ids))).all()) if charge_ids else {}
        for p in payments:
            drafts.append(payment_draft(p, s, charge_units))
    return drafts


def sync_documents(db: Session, association_id: int, kinds: list[str], start: date | None,
                   end: date | None) -> dict:
    """Bring the ledger in line with the documents: post what is new, and reverse (and re-post)
    what was posted but has since been changed, cancelled or deleted."""
    periods = Periods(db, association_id)
    drafts = drafts_for(db, association_id, kinds, start, end)
    wanted = {(d.source_type, d.source_id): d for d in drafts}
    standing = {(e.source_type, e.source_id): e for e in db.scalars(
        select(m.JournalEntry).where(m.JournalEntry.association_id == association_id,
                                     m.JournalEntry.source_type.in_(kinds),
                                     m.JournalEntry.reversed_by_id.is_(None),
                                     m.JournalEntry.status == "posted"))}
    out: dict[str, list] = {"posted": [], "reversed": [], "skipped": [], "unchanged": 0}

    def skip(kind, sid, reason):
        out["skipped"].append({"source_type": kind, "source_id": sid, "reason": reason})

    # Entries whose document changed, was cancelled or no longer exists.
    for key, entry in standing.items():
        in_scope = (start is None or entry.entry_date >= start) and (end is None or entry.entry_date <= end)
        d = wanted.get(key)
        if d is None and not in_scope:
            continue                       # document outside the range asked for: leave it alone
        if d is not None and d.skip is None:
            posted = (entry.entry_date, sorted(Line(l.account_id, l.debit, l.credit, None, l.unit_id,
                                                    l.counterparty_id, l.cost_center_id).key()
                                               for l in entry.lines))
            if posted == d.key():
                out["unchanged"] += 1
                continue
        reason = periods.why_not(entry.entry_date)
        if reason:
            skip(key[0], key[1], f"posted as {entry.entry_no} but changed since; {reason}: "
                                 "correct it with a manual entry")
            continue
        rev = reverse_entry(db, entry)
        out["reversed"].append({"entry_id": entry.id, "entry_no": entry.entry_no,
                                "reversal_id": rev.id, "reversal_no": rev.entry_no})
        standing[key] = None

    # Numbers follow the date order within a batch.
    order = {"charge": 0, "invoice": 1, "payment": 2}
    for key, d in sorted(wanted.items(), key=lambda kv: (kv[1].entry_date or date.min,
                                                          order[kv[0][0]], kv[0][1])):
        if standing.get(key) is not None:
            continue
        if d.skip:
            if d.skip != "invoice is cancelled":
                skip(d.source_type, d.source_id, d.skip)
            continue
        if reason := periods.why_not(d.entry_date):
            skip(d.source_type, d.source_id, reason)
            continue
        e = create_entry(db, association_id=association_id, entry_date=d.entry_date,
                         description=d.description, lines=d.lines, source_type=d.source_type,
                         source_id=d.source_id, document_id=d.document_id)
        out["posted"].append({"entry_id": e.id, "entry_no": e.entry_no, "source_type": d.source_type,
                              "source_id": d.source_id, "entry_date": e.entry_date})
    return out
