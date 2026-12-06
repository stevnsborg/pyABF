"""SQLAlchemy models. db/schema.sql is the source of truth; these mirror it."""

import uuid
from datetime import date, datetime, time
from decimal import Decimal
from typing import ClassVar

from sqlalchemy import Computed, FetchedValue, ForeignKey, LargeBinary, MetaData, Numeric, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

Money = Numeric(14, 2)


class Base(DeclarativeBase):
    metadata = MetaData(schema="oa")


def fk(target: str, **kw) -> ForeignKey:
    return ForeignKey(f"oa.{target}", **kw)


# --- 1. Structure ---------------------------------------------------------------

class Association(Base):
    __tablename__ = "association"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    cvr: Mapped[str | None]
    address: Mapped[str | None]
    fiscal_year_start_month: Mapped[int] = mapped_column(server_default="1")
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    # 0002_documents
    email: Mapped[str | None]
    phone: Mapped[str | None]
    website: Mapped[str | None]
    bank_reg: Mapped[str | None]
    bank_account: Mapped[str | None]
    vat_registered: Mapped[bool] = mapped_column(server_default=text("false"))
    payment_days: Mapped[int] = mapped_column(server_default="14")
    document_style: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # 0003_vat_and_valuation
    default_vat_rate: Mapped[Decimal] = mapped_column(Numeric(5, 4), server_default="0.25")


class Building(Base):
    __tablename__ = "building"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    name: Mapped[str]
    address: Mapped[str | None]
    bfe_number: Mapped[int | None]
    built_year: Mapped[int | None]


class UnitType(Base):
    __tablename__ = "unit_type"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    code: Mapped[str]
    name: Mapped[str]
    category: Mapped[str] = mapped_column(server_default="residential")
    rooms: Mapped[int | None]
    typical_area_m2: Mapped[Decimal | None] = mapped_column(Numeric(7, 2))
    description: Mapped[str | None]


