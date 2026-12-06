"""Pydantic request/response models. Literal types mirror the CHECK constraints in db/schema.sql."""

import uuid
from datetime import date, datetime, time
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator

Money = Annotated[Decimal, Field(max_digits=14, decimal_places=2)]
PositiveMoney = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=2)]
Share = Annotated[Decimal, Field(gt=0, le=1, max_digits=5, decimal_places=4)]
Payer = Literal["owner", "association", "insurance", "shared"]
VatRate = Annotated[Decimal, Field(ge=0, lt=1, max_digits=5, decimal_places=4)]
VAT_CENT = Decimal("0.01")


def vat_of(amount: Decimal, rate: Decimal) -> Decimal:
    """VAT on an amount, rounded to øre half away from zero (as round() in PostgreSQL)."""
    from decimal import ROUND_HALF_UP
    return (amount * rate).quantize(VAT_CENT, rounding=ROUND_HALF_UP)


class _Base(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")


def partial(model: type[BaseModel], name: str) -> type[BaseModel]:
    """PATCH body: every field of `model` optional, no defaults applied."""
    fields: dict[str, Any] = {
        k: (f.annotation | None, None) for k, f in model.model_fields.items()
    }
    return create_model(name, __base__=_Base, **fields)


# --- Structure --------------------------------------------------------------------

class AssociationIn(_Base):
    name: str
    cvr: str | None = None
    address: str | None = Field(None, description="Postal address; one line per row or comma-separated")
    fiscal_year_start_month: int = Field(1, ge=1, le=12)
    # 0002_documents: sender details for letterheads and owner invoices
    email: str | None = None
    phone: str | None = None
    website: str | None = None
    bank_reg: str | None = Field(None, pattern=r"^[0-9]{4}$")
    bank_account: str | None = Field(None, pattern=r"^[0-9]{1,10}$")
    vat_registered: bool = False
    payment_days: int = Field(14, ge=0, le=90)
    document_style: dict[str, Any] = Field(default_factory=dict,
                                           description="pyabf.documents.HouseStyle overrides")
    # 0003: VAT rate for new charges and invoices that don't give one
    default_vat_rate: VatRate = Decimal("0.25")


class AssociationOut(AssociationIn):
    id: int
    created_at: datetime


class BuildingIn(_Base):
    association_id: int
    name: str
    address: str | None = None
    bfe_number: int | None = None
    built_year: int | None = None


class BuildingOut(BuildingIn):
    id: int


class UnitTypeIn(_Base):
    association_id: int
    code: str
    name: str
    category: Literal["residential", "commercial", "storage", "parking", "other"] = "residential"
    rooms: int | None = Field(None, ge=0)
    typical_area_m2: Decimal | None = Field(None, gt=0)
    description: str | None = None


class UnitTypeOut(UnitTypeIn):
    id: int


class UnitIn(_Base):
    association_id: int
    building_id: int | None = None
    unit_type_id: int
    unit_no: str
    address: str | None = None
    floor: str | None = None
    door: str | None = None
    area_m2: Decimal = Field(gt=0)
    rooms: int | None = Field(None, ge=0)
    allocation_numerator: Decimal = Field(ge=0, description="fordelingstal")
    bbr_unit_id: uuid.UUID | None = None
    active: bool = True


class UnitOut(UnitIn):
    id: int


# --- Parties and ownership -----------------------------------------------------------

class PartyIn(_Base):
    kind: Literal["person", "company", "estate", "association", "unknown"] = "person"


class PartyOut(PartyIn):
    id: uuid.UUID
    created_at: datetime
    erased_at: datetime | None


class PartyIdentityIn(_Base):
    full_name: str
    email: str | None = None
    phone: str | None = None
    postal_address: str | None = None


class PartyIdentityOut(PartyIdentityIn):
    party_id: uuid.UUID
    updated_at: datetime


class OwnershipIn(_Base):
    unit_id: int
    party_id: uuid.UUID
    share: Share = Decimal(1)
    valid_from: date
    valid_to: date | None = None


class OwnershipOut(OwnershipIn):
    id: int
    sale_id: int | None


# --- Sales --------------------------------------------------------------------------------

SaleAmountKind = Literal["purchase_price", "chattels", "improvements", "deduction", "arrears_settled",
                         "owner_change_fee", "reserve_fund_share", "other"]


class SalePartyIn(_Base):
    party_id: uuid.UUID
    role: Literal["seller", "buyer"]
    share: Share = Decimal(1)


class SaleAmountIn(_Base):
    kind: SaleAmountKind
    amount: PositiveMoney
    description: str | None = None


class SaleAmountOut(SaleAmountIn):
    id: int
    valuation_item_id: int | None = None


class SaleIn(_Base):
    unit_id: int
    status: Literal["agreed", "completed", "cancelled"] = "agreed"
    sale_type: Literal["free_market", "family", "forced", "other"] = "free_market"
    source: Literal["land_registry", "administrator", "owner_notice", "estate_agent", "other"] = "administrator"
    agreement_date: date | None = None
    takeover_date: date
    area_m2_at_sale: Decimal | None = Field(None, gt=0)
    notes: str | None = None
    parties: list[SalePartyIn] = []
    amounts: list[SaleAmountIn] = []


class SaleOut(SaleIn):
    id: int
    created_at: datetime
    amounts: list[SaleAmountOut] = []


class SaleSummary(_Base):
    sale_id: int
    unit_id: int
    unit_no: str
    unit_type: str
    status: str
    sale_type: str
    agreement_date: date | None
    takeover_date: date
    area_m2: Decimal
    purchase_price: Decimal
    chattels: Decimal
    arrears_settled: Decimal
    price_per_m2: Decimal
    improvements: Decimal
    deductions: Decimal
    total_price: Decimal = Field(description="purchase price + chattels + improvements - deductions")


# --- Finance --------------------------------------------------------------------------------

class FiscalYearIn(_Base):
    association_id: int
    label: str
    start_date: date
    end_date: date
    closed: bool = False


class FiscalYearOut(FiscalYearIn):
    id: int


ReportGroup = Literal[
    "boligafgift", "leje_bolig", "leje_erhverv", "andre_indtaegter", "ejendomsskatter", "forsikringer", "forbrug",
    "administration", "drift", "vedligehold_loebende", "vedligehold_genopretning", "gi", "afskrivninger",
    "renteindtaegter", "finansielle_udgifter", "ejendom", "driftsmidler", "tilgodehavender", "likvider",
    "prioritetsgaeld", "kortfristet_gaeld", "andelsindskud", "reserver", "overfoert_resultat"]


class AccountIn(_Base):
    association_id: int
    number: str
    name: str
    kind: Literal["income", "expense", "asset", "liability", "equity"]
    parent_id: int | None = None
    report_group: ReportGroup | None = Field(None, description="Line in the annual accounts (pyabf.bookkeeping.GROUPS)")
    vat_code: Literal["exempt", "standard", "outside"] = "outside"
    tax_class: Literal["member", "letting", "financial", "common", "none"] = "common"


class AccountOut(AccountIn):
    id: int


class BudgetLineIn(_Base):
    fiscal_year_id: int
    account_id: int
    amount: Money


class BudgetLineOut(BudgetLineIn):
    pass


class CounterpartyIn(_Base):
    association_id: int
    name: str
    cvr: str | None = None
    kind: Literal["contractor", "supplier", "utility", "administrator", "authority",
                  "insurer", "bank", "other"] = "supplier"


class CounterpartyOut(CounterpartyIn):
    id: int


DocumentKind = Literal[
    # accounting material (Bookkeeping Act)
    "invoice", "receipt", "credit_note", "quote", "statement", "owner_invoice", "payment_reminder",
    # sales and valuation
    "sales_statement", "sales_notice", "valuation_report",
    # the building
    "inspection_report", "condition_report", "energy_label",
    # agreements and governance
    "contract", "insurance_policy", "agenda", "minutes", "bylaws",
    # correspondence and the rest
    "letter", "notice", "photo", "other"]
Classification = Literal["public", "internal", "personal", "sensitive"]


class DocumentOut(_Base):
    """Metadata only. The file is at /documents/{id}/content and the text at /documents/{id}/text."""

    id: int
    association_id: int
    kind: str
    title: str
    status: str
    classification: str
    party_id: uuid.UUID | None
    unit_id: int | None
    fiscal_year_id: int | None
    issued_date: date | None
    mime_type: str
    size_bytes: int | None
    page_count: int | None
    sha256: str
    extracted: dict
    retention_until: date | None
    legal_hold: bool
    supersedes_id: int | None
    uploaded_by: str | None
    uploaded_at: datetime
    erasure_requested_at: datetime | None
    deleted_at: datetime | None


class DocumentPatch(_Base):
    title: str | None = Field(None, min_length=1, max_length=200)
    kind: DocumentKind | None = None
    classification: Classification | None = None
    issued_date: date | None = None
    party_id: uuid.UUID | None = None
    unit_id: int | None = None
    fiscal_year_id: int | None = None
    retention_until: date | None = None
    legal_hold: bool | None = None


class DocumentLinkIn(_Base):
    target: Literal["invoice", "payment_receipt", "sale", "improvement", "deficit", "work_order",
                    "owner_invoice", "valuation_report"]
    target_id: int


class GeneratedDocumentIn(_Base):
    """A document rendered by the API (see /generate/render), to be archived as PDF."""

    association_id: int
    render_kind: Literal["invoice", "agenda", "minutes", "sales_notice", "notice"]
    data: dict[str, Any]
    style: dict[str, Any] = {}
    kind: DocumentKind | None = Field(None, description="Document kind; default from render_kind "
                                      "(invoice -> owner_invoice). Use payment_reminder or letter as fits.")
    title: str = Field(..., max_length=200, description="Shown in lists: no names of people")
    classification: Classification | None = None
    issued_date: date | None = None
    party_id: uuid.UUID | None = None
    unit_id: int | None = None
    fiscal_year_id: int | None = None


class DocumentSearchHit(_Base):
    id: int
    title: str
    kind: str
    classification: str
    issued_date: date | None
    rank: float
    snippet: str | None


class WorkOrderIn(_Base):
    association_id: int
    ref: str = Field(pattern=r"^WO-\d{4}-\d{3,}$")
    type: Literal["alteration", "repair", "maintenance", "common_area", "other"]
    unit_id: int | None = None
    title: str
    requested_by_role: Literal["owner", "board", "administrator", "other"] | None = None
    requested_by_party: uuid.UUID | None = None
    status: Literal["received", "info_requested", "under_review", "quote_requested", "approved",
                    "approved_with_conditions", "rejected", "ordered", "in_progress", "completed",
                    "inspected", "closed", "cancelled"] = "received"
    priority: Literal["low", "normal", "high", "urgent"] = "normal"
    contractor_id: int | None = None
    received_date: date | None = None
    due_date: date | None = None
    est_cost: PositiveMoney | None = None
    actual_cost: PositiveMoney | None = None
    payer: Payer | None = None
    approval_ref: str | None = None
    next_action: str | None = None
    notes: str | None = None


class WorkOrderOut(WorkOrderIn):
    id: int
    received_date: date
    updated_at: datetime


class InvoiceLineIn(_Base):
    account_id: int
    unit_id: int | None = None
    description: str | None = None
    amount_excl_vat: Money
    vat_amount: Money | None = Field(None, description="Default: the association's VAT rate (25 %)")


class InvoiceLineOut(InvoiceLineIn):
    id: int
    vat_amount: Decimal


class InvoiceIn(_Base):
    association_id: int
    counterparty_id: int
    invoice_no: str
    issue_date: date
    due_date: date | None = None
    amount_excl_vat: Money
    vat_amount: Money | None = Field(None, description="Default: the sum of the lines' VAT, "
                                     "or the association's VAT rate (25 %) of amount_excl_vat")
    status: Literal["received", "approved", "paid", "disputed", "cancelled"] = "received"
    document_id: int | None = None
    work_order_id: int | None = None
    notes: str | None = None
    lines: list[InvoiceLineIn] = []

    @model_validator(mode="after")
    def _lines_balance(self):
        """Checked here when every VAT amount is given, else after the defaults are filled in."""
        if self.lines and self.vat_amount is not None and all(line.vat_amount is not None for line in self.lines):
            self.check_balance()
        return self

    def fill_vat(self, rate: Decimal) -> None:
        """Fill in VAT amounts not given, at `rate`, then check that the lines balance."""
        for line in self.lines:
            if line.vat_amount is None:
                line.vat_amount = vat_of(line.amount_excl_vat, rate)
        if self.vat_amount is None:
            self.vat_amount = (sum((line.vat_amount for line in self.lines), Decimal(0)) if self.lines
                               else vat_of(self.amount_excl_vat, rate))
        self.check_balance()

    def check_balance(self) -> None:
        if self.lines:
            total = sum((line.amount_excl_vat + line.vat_amount for line in self.lines), Decimal(0))
            if total != self.amount_excl_vat + self.vat_amount:
                raise ValueError(f"invoice lines sum to {total}, header total is "
                                 f"{self.amount_excl_vat + self.vat_amount}")


class InvoiceOut(InvoiceIn):
    id: int
    vat_amount: Decimal
    amount_total: Decimal
    lines: list[InvoiceLineOut] = []


class ChargeIn(_Base):
    unit_id: int
    fiscal_year_id: int
    account_id: int
    kind: Literal["common_charge", "reserve_fund", "extra_charge", "heating_aconto",
                  "water_aconto", "fee", "other"]
    period_start: date
    period_end: date
    due_date: date
    amount: Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=2,
                                     description="Amount excl. VAT")]
    description: str | None = None
    vat_rate: VatRate | None = Field(None, description="Default: the association's rate (25 %)")


