# Owners' association database (starting point)

This folder sits beside the `pyabf` package and does not depend on it. It is a separate
starting point, not part of the installed library.

A PostgreSQL schema and a FastAPI REST API for an owners' association (*ejerforening*):
units and unit types, pseudonymous ownership, sales with their amounts, expenditure with
receipts and payments, registered improvements and deficits per unit, and encrypted storage
of documents (invoices, sales statements, valuations, reports) with Danish full-text search.

- `db/schema.sql` — the database (source of truth). 26 tables (25 in `oa`, 1 in `pii`), 5 reporting views; with the migrations below 43 tables and 8 views.
- `db/migrations/0002_documents.sql` — additive: sender details, gap-free invoice numbers, invoices to
  owners, board, meetings, agenda items, attendance and action items. See [Documents](#documents).
- `db/migrations/0003_vat_and_valuation.sql` — additive: 25 % VAT on charges and invoices by default,
  valuation reports and the deductions (fradrag) registered on a unit. See [VAT](#vat) and
  [Valuation reports and deductions](#valuation-reports-and-deductions).
- `db/migrations/0004_document_storage.sql` — encrypted document storage: `document` holds the
  metadata of files encrypted in S3-compatible object storage, with classification, retention,
  legal hold, erasure state and Danish full-text search; `document_access_log`;
  `work_order_document`. See [6. Documents](#6-document-storage) and [docs/GDPR.md](docs/GDPR.md).
- `db/migrations/0005_bookkeeping.sql` — additive: double-entry bookkeeping. Bank accounts, import
  batches and bank transactions with a unique fingerprint (no duplicates), categorisation rules,
  journal entries and lines that must balance and cannot be changed once posted, report groups on
  the chart of accounts, and closing of fiscal years. See [Bookkeeping](#bookkeeping).
- `db/roles.sql` — `oa_app` (the API, no access to personal data) and `oa_pii` (identity store).
- `app/` — FastAPI + SQLAlchemy 2. Interactive docs at `/docs`.
- `tests/` — end-to-end tests against a real PostgreSQL; storage and encryption tests without it.
- `docs/GDPR.md` — what personal data is where, legal bases, retention, rights, security measures,
  and what is still open before production.
- `docs/data-model.html` — interactive diagram of every table, column and foreign key. Open it in a
  browser. Rebuild it after a schema change with `python docs/extract_schema.py <database url>`.

## Data model

```mermaid
erDiagram
    association ||--o{ building : has
    association ||--o{ unit_type : defines
    association ||--o{ unit : has
    building ||--o{ unit : contains
    unit_type ||--o{ unit : "is type of"

    party ||--o| party_identity : "pii schema (erasable)"
    unit ||--o{ ownership : "owned via"
    party ||--o{ ownership : holds

    unit ||--o{ sale : "sold in"
    sale ||--o{ sale_party : "buyers / sellers"
    party ||--o{ sale_party : ""
    sale ||--o{ sale_amount : "price, chattels, fees"
    sale ||--o{ ownership : "starts"

    association ||--o{ fiscal_year : ""
    association ||--o{ account : "chart of accounts"
    fiscal_year ||--o{ budget_line : ""
    account ||--o{ budget_line : ""
    association ||--o{ counterparty : "suppliers, contractors"
    counterparty ||--o{ invoice : issues
    invoice ||--o{ invoice_line : "posted to"
    account ||--o{ invoice_line : ""
    unit ||--o{ charge : "owes (fællesudgifter)"
    fiscal_year ||--o{ charge : ""
    payment ||--o{ payment_allocation : settles
    invoice ||--o{ payment_allocation : ""
    charge ||--o{ payment_allocation : ""
    document ||--o{ invoice : "scan"
    document ||--o{ payment : "receipt"

    unit ||--o{ work_order : ""
    unit ||--o{ unit_improvement : registered
    unit ||--o{ deficit : "needs fixing"
    building ||--o{ deficit : "common areas"
    unit_improvement ||--o{ deficit : resolves
    work_order ||--o{ unit_improvement : ""
    work_order ||--o{ deficit : ""
    work_order ||--o{ invoice : ""
```

### 1. Units and unit types
`unit_type` is the template (code `2V`, 2 rooms, ~62 m², residential / commercial / storage / parking);
each `unit` is one apartment of a type, with its own area, address, and `allocation_numerator`
(*fordelingstal*) used to split common costs. Composite foreign keys make sure a unit's type and
building belong to the same association.

### 2. Owners, anonymously
People never appear in the `oa` schema. An owner, buyer or seller is a `party`: a random UUID and a
kind (person, company, estate). The only link from that UUID to a name and contact details is
`pii.party_identity`, in a separate schema that the API's database role cannot read.
`ownership` records who owned which unit when (`valid_from`–`valid_to`, co-ownership `share`), and an
exclusion constraint stops overlapping periods for the same party and unit.

### 3. Sales
`sale` covers any unit's sale, whether or not you are a party to it (source: land registry,
administrator, estate agent ...). Parties are optional pseudonyms in `sale_party`. Every amount is its
own row in `sale_amount` — purchase price, chattels, improvements, arrears settled, owner-change fee —
so you can add kinds without schema changes. `area_m2_at_sale` snapshots the area, so price per m²
stays right if the unit is later changed. `POST /sales/{id}/complete` ends the sellers' ownership and
starts the buyers' on the takeover date. `GET /sales/summary?unit_type=3V` gives price statistics per type,
with improvements, deductions and the total price (purchase price + chattels + improvements − deductions).

### 4. Expenditure, receipts and payments
- **Out:** `invoice` (header, VAT, generated total, link to the scanned `document`) → `invoice_line`
  (account, optionally the unit it concerns). The API rejects invoices whose lines don't add up.
- **In:** `charge` is what a unit owes for a period. `POST /charges/generate` splits an annual amount
  over active units by fordelingstal, in 1/2/4/12 instalments, rounded to øre so it sums exactly.
- **Money moving:** `payment` is one bank line, in or out, with an optional receipt `document`.
  `payment_allocation` matches it to one or more invoices/charges, so part-payments work.
- **Reports:** arrears per unit (`/reports/balances`), open invoices, budget vs actual per account.

### 5. Improvements and deficits
`unit_improvement` holds approved/registered work on a unit: category, date, cost, who paid,
board approval reference, lifespan and depreciation (same model as `pyabf.units.Improvement`).
`deficit` holds what needs fixing, on a unit or on a building's common areas, with severity,
responsibility (owner / association), estimated cost and status. A deficit can be resolved by an
improvement. Both can point to a `work_order` (same fields and lifecycle as the `oa-work-orders`
register). `v_unit_condition` gives open deficits and remaining improvement value per unit.

### 6. Document storage
Files go through the API, which checks, reads, encrypts and stores them:

```
POST /documents (multipart PDF)
  → is it a PDF? password-protected? active content (JavaScript, embedded files) → quarantined
  → extract text; mask CPR numbers; count e-mails and phone numbers → classification
  → suggest invoice fields (CVR, invoice no., dates, total) in `extracted`, for a person to confirm
  → encrypt with a new AES-256-GCM key → object storage at assoc/<id>/<sha256>
  → row in oa.document: metadata, encrypted key, masked text, retention date
```

| Endpoint | What it does |
|---|---|
| `POST /documents` | Upload a PDF (board, administrator) |
| `GET /documents?association_id=` | Documents the caller may see (metadata) |
| `GET /documents/search?association_id=&q=` | Danish full-text search, e.g. `q=faldstamme` finds "faldstammen" |
| `GET /documents/{id}` · `/content` · `/text` | Metadata · the original PDF (integrity-checked) · the masked text |
| `PATCH /documents/{id}` | Title, kind, classification, links to party/unit/year; legal hold and retention (administrator) |
| `POST /documents/{id}/links` | Attach to an invoice, payment receipt, sale, improvement, deficit, work order, owner invoice or valuation report |
| `POST /owner-invoices/{id}/archive` | Render an issued owner invoice as PDF and keep it here; sets `owner_invoice.document_id` |
| `POST /documents/generated` | Render edited `/generate` data (as `POST /generate/render`) and keep the PDF, e.g. a reminder, notice, agenda or minutes |
| `GET /documents/{id}/access-log` | Who did what with it (administrator, auditor) |
| `GET /documents/retention-policy` · `POST /documents/retention/run` | Retention rules · run the deletion job |
| `GET /parties/{id}/documents` · `POST /parties/{id}/documents/erasure` | GDPR access and erasure requests |

Kinds: accounting (`invoice`, `receipt`, `credit_note`, `quote`, `statement`, `owner_invoice`,
`payment_reminder`), sales and valuation (`sales_statement`, `sales_notice`, `valuation_report`),
the building (`inspection_report`, `condition_report`, `energy_label`), agreements and governance
(`contract`, `insurance_policy`, `agenda`, `minutes`, `bylaws`) and `letter`, `notice`, `photo`,
`other`. Each kind has a retention rule and a starting classification (`GET /documents/retention-policy`).

**Generated documents** (see [Documents](#documents)) go through the same pipeline when they are
archived: the PDF is rendered once more from the data that was sent, checked, classified (an
invoice or letter to an owner is `personal`), encrypted and given its retention date. For an owner
invoice the owner (when the unit has one) becomes the document's `party_id`, so the invoice shows up
in that owner's access request and is covered by an erasure request.

Storage is any S3-compatible server. `docker-compose.yml` starts SeaweedFS (Apache-2.0); Garage
or Ceph work the same way. `STORAGE_BACKEND=local` keeps files in a folder for development.

**Who can read what.** Until real authentication is added, the caller is taken from the headers
`X-Actor-Id` (a pseudonymous id), `X-Actor-Role` (`administrator`, `board`, `auditor`, `owner`)
and, for owners, `X-Actor-Party`, and only when `ACTOR_HEADERS_TRUSTED=1`. The rules are in
`app/access.py`: the board doesn't see `sensitive` documents, and owners see public documents and
their own.

### VAT

`association.default_vat_rate` (25 % unless changed) is used whenever a charge or invoice is created
without its own VAT:

- `charge.amount` is excl. VAT. `vat_rate` defaults to the association's rate; `vat_amount` and
  `amount_total` are computed (VAT rounded to øre per charge). What an owner owes, pays and is
  reminded of is `amount_total`: balances, arrears, owner invoices and reminders all use it.
  `POST /charges/generate` takes `annual_amount` excl. VAT and an optional `vat_rate`.
- `invoice` and `invoice_line`: without `vat_amount`, each line gets the default rate of its amount
  and the header gets the sum of the lines (or the rate of its own amount when it has no lines).
  Give `"vat_amount": "0"` for exempt supplies such as insurance.
- Charges that existed before the migration keep `vat_rate` 0, so their totals and any payments
  against them still match.
- Database triggers apply the same defaults to rows inserted with SQL.

Note: fællesudgifter and boligafgift are normally VAT-exempt (letting of real property), and an
association may only charge VAT if it is VAT-registered. If that applies to you, set
`default_vat_rate` to 0 on the association, or `vat_rate` to 0 on the charges in question.

### Valuation reports and deductions

A valuer's report (*vurderingsrapport*) on a unit is a `valuation_report` (date, valuer as a
counterparty, case number, the PDF as a `document`, optional sale, status `draft` / `final` /
`disputed` / `superseded`) with `valuation_item`s: `deduction` (fradrag, e.g. for a defect or poor
maintenance), `improvement` or `chattels`, each with the report's item number, an amount, optional
links to the `deficit` or `unit_improvement` it concerns, and a status (`registered`, or `remedied` /
`waived` with a date).

The deductions **registered on a unit** are the `registered` deduction items of its latest final
report (`v_unit_deduction`, `GET /units/{id}/deductions`).

| Endpoint | |
|---|---|
| `POST /valuation-reports` | A report with its items (`items: [...]`) |
| `GET/PATCH/DELETE /valuation-reports/{id}`, `/valuation-items/{id}` | Edit; e.g. mark an item `remedied` when the seller has fixed it |
| `GET /units/{id}/deductions` | The registered deductions and their total |
| `POST /valuation-reports/{id}/apply?sale_id=` | Copy the report's registered deductions onto the sale as `sale_amount` rows of kind `deduction`, one per item (`kinds=improvement&kinds=chattels` also copies those). Repeating it replaces the rows copied earlier, so a remedied item drops out. Only for a final report and an agreed sale |

The sales notice lists each deduction with its item number and subtracts it from the price. It uses
the sale's `deduction` amounts when there are any, else the registered deductions of the unit's
report. Without improvement or chattels amounts on the sale, it takes those from the report too, and
says under the price which report they come from. A defect covered by a deduction is not repeated
under "known issues".

## Documents

The `/generate` endpoints build documents from the database and render them with
[`pyabf.documents`](../README.md#documents-invoices-agendas-minutes-sales-notices) in the
association's house style. The builders (`app/documents/builders.py`) don't depend on pyabf; only
rendering does (`pip install -e "..[docs]"`; without it the render endpoints answer 501).

Every template has two endpoints:

| Endpoint | Returns |
|---|---|
| `POST /generate/<template>/prefill` | JSON draft: `data` (the pyabf data-file format), `style`, `missing` (what the database could not fill, shown as `[[...]]`), `sources` (the row ids used) |
| `POST /generate/<template>?format=pdf` | The file (`md`, `html` or `pdf`). Same body plus `overrides` (merged into `data`) and `style` |

| Template | Body | Filled from the database | Left to you |
|---|---|---|---|
| `owner-invoice` | `unit_id`, `charge_ids` or `due_from`/`due_to`, `issue_date` | Owners' names and address, unit, charge lines and periods with each charge's VAT rate, part-payments, due date, earlier arrears, bank details | Number (assigned on issue) |
| `payment-reminder` | `unit_id`, `as_of`, `reminder_no`, `reminder_fee` | Overdue charges, paid and outstanding per charge, total, deadline, owners, bank details | – |
| `sales-notice` | `unit_id`, `sale_id`, `as_of` | Address, floor, area (snapshot at sale), rooms, unit type, purchase price, chattels, improvements, deductions from the valuation report (one line each), takeover date, monthly charge incl. VAT (recurring charges of the year / 12), approved improvements as highlights, open defects in the unit and serious ones in the building as "known issues", contact | Viewings, deadline, how to apply |
| `agenda` | `meeting_id`, or `association_id` + `meeting_type` + `meeting_date` | Meeting date, time, place, notice text; invited board members with roles; stored items, or suggested items: budget deviations, unpaid supplier invoices, arrears, agreed sales, work orders waiting for the board, serious defects; for general meetings the usual mandatory items | Place and time if not stored |
| `minutes` | `meeting_id` | Attendance (present, apologies, administrator), chair and minute-taker, quorum, notes, decisions and votes per item and sub-item, action items with owner and due date, next meeting, signature lines | Decisions not yet recorded |
| `work-order-letter` | `work_order_id`, `letter_date` | Requester's name and address, unit, case ref, board decision ref, who pays, next step; standard text per status | Conditions / reasons |
| `deficit-notice` | `deficit_id`, `letter_date` | Letter to the unit's owners (owner's or association's responsibility), or a stairwell notice for a common-area defect; severity, deadline, estimated cost | – |

Other endpoints: `GET /generate/templates`, `GET /generate/style?association_id=` (house style from
the association row and its `document_style`), `POST /generate/render` (render any edited data).
Invoices to owners: `POST /owner-invoices/issue` takes the next number in the association's series
and links the charges (409 if one is already invoiced; a failed issue uses no number),
`GET /owner-invoices/{id}/document?format=pdf` renders an issued invoice again, `PATCH` cancels it
(the charges are released) or attaches the sent PDF (`document_id`). Meetings:
`/board-memberships`, `/meetings`, `/meeting-items`, `/meeting-attendance`, `/action-items`, and
`POST /meetings/{id}/items/suggest` to store the suggested agenda (with links to the work orders,
defects and sales).

```bash
curl -X POST "localhost:8000/generate/sales-notice?format=pdf" -o salg-1B.pdf \
     -H "content-type: application/json" \
     -d '{"unit_id": 2, "overrides": {"viewings": ["Søndag 7. juni kl. 13-14"], "deadline": "2026-06-10"}}'
```

**Personal data in documents.** A rendered letter or invoice names the owner, so it is personal data.
Names and addresses come only from the identity store (`PII_DATABASE_URL`); with `?personal_data=false`,
or without that connection, they are placeholders such as `[[ejer af lejl. 3B]]`. Board members, meeting
attendees and requesters are parties too. The render endpoints keep nothing. To keep the PDF that
was sent, archive it in the encrypted document store: `POST /owner-invoices/{id}/archive`, or
`POST /documents/generated` with the data you rendered (see [6. Documents](#6-document-storage)). A PDF
sent from elsewhere can be uploaded with `POST /documents` and linked.

### Schema additions (`db/migrations/0002_documents.sql`)

Additive only: new columns with defaults, new tables, one widened CHECK. It can be applied more
than once.

| Change | Why |
|---|---|
| `association`: `email`, `phone`, `website`, `bank_reg`, `bank_account`, `vat_registered`, `payment_days`, `document_style` (jsonb) | Letterhead, payment details on invoices and reminders, payment terms, design (colours, logo, language, signature) per association |
| `number_series` + `oa.next_number(association, series, year)` | Gap-free invoice numbers (bogføringsloven): the counter row is locked until commit, and a rollback undoes the increment |
| `owner_invoice`, `charge.owner_invoice_id` | Invoices the association sends to owners. `oa.invoice` stays the incoming purchase invoices. Paid / open is still derived from `payment_allocation` |
| `board_membership` | Who is on the board when, and in which role (invitations, signatures) |
| `meeting`, `meeting_item` (with `parent_id` for 5.1, 5.2 and links to `work_order`, `deficit`, `sale`) | Agendas and, after the meeting, notes, decisions and votes per item |
| `meeting_attendance` | Present / apologies / proxy, per party or business (administrator, auditor), unit represented |
| `action_item` | Follow-ups from a meeting with owner, due date and status |
| `document.kind` widened | Generated documents can be registered like scanned ones (0004 adds the storage columns) |

Further changes worth considering:

1. **Owner invoice lines as rows.** Today an invoice to an owner can only carry charges. A key,
   a room rental or a recharged repair (an `invoice_line` with `unit_id`) needs a charge first
   (`kind = 'fee'` / `'other'`). If that becomes common, add `owner_invoice_line` for free lines.
2. **Sales listing fields.** Viewing times, deadline and allocation rules are not stored. A
   `sale_listing` table (unit, asking price, viewings, deadline, status) would let the sales
   notice be filled completely and keep a history of listings.
3. **Proposals.** A `proposal` table (meeting item, proposer party or board, exact wording,
   majority required) for general meetings.
4. **Decision log.** `meeting_item.decision` is the decision. A view `v_decision` over held
   meetings gives the association's decision log (what the workspace keeps in `decisions.md`).

## Bookkeeping

`db/migrations/0005_bookkeeping.sql` and `app/routers/bookkeeping.py` turn the ledger into a
double-entry bookkeeping system, from the bank export to the annual report. The import, rules and
reports use `pyabf.bookkeeping` (install with `pip install -e "..[excel]"`); without it these
endpoints answer 501. Writes need the `board` or `administrator` role.

| Table | What it holds |
|---|---|
| `account` (new columns) | `report_group`: where the account goes in the annual accounts (boligafgift, forsikringer, vedligehold_loebende, prioritetsgaeld, ...); `vat_code`, `tax_class` |
| `bank_account` | A bank account and the ledger (asset) account it is booked on |
| `import_batch` | One uploaded file: name, SHA-256, rows read, new, duplicates, problems |
| `bank_transaction` | One bank line; `UNIQUE (bank_account_id, fingerprint)`; status `new` → `categorized` → `posted` (or `ignored`) |
| `categorization_rule` | Regex on the text, direction, amount range, priority → account |
| `journal_entry`, `journal_line` | Vouchers `YYYY-NNNN`, debit positive. A deferred constraint trigger checks that each entry balances, has at least two lines and uses the association's own accounts. Posted entries cannot be updated or deleted, only reversed. No entries in a closed fiscal year. |
| `v_journal_posting`, `v_bank_reconciliation` | Postings for reports; bank lines vs. the ledger per bank account |

**No duplicates.** Each line's fingerprint is a hash of the bank account, date, amount, normalised
text and its place among identical lines that day, or the bank's own transaction id when the
export has one. The insert is `ON CONFLICT DO NOTHING`, so the same or an overlapping statement
can be uploaded any number of times. Two identical payments on the same day are both kept. A new
line with the same amount and a different text within 3 days is returned as a look-alike to check.

| Endpoint | What it does |
|---|---|
| `POST /accounts/default-chart` | Create the standard chart of accounts (or add the missing accounts) |
| `POST /categorization-rules/default` | Create the standard rules (mortgage lenders, utilities, insurers, ...) |
| `/bank-accounts`, `/categorization-rules` | Create, list, change, delete |
| `POST /bank-imports` | Upload `.xlsx`/`.csv` (form: `association_id`, `bank_account_id`, `file`, `sheet`, `dry_run`, `invert_sign`, `auto_categorize`). Returns new lines, duplicates, look-alikes, unreadable rows and balance breaks. |
| `GET /bank-imports`, `GET /bank-transactions` | Batches; bank lines filtered by status, account, dates |
| `PATCH /bank-transactions/{id}` | Set the account, a note, or ignore the line |
| `POST /bank-transactions/categorize` | Apply the rules to lines without an account |
| `POST /bank-transactions/post`, `POST /bank-transactions/{id}/post` | Post categorised lines; one line with a split (e.g. a mortgage payment into interest, contribution and repayment) |
| `POST /journal-entries`, `GET /journal-entries[/{id}]`, `POST /journal-entries/{id}/reverse` | Manual entries (accruals, depreciation, opening balances), reversals |
| `POST /fiscal-years/{id}/close` | Closing entry; refused while bank lines are unposted unless `force=true` |
| `GET /reports/trial-balance`, `GET /reports/bank-reconciliation` | Balances per account; bank vs. ledger |
| `GET /reports/monthly?association_id=&year=&month=&format=json\|md\|xlsx` | The month and year to date vs. budget, forecast, flagged accounts, largest expenses, cash, health signals |
| `GET /reports/annual?fiscal_year_id=&format=json\|md\|xlsx` | Income statement, balance sheet, budget and next year's budget, key figures (BEK 1333/2021), tax on lettings (SEL § 1, stk. 1, nr. 6), compliance checklist, health signals. Areas come from the units and arrears from `v_unit_balance`; override with query parameters. |

Import from the command line into the API:

```bash
pyabf-books import kontoudtog.xlsx --api http://localhost:8000 --association-id 1 --bank-account-id 1
```

## GDPR notes

See [docs/GDPR.md](docs/GDPR.md) for the full description.

- **Pseudonymised, not anonymous.** While `pii.party_identity` holds a row, the party UUID is
  personal data (GDPR art. 4(5)). Treat the whole database as personal data, with access control,
  encryption at rest and backups that respect erasure.
- **Erasure** (`DELETE /parties/{id}/identity`) deletes the identity row and sets `party.erased_at`.
  Ownership, sales and payments keep the UUID, which then points to no one. Danish bookkeeping
  rules (*bogføringsloven*) require accounting records to be kept for 5 years, so those rows stay.
- **Data minimisation.** No CPR numbers, names or e-mails outside `pii`. Free-text fields
  (`notes`, `description`) are where personal data sneaks back in: keep names out of them.
- **Separation.** Run the API as `oa_app`. Enable the identity endpoints only with
  `PII_DATABASE_URL` pointing at the `oa_pii` role, ideally in a separate service with its own audit log.
- Counterparties are businesses; a sole trader's name is still personal data.
- **Documents** are encrypted before storage, classified by what they contain, kept only as long as
  the retention policy says, and every access is logged. Erasure is two steps: first
  `POST /parties/{id}/documents/erasure`, then `DELETE /parties/{id}/identity`.

## Run it

From this folder (`database/`):

```bash
docker compose up -d                       # PostgreSQL 16 on :5432, SeaweedFS S3 on :8333
psql postgresql://postgres:postgres@localhost:5432/oa -f db/schema.sql \
     -f db/migrations/0002_documents.sql -f db/migrations/0003_vat_and_valuation.sql \
     -f db/migrations/0004_document_storage.sql -f db/migrations/0005_bookkeeping.sql -f db/roles.sql
pip install -r requirements.txt
pip install -e "..[docs,excel]"            # optional: /generate documents and bookkeeping (pyabf)
cp .env.example .env                       # then set DOCUMENT_MASTER_KEY (command inside)
set -a; . ./.env; set +a
ACTOR_HEADERS_TRUSTED=1 uvicorn app.main:app --reload   # http://localhost:8000/docs
```

Upload and download a PDF:

```bash
H='-H X-Actor-Id:u-admin-1 -H X-Actor-Role:administrator'
curl $H -F association_id=1 -F kind=invoice -F title="Insurance 2026" -F issued_date=2026-01-15 \
     -F file=@invoice.pdf http://localhost:8000/documents
curl $H -o copy.pdf http://localhost:8000/documents/1/content
```

Upgrading an existing database: apply the migrations it doesn't have yet, in order. All of them
can be run twice. `0004_document_storage.sql` stops if `oa.document` already has rows, because
those pointed at unencrypted files the API cannot check: re-upload them through the API first.

Tests (create and drop a database `oa_test`; skipped when PostgreSQL is not reachable). The
repository's default `pytest` run only collects `tests/` and `README.md`, so it does not run these:

```bash
TEST_ADMIN_URL=postgresql://postgres:postgres@localhost:5432/postgres pytest database/tests   # from the repo root
```

## Assumptions and next steps

Assumptions: one currency (DKK); actual expense is counted by invoice date. The bookkeeping tables
are a full double-entry ledger, but from fiscal years starting on or after 1 January 2026 the
bookkeeping act requires a registered digital bookkeeping system (unless turnover is under
300,000 DKK two years running). Until this database is registered, use it as the board's working
tool and reconcile it with the administrator's registered system.

Next steps worth considering:
1. **Migrations:** put `schema.sql` under Alembic as revision 0001.
2. **Authentication:** replace the `X-Actor-*` headers with real login; the role rules for
   documents are already in `app/access.py`. See the open items in `docs/GDPR.md`.
3. **Audit log:** a trigger-based `audit.change_log` for who changed what.
4. **Imports:** the administrator's account statement (see `pyabf.budget.load_balance_sheet_csv`)
   and BBR/OIS for units (`pyabf.ois`). Bank exports are imported (see [Bookkeeping](#bookkeeping));
   matching incoming payments to unit charges is still open.
   Improvements use the same fields as `pyabf.units.Improvement` (cost, year, lifespan, linear
   depreciation), so they can be loaded into a `pyabf` model if needed.
5. **Shares check:** a constraint trigger that current ownership shares per unit sum to 1.
6. **Maintenance plan** (*vedligeholdelsesplan*) and reserve fund tables, tied to deficits.