class Unit(Base):
    __tablename__ = "unit"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    building_id: Mapped[int | None] = mapped_column(fk("building.id"))
    unit_type_id: Mapped[int] = mapped_column(fk("unit_type.id"))
    unit_no: Mapped[str]
    address: Mapped[str | None]
    floor: Mapped[str | None]
    door: Mapped[str | None]
    area_m2: Mapped[Decimal] = mapped_column(Numeric(7, 2))
    rooms: Mapped[int | None]
    allocation_numerator: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    bbr_unit_id: Mapped[uuid.UUID | None]
    active: Mapped[bool] = mapped_column(server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


# --- 2. Parties and ownership --------------------------------------------------

class Party(Base):
    __tablename__ = "party"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    kind: Mapped[str] = mapped_column(server_default="person")
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    erased_at: Mapped[datetime | None]


class PartyIdentity(Base):
    """Lives in the pii schema; only reachable through the PII connection."""

    __tablename__ = "party_identity"
    __table_args__: ClassVar = {"schema": "pii"}
    party_id: Mapped[uuid.UUID] = mapped_column(fk("party.id", ondelete="CASCADE"), primary_key=True)
    full_name: Mapped[str]
    email: Mapped[str | None]
    phone: Mapped[str | None]
    postal_address: Mapped[str | None]
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class Ownership(Base):
    __tablename__ = "ownership"
    id: Mapped[int] = mapped_column(primary_key=True)
    unit_id: Mapped[int] = mapped_column(fk("unit.id"))
    party_id: Mapped[uuid.UUID] = mapped_column(fk("party.id"))
    share: Mapped[Decimal] = mapped_column(Numeric(5, 4), server_default="1")
    valid_from: Mapped[date]
    valid_to: Mapped[date | None]
    sale_id: Mapped[int | None] = mapped_column(fk("sale.id"))


# --- 3. Sales -------------------------------------------------------------------

class Sale(Base):
    __tablename__ = "sale"
    id: Mapped[int] = mapped_column(primary_key=True)
    unit_id: Mapped[int] = mapped_column(fk("unit.id"))
    status: Mapped[str] = mapped_column(server_default="agreed")
    sale_type: Mapped[str] = mapped_column(server_default="free_market")
    source: Mapped[str] = mapped_column(server_default="administrator")
    agreement_date: Mapped[date | None]
    takeover_date: Mapped[date]
    area_m2_at_sale: Mapped[Decimal | None] = mapped_column(Numeric(7, 2))
    notes: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    parties: Mapped[list["SaleParty"]] = relationship(cascade="all, delete-orphan", lazy="selectin")
    amounts: Mapped[list["SaleAmount"]] = relationship(cascade="all, delete-orphan", lazy="selectin")


class SaleParty(Base):
    __tablename__ = "sale_party"
    sale_id: Mapped[int] = mapped_column(fk("sale.id", ondelete="CASCADE"), primary_key=True)
    party_id: Mapped[uuid.UUID] = mapped_column(fk("party.id"), primary_key=True)
    role: Mapped[str] = mapped_column(primary_key=True)
    share: Mapped[Decimal] = mapped_column(Numeric(5, 4), server_default="1")


class SaleAmount(Base):
    __tablename__ = "sale_amount"
    id: Mapped[int] = mapped_column(primary_key=True)
    sale_id: Mapped[int] = mapped_column(fk("sale.id", ondelete="CASCADE"))
    kind: Mapped[str]
    amount: Mapped[Decimal] = mapped_column(Money)
    description: Mapped[str | None]
    valuation_item_id: Mapped[int | None] = mapped_column(fk("valuation_item.id", ondelete="SET NULL"))


# --- 4. Finance ------------------------------------------------------------------

class FiscalYear(Base):
    __tablename__ = "fiscal_year"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    label: Mapped[str]
    start_date: Mapped[date]
    end_date: Mapped[date]
    closed: Mapped[bool] = mapped_column(server_default=text("false"))


class Account(Base):
    __tablename__ = "account"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    number: Mapped[str]
    name: Mapped[str]
    kind: Mapped[str]
    parent_id: Mapped[int | None] = mapped_column(fk("account.id"))
    # 0005_bookkeeping
    report_group: Mapped[str | None]
    vat_code: Mapped[str] = mapped_column(server_default="outside")
    tax_class: Mapped[str] = mapped_column(server_default="common")


class BudgetLine(Base):
    __tablename__ = "budget_line"
    fiscal_year_id: Mapped[int] = mapped_column(fk("fiscal_year.id"), primary_key=True)
    account_id: Mapped[int] = mapped_column(fk("account.id"), primary_key=True)
    amount: Mapped[Decimal] = mapped_column(Money)


class Counterparty(Base):
    __tablename__ = "counterparty"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    name: Mapped[str]
    cvr: Mapped[str | None]
    kind: Mapped[str] = mapped_column(server_default="supplier")


class Document(Base):
    """Metadata of a stored file. The `search` column (tsvector) is generated in the database."""

    __tablename__ = "document"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    kind: Mapped[str]
    title: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="available")
    classification: Mapped[str] = mapped_column(server_default="internal")
    party_id: Mapped[uuid.UUID | None] = mapped_column(fk("party.id"))
    unit_id: Mapped[int | None] = mapped_column(fk("unit.id"))
    fiscal_year_id: Mapped[int | None] = mapped_column(fk("fiscal_year.id"))
    issued_date: Mapped[date | None]
    mime_type: Mapped[str] = mapped_column(server_default="application/pdf")
    size_bytes: Mapped[int | None]
    page_count: Mapped[int | None]
    sha256: Mapped[str]
    storage_key: Mapped[str | None]
    key_id: Mapped[str | None]
    wrapped_key: Mapped[bytes | None] = mapped_column(LargeBinary)
    extracted: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    content_text: Mapped[str | None] = mapped_column(deferred=True)
    retention_until: Mapped[date | None]
    legal_hold: Mapped[bool] = mapped_column(server_default=text("false"))
    supersedes_id: Mapped[int | None] = mapped_column(fk("document.id"))
    uploaded_by: Mapped[str | None]
    uploaded_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    erasure_requested_at: Mapped[datetime | None]
    deleted_at: Mapped[datetime | None]


class DocumentAccessLog(Base):
    __tablename__ = "document_access_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int | None] = mapped_column(fk("document.id", ondelete="CASCADE"))
    party_id: Mapped[uuid.UUID | None] = mapped_column(fk("party.id"))
    at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    actor: Mapped[str]
    role: Mapped[str]
    action: Mapped[str]
    detail: Mapped[dict] = mapped_column(JSONB, server_default="{}")