class ChargeOut(ChargeIn):
    id: int
    vat_rate: Decimal
    vat_amount: Decimal
    amount_total: Decimal
    owner_invoice_id: int | None = None


class ChargeGenerate(_Base):
    """Split an annual amount over all active units by fordelingstal, in N instalments."""

    association_id: int
    fiscal_year_id: int
    account_id: int
    kind: Literal["common_charge", "reserve_fund", "extra_charge", "heating_aconto", "water_aconto"]
    annual_amount: Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=2)]
    instalments: Literal[1, 2, 4, 12] = 12
    due_day: int = Field(1, ge=1, le=28)
    description: str | None = None
    vat_rate: VatRate | None = Field(None, description="Default: the association's rate (25 %); "
                                     "annual_amount is excl. VAT")


class AllocationIn(_Base):
    invoice_id: int | None = None
    charge_id: int | None = None
    amount: Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=2)]

    @model_validator(mode="after")
    def _one_target(self):
        if (self.invoice_id is None) == (self.charge_id is None):
            raise ValueError("set exactly one of invoice_id or charge_id")
        return self


class AllocationOut(AllocationIn):
    id: int


class PaymentIn(_Base):
    association_id: int
    direction: Literal["in", "out"]
    amount: Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=2)]
    paid_date: date
    method: Literal["bank_transfer", "betalingsservice", "card", "mobilepay", "cash",
                    "offset", "other"] = "bank_transfer"
    bank_reference: str | None = None
    counterparty_id: int | None = None
    unit_id: int | None = None
    receipt_document_id: int | None = None
    notes: str | None = None
    allocations: list[AllocationIn] = []

    @model_validator(mode="after")
    def _check(self):
        if self.direction == "out" and self.counterparty_id is None:
            raise ValueError("outgoing payments need counterparty_id")
        if sum((a.amount for a in self.allocations), Decimal(0)) > self.amount:
            raise ValueError("allocations exceed the payment amount")
        return self


