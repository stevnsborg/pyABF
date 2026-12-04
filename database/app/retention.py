"""How long documents are kept, and the job that deletes them (GDPR art. 5(1)(e)).

Defaults below. Review them with the administrator and auditor; adjust POLICY to the
association's own retention decision and record that decision in the board minutes.

Run the job daily:   python -m app.retention
"""

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from . import models as m
from .config import get_settings
from .storage import Storage


@dataclass(frozen=True)
class Rule:
    years: int | None          # None = no automatic deletion; set retention_until by hand
    basis: str                 # what the years count from
    default_class: str         # starting classification; detection can only raise it
    reason: str


_BOOKS = "Bookkeeping Act: 5 years after the financial year"

POLICY: dict[str, Rule] = {
    # Accounting material: Bookkeeping Act, 5 years from the end of the financial year.
    "invoice":           Rule(5, "fiscal_year_end", "internal", _BOOKS),
    "receipt":           Rule(5, "fiscal_year_end", "internal", _BOOKS),
    "credit_note":       Rule(5, "fiscal_year_end", "internal", _BOOKS),
    "statement":         Rule(5, "fiscal_year_end", "internal", _BOOKS),
    # Generated for one owner (/generate, /owner-invoices): about a person, and accounting material.
    "owner_invoice":     Rule(5, "fiscal_year_end", "personal", _BOOKS + " (invoice to an owner)"),
    "payment_reminder":  Rule(5, "fiscal_year_end", "personal", _BOOKS + " (documents a claim)"),
    "sales_statement":   Rule(5, "fiscal_year_end", "personal", "Settlement with buyer/seller is accounting material"),
    "sales_notice":      Rule(5, "fiscal_year_end", "personal", "Basis for the settlement on sale (ejendomsmægler)"),
    # Decided case by case.
    "quote":             Rule(3, "issued_year_end", "internal", "Ordinary limitation period (3 years)"),
    "letter":            Rule(3, "issued_year_end", "personal", "Correspondence with one person: limitation period"),
    "contract":          Rule(None, "", "internal", "Contract term + 5 years: set when the contract ends"),
    "insurance_policy":  Rule(None, "", "internal", "Policy term + claims period: set when it ends"),
    "photo":             Rule(None, "", "personal", "Keep while the case it documents is relevant"),
    "other":             Rule(None, "", "internal", "Decide per document"),
    # Building and governance records: kept for the life of the building / association.
    "valuation_report":  Rule(None, "", "personal", "Unit history; deductions are settled on a sale"),
    "inspection_report": Rule(None, "", "internal", "Building history"),
    "condition_report":  Rule(None, "", "internal", "Building history"),
    "energy_label":      Rule(None, "", "internal", "Building history"),
    "agenda":            Rule(None, "", "internal", "Governance record"),
    "minutes":           Rule(None, "", "personal", "Governance record"),
    "notice":            Rule(None, "", "internal", "Governance record (notices to all owners)"),
    "bylaws":            Rule(None, "", "public", "Governance record"),
}


def _year_end(d: date) -> date:
    return date(d.year, 12, 31)


def _add_years(d: date, years: int) -> date:
    y = d.year + years
    return date(y, d.month, min(d.day, calendar.monthrange(y, d.month)[1]))


def retention_until(db: Session, kind: str, issued_date: date | None, fiscal_year_id: int | None,
                    association_id: int) -> date | None:
    rule = POLICY[kind]
    if rule.years is None:
        return None
    base_date = issued_date or date.today()
    if rule.basis == "fiscal_year_end":
        fy = db.get(m.FiscalYear, fiscal_year_id) if fiscal_year_id else db.scalars(
            select(m.FiscalYear).where(m.FiscalYear.association_id == association_id,
                                       m.FiscalYear.start_date <= base_date,
                                       m.FiscalYear.end_date >= base_date)).first()
        end = fy.end_date if fy else _year_end(base_date)   # no fiscal year on record: calendar year
    else:
        end = _year_end(base_date)
    return _add_years(end, rule.years)


def delete_document_content(db: Session, storage: Storage, doc: m.Document) -> None:
    """Delete the file, its key and its text. The metadata row stays as a record of
    what existed and when it was deleted (no content, no personal data beyond the party link)."""
    if doc.storage_key:
        storage.delete(doc.storage_key)
    doc.storage_key = None
    doc.wrapped_key = None
    doc.content_text = None
    doc.extracted = {}
    doc.status = "deleted"
    doc.deleted_at = datetime.now(timezone.utc)


def run(db: Session, storage: Storage, today: date | None = None, actor: str = "retention-job",
        role: str = "system") -> dict:
    """Delete documents past retention_until (unless on legal hold), and prune the access log."""
    today = today or date.today()
    due = db.scalars(select(m.Document).where(
        m.Document.status != "deleted", m.Document.legal_hold.is_(False),
        m.Document.retention_until.is_not(None), m.Document.retention_until < today)).all()
    for doc in due:
        delete_document_content(db, storage, doc)
        db.add(m.DocumentAccessLog(document_id=doc.id, actor=actor, role=role, action="retention_delete",
                                   detail={"retention_until": doc.retention_until.isoformat()}))
    cutoff = datetime.now(timezone.utc) - timedelta(days=get_settings().access_log_retention_days)
    pruned = db.execute(text("DELETE FROM oa.document_access_log WHERE at < :c"), {"c": cutoff}).rowcount
    db.commit()
    return {"deleted": [d.id for d in due], "access_log_entries_pruned": pruned}


if __name__ == "__main__":
    import json

    from .db import SessionLocal
    from .storage import get_storage

    with SessionLocal() as session:
        print(json.dumps(run(session, get_storage())))