class WorkOrder(Base):
    __tablename__ = "work_order"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    ref: Mapped[str]
    type: Mapped[str]
    unit_id: Mapped[int | None] = mapped_column(fk("unit.id"))
    title: Mapped[str]
    requested_by_role: Mapped[str | None]
    requested_by_party: Mapped[uuid.UUID | None] = mapped_column(fk("party.id"))
    status: Mapped[str] = mapped_column(server_default="received")
    priority: Mapped[str] = mapped_column(server_default="normal")
    contractor_id: Mapped[int | None] = mapped_column(fk("counterparty.id"))
    received_date: Mapped[date] = mapped_column(server_default=text("current_date"))
    due_date: Mapped[date | None]
    est_cost: Mapped[Decimal | None] = mapped_column(Money)
    actual_cost: Mapped[Decimal | None] = mapped_column(Money)
    payer: Mapped[str | None]
    approval_ref: Mapped[str | None]
    next_action: Mapped[str | None]
    notes: Mapped[str | None]
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"), onupdate=text("now()"))


class Invoice(Base):
    __tablename__ = "invoice"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    counterparty_id: Mapped[int] = mapped_column(fk("counterparty.id"))
    invoice_no: Mapped[str]
    issue_date: Mapped[date]
    due_date: Mapped[date | None]
    amount_excl_vat: Mapped[Decimal] = mapped_column(Money)
    vat_amount: Mapped[Decimal] = mapped_column(Money, server_default=FetchedValue())  # trigger: default VAT
    amount_total: Mapped[Decimal] = mapped_column(Money, Computed("amount_excl_vat + vat_amount"))
    status: Mapped[str] = mapped_column(server_default="received")
    document_id: Mapped[int | None] = mapped_column(fk("document.id"))
    work_order_id: Mapped[int | None] = mapped_column(fk("work_order.id"))
    notes: Mapped[str | None]

    lines: Mapped[list["InvoiceLine"]] = relationship(cascade="all, delete-orphan", lazy="selectin")


class InvoiceLine(Base):
    __tablename__ = "invoice_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(fk("invoice.id", ondelete="CASCADE"))
    account_id: Mapped[int] = mapped_column(fk("account.id"))
    unit_id: Mapped[int | None] = mapped_column(fk("unit.id"))
    description: Mapped[str | None]
    amount_excl_vat: Mapped[Decimal] = mapped_column(Money)
    vat_amount: Mapped[Decimal] = mapped_column(Money, server_default=FetchedValue())  # trigger: default VAT


class Charge(Base):
    __tablename__ = "charge"
    id: Mapped[int] = mapped_column(primary_key=True)
    unit_id: Mapped[int] = mapped_column(fk("unit.id"))
    fiscal_year_id: Mapped[int] = mapped_column(fk("fiscal_year.id"))
    account_id: Mapped[int] = mapped_column(fk("account.id"))
    kind: Mapped[str]
    period_start: Mapped[date]
    period_end: Mapped[date]
    due_date: Mapped[date]
    amount: Mapped[Decimal] = mapped_column(Money)                       # excl. VAT
    description: Mapped[str | None]
    vat_rate: Mapped[Decimal] = mapped_column(Numeric(5, 4), server_default=FetchedValue())  # trigger
    vat_amount: Mapped[Decimal] = mapped_column(Money, Computed("round(amount * vat_rate, 2)"))
    amount_total: Mapped[Decimal] = mapped_column(Money, Computed("amount + round(amount * vat_rate, 2)"))
    owner_invoice_id: Mapped[int | None] = mapped_column(fk("owner_invoice.id", ondelete="SET NULL"))


class Payment(Base):
    __tablename__ = "payment"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    direction: Mapped[str]
    amount: Mapped[Decimal] = mapped_column(Money)
    paid_date: Mapped[date]
    method: Mapped[str] = mapped_column(server_default="bank_transfer")
    bank_reference: Mapped[str | None]
    counterparty_id: Mapped[int | None] = mapped_column(fk("counterparty.id"))
    unit_id: Mapped[int | None] = mapped_column(fk("unit.id"))
    receipt_document_id: Mapped[int | None] = mapped_column(fk("document.id"))
    notes: Mapped[str | None]

    allocations: Mapped[list["PaymentAllocation"]] = relationship(cascade="all, delete-orphan", lazy="selectin")