class PaymentOut(PaymentIn):
    id: int
    allocations: list[AllocationOut] = []


class UnitBalance(_Base):
    unit_id: int
    unit_no: str
    charged: Decimal
    paid: Decimal
    outstanding: Decimal
    overdue: Decimal


# --- Condition ------------------------------------------------------------------------------

class ImprovementIn(_Base):
    unit_id: int
    work_order_id: int | None = None
    category: Literal["kitchen", "bathroom", "floor", "windows", "doors", "electrical",
                      "plumbing", "heating", "walls", "balcony", "other"]
    title: str
    description: str | None = None
    completed_date: date
    cost: PositiveMoney
    paid_by: Payer = "owner"
    approved: bool = False
    approval_ref: str | None = None
    lifespan_years: int | None = Field(None, gt=0)
    depreciation: Literal["linear", "none"] = "linear"

    @model_validator(mode="after")
    def _lifespan(self):
        if self.depreciation == "linear" and self.lifespan_years is None:
            raise ValueError("linear depreciation needs lifespan_years")
        return self


class ImprovementOut(ImprovementIn):
    id: int
    registered_at: datetime


class DeficitIn(_Base):
    unit_id: int | None = None
    building_id: int | None = None
    component: str
    title: str
    description: str | None = None
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    status: Literal["open", "planned", "in_progress", "resolved", "wont_fix"] = "open"
    source: Literal["inspection", "owner_report", "board", "condition_report",
                    "energy_label", "authority", "other"] = "inspection"
    responsibility: Literal["owner", "association", "shared", "unknown"] = "unknown"
    identified_date: date | None = None
    due_date: date | None = None
    estimated_cost: PositiveMoney | None = None
    resolved_date: date | None = None
    resolved_by_improvement_id: int | None = None
    work_order_id: int | None = None

    @model_validator(mode="after")
    def _check(self):
        if self.unit_id is None and self.building_id is None:
            raise ValueError("set unit_id or building_id")
        if (self.status == "resolved") != (self.resolved_date is not None):
            raise ValueError("resolved_date is required exactly when status is 'resolved'")
        return self


