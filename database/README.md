# Owners' association database (starting point)

This folder sits beside the `pyabf` package and does not depend on it. It is a separate
starting point, not part of the installed library.

A PostgreSQL schema and a FastAPI REST API for an owners' association (*ejerforening*):
units and unit types, pseudonymous ownership, sales with their amounts, expenditure with
receipts and payments, registered improvements and deficits per unit, and encrypted storage
of documents (invoices, sales statements, valuations, reports) with Danish full-text search.

- `db/schema.sql` — the database (source of truth). 28 tables (27 in `oa`, 1 in `pii`), 5 reporting views.
- `db/migrations/` — upgrade scripts for databases created from an earlier `schema.sql`.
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
starts the buyers' on the takeover date. `GET /sales/summary?unit_type=3V` gives price statistics per type.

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

### 6. Documents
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
| `POST /documents/{id}/links` | Attach to an invoice, payment receipt, sale, improvement, deficit or work order |
| `GET /documents/{id}/access-log` | Who did what with it (administrator, auditor) |
| `GET /documents/retention-policy` · `POST /documents/retention/run` | Retention rules · run the deletion job |
| `GET /parties/{id}/documents` · `POST /parties/{id}/documents/erasure` | GDPR access and erasure requests |

Storage is any S3-compatible server. `docker-compose.yml` starts SeaweedFS (Apache-2.0); Garage
or Ceph work the same way. `STORAGE_BACKEND=local` keeps files in a folder for development.

**Who can read what.** Until real authentication is added, the caller is taken from the headers
`X-Actor-Id` (a pseudonymous id), `X-Actor-Role` (`administrator`, `board`, `auditor`, `owner`)
and, for owners, `X-Actor-Party`, and only when `ACTOR_HEADERS_TRUSTED=1`. The rules are in
`app/access.py`: the board doesn't see `sensitive` documents, and owners see public documents and
their own.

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
psql postgresql://postgres:postgres@localhost:5432/oa -f db/schema.sql -f db/roles.sql
pip install -r requirements.txt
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

Upgrading a database created from the first version of `schema.sql`:
`psql ... -f db/migrations/0002_documents.sql`. It stops if `oa.document` already has rows,
because those pointed at unencrypted files: re-upload them through the API first.

Tests (create and drop a database `oa_test`; skipped when PostgreSQL is not reachable). The
repository's default `pytest` run only collects `tests/` and `README.md`, so it does not run these:

```bash
TEST_ADMIN_URL=postgresql://postgres:postgres@localhost:5432/postgres pytest database/tests   # from the repo root
```

## Assumptions and next steps

Assumptions: one currency (DKK); the association's administrator keeps the official books, so this is
a sub-ledger for tracking, not a full double-entry system; actual expense is counted by invoice date.

Next steps worth considering:
1. **Migrations:** put `schema.sql` under Alembic as revision 0001.
2. **Authentication:** replace the `X-Actor-*` headers with real login; the role rules for
   documents are already in `app/access.py`. See the open items in `docs/GDPR.md`.
3. **Audit log:** a trigger-based `audit.change_log` for who changed what.
4. **Imports:** the administrator's account statement (see `pyabf.budget.load_balance_sheet_csv`),
   bank CSV for payments, BBR/OIS for units (`pyabf.ois`).
   Improvements use the same fields as `pyabf.units.Improvement` (cost, year, lifespan, linear
   depreciation), so they can be loaded into a `pyabf` model if needed.
5. **Shares check:** a constraint trigger that current ownership shares per unit sum to 1.
6. **Maintenance plan** (*vedligeholdelsesplan*) and reserve fund tables, tied to deficits.