class PaymentAllocation(Base):
    __tablename__ = "payment_allocation"
    id: Mapped[int] = mapped_column(primary_key=True)
    payment_id: Mapped[int] = mapped_column(fk("payment.id", ondelete="CASCADE"))
    invoice_id: Mapped[int | None] = mapped_column(fk("invoice.id"))
    charge_id: Mapped[int | None] = mapped_column(fk("charge.id"))
    amount: Mapped[Decimal] = mapped_column(Money)


# --- 5. Condition --------------------------------------------------------------------

class UnitImprovement(Base):
    __tablename__ = "unit_improvement"
    id: Mapped[int] = mapped_column(primary_key=True)
    unit_id: Mapped[int] = mapped_column(fk("unit.id"))
    work_order_id: Mapped[int | None] = mapped_column(fk("work_order.id"))
    category: Mapped[str]
    title: Mapped[str]
    description: Mapped[str | None]
    completed_date: Mapped[date]
    cost: Mapped[Decimal] = mapped_column(Money)
    paid_by: Mapped[str] = mapped_column(server_default="owner")
    approved: Mapped[bool] = mapped_column(server_default=text("false"))
    approval_ref: Mapped[str | None]
    lifespan_years: Mapped[int | None]
    depreciation: Mapped[str] = mapped_column(server_default="linear")
    registered_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class Deficit(Base):
    __tablename__ = "deficit"
    id: Mapped[int] = mapped_column(primary_key=True)
    unit_id: Mapped[int | None] = mapped_column(fk("unit.id"))
    building_id: Mapped[int | None] = mapped_column(fk("building.id"))
    component: Mapped[str]
    title: Mapped[str]
    description: Mapped[str | None]
    severity: Mapped[str] = mapped_column(server_default="medium")
    status: Mapped[str] = mapped_column(server_default="open")
    source: Mapped[str] = mapped_column(server_default="inspection")
    responsibility: Mapped[str] = mapped_column(server_default="unknown")
    identified_date: Mapped[date] = mapped_column(server_default=text("current_date"))
    due_date: Mapped[date | None]
    estimated_cost: Mapped[Decimal | None] = mapped_column(Money)
    resolved_date: Mapped[date | None]
    resolved_by_improvement_id: Mapped[int | None] = mapped_column(fk("unit_improvement.id"))
    work_order_id: Mapped[int | None] = mapped_column(fk("work_order.id"))


# --- Document links ------------------------------------------------------------------------

class ImprovementDocument(Base):
    __tablename__ = "improvement_document"
    improvement_id: Mapped[int] = mapped_column(fk("unit_improvement.id", ondelete="CASCADE"), primary_key=True)
    document_id: Mapped[int] = mapped_column(fk("document.id", ondelete="CASCADE"), primary_key=True)


class DeficitDocument(Base):
    __tablename__ = "deficit_document"
    deficit_id: Mapped[int] = mapped_column(fk("deficit.id", ondelete="CASCADE"), primary_key=True)
    document_id: Mapped[int] = mapped_column(fk("document.id", ondelete="CASCADE"), primary_key=True)


class SaleDocument(Base):
    __tablename__ = "sale_document"
    sale_id: Mapped[int] = mapped_column(fk("sale.id", ondelete="CASCADE"), primary_key=True)
    document_id: Mapped[int] = mapped_column(fk("document.id", ondelete="CASCADE"), primary_key=True)


class WorkOrderDocument(Base):
    __tablename__ = "work_order_document"
    work_order_id: Mapped[int] = mapped_column(fk("work_order.id", ondelete="CASCADE"), primary_key=True)
    document_id: Mapped[int] = mapped_column(fk("document.id", ondelete="CASCADE"), primary_key=True)

# --- 6. Documents: owner invoices, board and meetings (db/migrations/0002_documents.sql) -----------

class OwnerInvoice(Base):
    __tablename__ = "owner_invoice"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    unit_id: Mapped[int] = mapped_column(fk("unit.id"))
    invoice_no: Mapped[str]
    issue_date: Mapped[date]
    due_date: Mapped[date]
    status: Mapped[str] = mapped_column(server_default="issued")
    document_id: Mapped[int | None] = mapped_column(fk("document.id"))
    notes: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    charges: Mapped[list["Charge"]] = relationship(lazy="selectin", order_by="Charge.due_date")