class DeficitOut(DeficitIn):
    id: int
    identified_date: date


class UnitCondition(_Base):
    unit_id: int
    unit_no: str
    open_deficits: int
    open_high_or_critical: int
    open_deficit_est_cost: Decimal
    improvements: int
    improvement_cost: Decimal
    improvement_remaining_value: Decimal


# --- Documents: owner invoices, board and meetings (0002_documents) --------------------------

class OwnerInvoiceOut(_Base):
    id: int
    association_id: int
    unit_id: int
    invoice_no: str
    issue_date: date
    due_date: date
    status: Literal["issued", "cancelled"]
    document_id: int | None
    notes: str | None
    created_at: datetime
    charges: list[ChargeOut] = []


class OwnerInvoicePatch(_Base):
    status: Literal["issued", "cancelled"] | None = None
    document_id: int | None = None
    notes: str | None = None


class BoardMembershipIn(_Base):
    association_id: int
    party_id: uuid.UUID
    role: Literal["chair", "vice_chair", "treasurer", "secretary", "member", "alternate"]
    valid_from: date
    valid_to: date | None = None


class BoardMembershipOut(BoardMembershipIn):
    id: int


MeetingType = Literal["board", "general", "extraordinary", "committee", "other"]


class MeetingIn(_Base):
    association_id: int
    meeting_type: MeetingType = "board"
    title: str | None = None
    meeting_date: date
    start_time: time | None = None
    end_time: time | None = None
    place: str | None = None
    status: Literal["planned", "notice_sent", "held", "minutes_approved", "cancelled"] = "planned"
    notice_sent_date: date | None = None
    intro: str | None = None
    contact: str | None = None
    quorum: str | None = None
    minutes_approved_date: date | None = None


class MeetingOut(MeetingIn):
    id: int
    created_at: datetime


class MeetingItemIn(_Base):
    meeting_id: int
    parent_id: int | None = None
    position: int = Field(gt=0)
    title: str
    description: str | None = None
    kind: Literal["decision", "orientation", "discussion"] | None = None
    presenter_party: uuid.UUID | None = None
    duration_minutes: int | None = Field(None, gt=0)
    work_order_id: int | None = None
    deficit_id: int | None = None
    sale_id: int | None = None
    notes: str | None = None
    decision: str | None = None
    votes_for: int | None = Field(None, ge=0)
    votes_against: int | None = Field(None, ge=0)
    votes_abstain: int | None = Field(None, ge=0)
    majority: str | None = None


class MeetingItemOut(MeetingItemIn):
    id: int


class MeetingAttendanceIn(_Base):
    meeting_id: int
    party_id: uuid.UUID | None = None
    counterparty_id: int | None = None
    role: Literal["member", "chair", "minute_taker", "owner", "administrator", "auditor", "guest"] = "member"
    attendance: Literal["invited", "present", "absent", "proxy"] = "invited"
    proxy_holder_party: uuid.UUID | None = None
    represents_unit_id: int | None = None

    @model_validator(mode="after")
    def _check(self):
        if (self.party_id is None) == (self.counterparty_id is None):
            raise ValueError("set exactly one of party_id or counterparty_id")
        if (self.attendance == "proxy") != (self.proxy_holder_party is not None):
            raise ValueError("proxy_holder_party is required exactly when attendance is 'proxy'")
        return self


class MeetingAttendanceOut(MeetingAttendanceIn):
    id: int


class ActionItemIn(_Base):
    meeting_item_id: int
    title: str
    owner_party: uuid.UUID | None = None
    due_date: date | None = None
    status: Literal["open", "done", "cancelled"] = "open"
    done_date: date | None = None
    work_order_id: int | None = None


class ActionItemOut(ActionItemIn):
    id: int


# --- Valuation reports (0003) --------------------------------------------------------

ValuationItemKind = Literal["deduction", "improvement", "chattels"]