class BoardMembership(Base):
    __tablename__ = "board_membership"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    party_id: Mapped[uuid.UUID] = mapped_column(fk("party.id"))
    role: Mapped[str]
    valid_from: Mapped[date]
    valid_to: Mapped[date | None]


class Meeting(Base):
    __tablename__ = "meeting"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    meeting_type: Mapped[str] = mapped_column(server_default="board")
    title: Mapped[str | None]
    meeting_date: Mapped[date]
    start_time: Mapped[time | None]
    end_time: Mapped[time | None]
    place: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="planned")
    notice_sent_date: Mapped[date | None]
    intro: Mapped[str | None]
    contact: Mapped[str | None]
    quorum: Mapped[str | None]
    minutes_approved_date: Mapped[date | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class MeetingItem(Base):
    __tablename__ = "meeting_item"
    id: Mapped[int] = mapped_column(primary_key=True)
    meeting_id: Mapped[int] = mapped_column(fk("meeting.id", ondelete="CASCADE"))
    parent_id: Mapped[int | None] = mapped_column(fk("meeting_item.id", ondelete="CASCADE"))
    position: Mapped[int]
    title: Mapped[str]
    description: Mapped[str | None]
    kind: Mapped[str | None]
    presenter_party: Mapped[uuid.UUID | None] = mapped_column(fk("party.id"))
    duration_minutes: Mapped[int | None]
    work_order_id: Mapped[int | None] = mapped_column(fk("work_order.id"))
    deficit_id: Mapped[int | None] = mapped_column(fk("deficit.id"))
    sale_id: Mapped[int | None] = mapped_column(fk("sale.id"))
    notes: Mapped[str | None]
    decision: Mapped[str | None]
    votes_for: Mapped[int | None]
    votes_against: Mapped[int | None]
    votes_abstain: Mapped[int | None]
    majority: Mapped[str | None]


class MeetingAttendance(Base):
    __tablename__ = "meeting_attendance"
    id: Mapped[int] = mapped_column(primary_key=True)
    meeting_id: Mapped[int] = mapped_column(fk("meeting.id", ondelete="CASCADE"))
    party_id: Mapped[uuid.UUID | None] = mapped_column(fk("party.id"))
    counterparty_id: Mapped[int | None] = mapped_column(fk("counterparty.id"))
    role: Mapped[str] = mapped_column(server_default="member")
    attendance: Mapped[str] = mapped_column(server_default="invited")
    proxy_holder_party: Mapped[uuid.UUID | None] = mapped_column(fk("party.id"))
    represents_unit_id: Mapped[int | None] = mapped_column(fk("unit.id"))


class ActionItem(Base):
    __tablename__ = "action_item"
    id: Mapped[int] = mapped_column(primary_key=True)
    meeting_item_id: Mapped[int] = mapped_column(fk("meeting_item.id", ondelete="CASCADE"))
    title: Mapped[str]
    owner_party: Mapped[uuid.UUID | None] = mapped_column(fk("party.id"))
    due_date: Mapped[date | None]
    status: Mapped[str] = mapped_column(server_default="open")
    done_date: Mapped[date | None]
    work_order_id: Mapped[int | None] = mapped_column(fk("work_order.id"))


# --- 0003: valuation reports (vurderingsrapporter) ----------------------------------

class ValuationReport(Base):
    __tablename__ = "valuation_report"
    id: Mapped[int] = mapped_column(primary_key=True)
    unit_id: Mapped[int] = mapped_column(fk("unit.id", ondelete="CASCADE"))
    sale_id: Mapped[int | None] = mapped_column(fk("sale.id", ondelete="SET NULL"))
    report_date: Mapped[date]
    purpose: Mapped[str] = mapped_column(server_default="sale")
    status: Mapped[str] = mapped_column(server_default="final")
    valuer_id: Mapped[int | None] = mapped_column(fk("counterparty.id"))
    reference: Mapped[str | None]
    document_id: Mapped[int | None] = mapped_column(fk("document.id"))
    notes: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    items: Mapped[list["ValuationItem"]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by="ValuationItem.id")


class ValuationItem(Base):
    __tablename__ = "valuation_item"
    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[int] = mapped_column(fk("valuation_report.id", ondelete="CASCADE"))
    kind: Mapped[str]
    item_ref: Mapped[str | None]
    title: Mapped[str]
    description: Mapped[str | None]
    amount: Mapped[Decimal] = mapped_column(Money)
    deficit_id: Mapped[int | None] = mapped_column(fk("deficit.id", ondelete="SET NULL"))
    improvement_id: Mapped[int | None] = mapped_column(fk("unit_improvement.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(server_default="registered")
    status_date: Mapped[date | None]


# --- 0005_bookkeeping -----------------------------------------------------------------

class BankAccount(Base):
    __tablename__ = "bank_account"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    name: Mapped[str]
    reg_no: Mapped[str | None]
    account_no: Mapped[str | None]
    ledger_account_id: Mapped[int] = mapped_column(fk("account.id"))
    active: Mapped[bool] = mapped_column(server_default=text("true"))


class ImportBatch(Base):
    __tablename__ = "import_batch"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    bank_account_id: Mapped[int] = mapped_column(fk("bank_account.id"))
    file_name: Mapped[str]
    file_sha256: Mapped[str]
    imported_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    imported_by: Mapped[str | None]
    rows_read: Mapped[int] = mapped_column(server_default="0")
    rows_inserted: Mapped[int] = mapped_column(server_default="0")
    rows_duplicate: Mapped[int] = mapped_column(server_default="0")
    rows_rejected: Mapped[int] = mapped_column(server_default="0")
    date_from: Mapped[date | None]
    date_to: Mapped[date | None]


class BankTransaction(Base):
    __tablename__ = "bank_transaction"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    bank_account_id: Mapped[int] = mapped_column(fk("bank_account.id"))
    import_batch_id: Mapped[int | None] = mapped_column(fk("import_batch.id"))
    booking_date: Mapped[date]
    value_date: Mapped[date | None]
    amount: Mapped[Decimal] = mapped_column(Money)
    text: Mapped[str] = mapped_column(server_default="")
    counterparty: Mapped[str | None]
    reference: Mapped[str | None]
    external_id: Mapped[str | None]
    balance_after: Mapped[Decimal | None] = mapped_column(Money)
    source_row: Mapped[int | None]
    fingerprint: Mapped[str]
    account_id: Mapped[int | None] = mapped_column(fk("account.id"))
    status: Mapped[str] = mapped_column(server_default="new")
    journal_entry_id: Mapped[int | None] = mapped_column(fk("journal_entry.id"))
    payment_id: Mapped[int | None] = mapped_column(fk("payment.id"))
    notes: Mapped[str | None]


class CategorizationRule(Base):
    __tablename__ = "categorization_rule"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    pattern: Mapped[str]
    account_id: Mapped[int] = mapped_column(fk("account.id"))
    direction: Mapped[str | None]
    min_amount: Mapped[Decimal | None] = mapped_column(Money)
    max_amount: Mapped[Decimal | None] = mapped_column(Money)
    priority: Mapped[int] = mapped_column(server_default="100")
    note: Mapped[str | None]
    active: Mapped[bool] = mapped_column(server_default=text("true"))


class JournalEntry(Base):
    __tablename__ = "journal_entry"
    id: Mapped[int] = mapped_column(primary_key=True)
    association_id: Mapped[int] = mapped_column(fk("association.id"))
    voucher_no: Mapped[str]
    entry_date: Mapped[date]
    description: Mapped[str]
    source: Mapped[str] = mapped_column(server_default="manual")
    bank_transaction_id: Mapped[int | None] = mapped_column(fk("bank_transaction.id"))
    reverses_id: Mapped[int | None] = mapped_column(fk("journal_entry.id"))
    document_id: Mapped[int | None] = mapped_column(fk("document.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    created_by: Mapped[str | None]

    lines: Mapped[list["JournalLine"]] = relationship(lazy="selectin", order_by="JournalLine.id")


class JournalLine(Base):
    __tablename__ = "journal_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    journal_entry_id: Mapped[int] = mapped_column(fk("journal_entry.id"))
    account_id: Mapped[int] = mapped_column(fk("account.id"))
    amount: Mapped[Decimal] = mapped_column(Money)
    unit_id: Mapped[int | None] = mapped_column(fk("unit.id"))
    description: Mapped[str | None]