class ValuationItemIn(_Base):
    kind: ValuationItemKind
    item_ref: str | None = Field(None, description="Item number in the report, e.g. '3.1'")
    title: str
    description: str | None = None
    amount: PositiveMoney
    deficit_id: int | None = None
    improvement_id: int | None = None
    status: Literal["registered", "remedied", "waived"] = "registered"
    status_date: date | None = None

    @model_validator(mode="after")
    def _status_date(self):
        if self.status != "registered" and self.status_date is None:
            raise ValueError("status_date is required when an item is remedied or waived")
        return self


class ValuationItemNew(ValuationItemIn):
    report_id: int


class ValuationItemOut(ValuationItemIn):
    id: int
    report_id: int


class ValuationReportIn(_Base):
    unit_id: int
    sale_id: int | None = None
    report_date: date
    purpose: Literal["sale", "periodic", "reassessment", "other"] = "sale"
    status: Literal["draft", "final", "disputed", "superseded"] = "final"
    valuer_id: int | None = Field(None, description="Counterparty (the valuer's firm)")
    reference: str | None = None
    document_id: int | None = None
    notes: str | None = None
    items: list[ValuationItemIn] = []


class ValuationReportOut(ValuationReportIn):
    id: int
    created_at: datetime
    items: list[ValuationItemOut] = []


class UnitDeduction(_Base):
    unit_id: int
    report_id: int
    report_date: date
    valuation_item_id: int
    item_ref: str | None
    title: str
    description: str | None
    amount: Decimal
    deficit_id: int | None


class UnitDeductions(_Base):
    unit_id: int
    report_id: int | None
    report_date: date | None
    total: Decimal
    items: list[UnitDeduction]


# --- Bookkeeping (0005) ---------------------------------------------------------------------

class BankAccountIn(_Base):
    association_id: int
    name: str
    reg_no: str | None = Field(None, pattern=r"^[0-9]{4}$")
    account_no: str | None = Field(None, pattern=r"^[0-9]{1,10}$")
    ledger_account_id: int = Field(description="Asset account the bank account is booked on, e.g. 5300")
    active: bool = True


class BankAccountOut(BankAccountIn):
    id: int


class CategorizationRuleIn(_Base):
    association_id: int
    pattern: str = Field(description="Regular expression, case-insensitive, on text and counterparty")
    account_id: int
    direction: Literal["in", "out"] | None = None
    min_amount: PositiveMoney | None = None
    max_amount: PositiveMoney | None = None
    priority: int = 100
    note: str | None = None
    active: bool = True


class CategorizationRuleOut(CategorizationRuleIn):
    id: int


class ImportBatchOut(_Base):
    id: int
    association_id: int
    bank_account_id: int
    file_name: str
    file_sha256: str
    imported_at: datetime
    imported_by: str | None
    rows_read: int
    rows_inserted: int
    rows_duplicate: int
    rows_rejected: int
    date_from: date | None
    date_to: date | None


class BankTransactionOut(_Base):
    id: int
    association_id: int
    bank_account_id: int
    import_batch_id: int | None
    booking_date: date
    value_date: date | None
    amount: Decimal
    text: str
    counterparty: str | None
    reference: str | None
    balance_after: Decimal | None
    source_row: int | None
    fingerprint: str
    account_id: int | None
    status: str
    journal_entry_id: int | None
    payment_id: int | None
    notes: str | None


class BankTransactionPatch(_Base):
    account_id: int | None = None
    status: Literal["new", "categorized", "ignored"] | None = None
    payment_id: int | None = None
    notes: str | None = None


class JournalLineIn(_Base):
    account_id: int
    amount: Money = Field(description="Debit positive, credit negative")
    unit_id: int | None = None
    description: str | None = None


class JournalLineOut(JournalLineIn):
    id: int


class JournalEntryIn(_Base):
    association_id: int
    entry_date: date
    description: str
    source: Literal["manual", "opening", "adjustment"] = "manual"
    document_id: int | None = None
    lines: list[JournalLineIn] = Field(min_length=2)


class JournalEntryOut(_Base):
    id: int
    association_id: int
    voucher_no: str
    entry_date: date
    description: str
    source: str
    bank_transaction_id: int | None
    reverses_id: int | None
    document_id: int | None
    created_by: str | None
    lines: list[JournalLineOut]


class SplitIn(_Base):
    lines: list[JournalLineIn] = Field(min_length=1, description="Counter lines; they must sum to minus the "
                                       "transaction's amount (debit positive)")


class ReverseIn(_Base):
    entry_date: date
    description: str | None = None
