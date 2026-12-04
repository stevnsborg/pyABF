-- Owners' association (ejerforening) database - PostgreSQL 16+
--
-- Two schemas:
--   oa   all business data. People appear only as pseudonymous party UUIDs.
--   pii  the only place a party UUID can be linked to a real person.
--        The application role gets no access to it (see db/roles.sql).
--
-- Conventions
--   * Money is numeric(14,2) in DKK. Amounts are positive; direction is explicit.
--   * Enumerations are text + CHECK (easier to extend than PostgreSQL enums).
--   * Child tables carry association_id where it protects against cross-association links.

CREATE EXTENSION IF NOT EXISTS btree_gist;   -- exclusion constraints on (id, daterange)

CREATE SCHEMA IF NOT EXISTS oa;
CREATE SCHEMA IF NOT EXISTS pii;

-- ---------------------------------------------------------------------------
-- 1. Association, buildings, unit types and units
-- ---------------------------------------------------------------------------

CREATE TABLE oa.association (
    id                      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name                    text        NOT NULL,
    cvr                     text        UNIQUE,                      -- Danish company reg. no.
    address                 text,
    fiscal_year_start_month smallint    NOT NULL DEFAULT 1 CHECK (fiscal_year_start_month BETWEEN 1 AND 12),
    created_at              timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE oa.building (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id bigint   NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    name           text     NOT NULL,
    address        text,
    bfe_number     bigint,                                           -- property no. in BBR / land registry
    built_year     smallint,
    UNIQUE (association_id, name),
    UNIQUE (id, association_id)
);

-- "Apartment types": a template the individual units are instances of.
CREATE TABLE oa.unit_type (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id  bigint       NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    code            text         NOT NULL,                           -- e.g. "2V-A"
    name            text         NOT NULL,                           -- e.g. "2-room, corner"
    category        text         NOT NULL DEFAULT 'residential'
                    CHECK (category IN ('residential','commercial','storage','parking','other')),
    rooms           smallint     CHECK (rooms >= 0),
    typical_area_m2 numeric(7,2) CHECK (typical_area_m2 > 0),
    description     text,
    UNIQUE (association_id, code),
    UNIQUE (id, association_id)
);

CREATE TABLE oa.unit (
    id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id       bigint        NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    building_id          bigint,
    unit_type_id         bigint        NOT NULL,
    unit_no              text          NOT NULL,                     -- e.g. "3B", "st. tv."
    address              text,
    floor                text,
    door                 text,
    area_m2              numeric(7,2)  NOT NULL CHECK (area_m2 > 0),
    rooms                smallint      CHECK (rooms >= 0),
    allocation_numerator numeric(12,4) NOT NULL CHECK (allocation_numerator >= 0),  -- fordelingstal
    bbr_unit_id          uuid,
    active               boolean       NOT NULL DEFAULT true,
    created_at           timestamptz   NOT NULL DEFAULT now(),
    UNIQUE (association_id, unit_no),
    -- type and building must belong to the same association as the unit
    FOREIGN KEY (unit_type_id, association_id) REFERENCES oa.unit_type (id, association_id),
    FOREIGN KEY (building_id,  association_id) REFERENCES oa.building  (id, association_id)
);
CREATE INDEX ON oa.unit (unit_type_id);

-- ---------------------------------------------------------------------------
-- 2. Parties (pseudonymous) and ownership
-- ---------------------------------------------------------------------------

-- A party is an owner, buyer or seller. No name, e-mail, CPR or address here.
CREATE TABLE oa.party (
    id         uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    kind       text        NOT NULL DEFAULT 'person'
               CHECK (kind IN ('person','company','estate','association','unknown')),
    created_at timestamptz NOT NULL DEFAULT now(),
    erased_at  timestamptz                                          -- set when the pii row is deleted
);

-- The re-identification key. Deleting a row here makes the party anonymous
-- everywhere else (GDPR art. 17) while the accounting records stay intact.
CREATE TABLE pii.party_identity (
    party_id       uuid        PRIMARY KEY REFERENCES oa.party ON DELETE CASCADE,
    full_name      text        NOT NULL,
    email          text,
    phone          text,
    postal_address text,
    updated_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE oa.ownership (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    unit_id    bigint       NOT NULL REFERENCES oa.unit ON DELETE CASCADE,
    party_id   uuid         NOT NULL REFERENCES oa.party,
    share      numeric(5,4) NOT NULL DEFAULT 1 CHECK (share > 0 AND share <= 1),  -- co-ownership
    valid_from date         NOT NULL,
    valid_to   date         CHECK (valid_to IS NULL OR valid_to > valid_from),    -- exclusive
    sale_id    bigint,                                               -- sale that started it, FK below
    -- the same party cannot own the same unit twice in overlapping periods
    EXCLUDE USING gist (unit_id WITH =, party_id WITH =, daterange(valid_from, valid_to, '[)') WITH &&)
);
CREATE INDEX ON oa.ownership (party_id);

-- ---------------------------------------------------------------------------
-- 3. Sales of units (any unit, not only the user's)
-- ---------------------------------------------------------------------------

CREATE TABLE oa.sale (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    unit_id         bigint       NOT NULL REFERENCES oa.unit,
    status          text         NOT NULL DEFAULT 'agreed'
                    CHECK (status IN ('agreed','completed','cancelled')),
    sale_type       text         NOT NULL DEFAULT 'free_market'
                    CHECK (sale_type IN ('free_market','family','forced','other')),
    source          text         NOT NULL DEFAULT 'administrator'
                    CHECK (source IN ('land_registry','administrator','owner_notice','estate_agent','other')),
    agreement_date  date,                                            -- købsaftale
    takeover_date   date         NOT NULL,                           -- overtagelsesdag
    area_m2_at_sale numeric(7,2) CHECK (area_m2_at_sale > 0),        -- snapshot; unit area can change later
    notes           text,
    created_at      timestamptz  NOT NULL DEFAULT now(),
    CHECK (agreement_date IS NULL OR takeover_date >= agreement_date)
);
CREATE INDEX ON oa.sale (unit_id, takeover_date);

ALTER TABLE oa.ownership
    ADD FOREIGN KEY (sale_id) REFERENCES oa.sale ON DELETE SET NULL;

-- Buyers and sellers, by pseudonym only. Optional: a sale can be recorded with no parties.
CREATE TABLE oa.sale_party (
    sale_id  bigint       NOT NULL REFERENCES oa.sale ON DELETE CASCADE,
    party_id uuid         NOT NULL REFERENCES oa.party,
    role     text         NOT NULL CHECK (role IN ('seller','buyer')),
    share    numeric(5,4) NOT NULL DEFAULT 1 CHECK (share > 0 AND share <= 1),
    PRIMARY KEY (sale_id, party_id, role)
);

-- The amounts of a sale, one row per component.
CREATE TABLE oa.sale_amount (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sale_id     bigint        NOT NULL REFERENCES oa.sale ON DELETE CASCADE,
    kind        text          NOT NULL CHECK (kind IN (
                    'purchase_price',         -- købesum for the unit
                    'chattels',               -- løsøre
                    'improvements',           -- part of price attributed to improvements
                    'arrears_settled',        -- owner's arrears to the association, paid on sale
                    'owner_change_fee',       -- administrator's ejerskiftehonorar
                    'reserve_fund_share',     -- unit's share of reserve fund (informational)
                    'other')),
    amount      numeric(14,2) NOT NULL CHECK (amount >= 0),
    description text
);
CREATE INDEX ON oa.sale_amount (sale_id);

-- ---------------------------------------------------------------------------
-- 4. Finance: chart of accounts, budget, counterparties, documents,
--    invoices (expenditure), owner charges (income) and payments
-- ---------------------------------------------------------------------------

CREATE TABLE oa.fiscal_year (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id bigint  NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    label          text    NOT NULL,                                 -- "2026" or "2025/26"
    start_date     date    NOT NULL,
    end_date       date    NOT NULL CHECK (end_date > start_date),   -- inclusive
    closed         boolean NOT NULL DEFAULT false,
    UNIQUE (association_id, label),
    EXCLUDE USING gist (association_id WITH =, daterange(start_date, end_date, '[]') WITH &&)
);

CREATE TABLE oa.account (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id bigint NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    number         text   NOT NULL,                                  -- administrator's account no.
    name           text   NOT NULL,
    kind           text   NOT NULL CHECK (kind IN ('income','expense','asset','liability','equity')),
    parent_id      bigint REFERENCES oa.account,
    UNIQUE (association_id, number)
);

CREATE TABLE oa.budget_line (
    fiscal_year_id bigint        NOT NULL REFERENCES oa.fiscal_year ON DELETE CASCADE,
    account_id     bigint        NOT NULL REFERENCES oa.account,
    amount         numeric(14,2) NOT NULL,
    PRIMARY KEY (fiscal_year_id, account_id)
);

-- Contractors, suppliers, utilities, administrator ... (businesses, not owners).
CREATE TABLE oa.counterparty (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id bigint NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    name           text   NOT NULL,
    cvr            text,
    kind           text   NOT NULL DEFAULT 'supplier' CHECK (kind IN
                   ('contractor','supplier','utility','administrator','authority','insurer','bank','other')),
    UNIQUE (association_id, cvr)
);

-- Documents: invoices, receipts, sales statements, valuations, reports, photos.
-- The API encrypts each file with its own key (AES-256-GCM) before it reaches the
-- S3-compatible object store, under a key that carries no names: assoc/<id>/<sha256>.
-- This row holds the metadata, the encrypted data key, and the text used for search.
CREATE TABLE oa.document (
    id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id       bigint      NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    kind                 text        NOT NULL CHECK (kind IN ('invoice','receipt','credit_note','quote',
                         'statement','sales_statement','valuation','inspection_report','condition_report',
                         'energy_label','contract','insurance_policy','minutes','bylaws','photo','other')),
    title                text        NOT NULL,                     -- shown in lists: no names of people
    status               text        NOT NULL DEFAULT 'available'
                         CHECK (status IN ('available','quarantined','deleted')),
    classification       text        NOT NULL DEFAULT 'internal'
                         CHECK (classification IN ('public','internal','personal','sensitive')),
    party_id             uuid        REFERENCES oa.party,          -- the person the document concerns
    unit_id              bigint      REFERENCES oa.unit,
    fiscal_year_id       bigint      REFERENCES oa.fiscal_year,
    issued_date          date,
    mime_type            text        NOT NULL DEFAULT 'application/pdf',
    size_bytes           bigint      CHECK (size_bytes >= 0),
    page_count           integer     CHECK (page_count >= 0),
    sha256               char(64)    NOT NULL,                     -- of the original file: proves it is unchanged
    storage_key          text,                                     -- NULL once the file is deleted
    key_id               text,                                     -- which master key wraps the data key
    wrapped_key          bytea,                                    -- the document's data key, encrypted
    extracted            jsonb       NOT NULL DEFAULT '{}',        -- PDF facts and suggested fields
    content_text         text,                                     -- extracted text, CPR numbers masked
    search               tsvector    GENERATED ALWAYS AS (
                         to_tsvector('danish', coalesce(title, '') || ' ' || coalesce(content_text, ''))) STORED,
    retention_until      date,                                     -- NULL = no deletion date decided yet
    legal_hold           boolean     NOT NULL DEFAULT false,       -- dispute or claim: never delete
    supersedes_id        bigint      REFERENCES oa.document,
    uploaded_by          text,                                     -- pseudonymous user id
    uploaded_at          timestamptz NOT NULL DEFAULT now(),
    erasure_requested_at timestamptz,                              -- GDPR art. 17 request received
    deleted_at           timestamptz,
    CHECK ((status = 'deleted') = (deleted_at IS NOT NULL)),
    CHECK (status = 'deleted' OR (storage_key IS NOT NULL AND key_id IS NOT NULL AND wrapped_key IS NOT NULL)),
    CHECK (status <> 'deleted' OR (storage_key IS NULL AND wrapped_key IS NULL AND content_text IS NULL
                                   AND extracted = '{}')),
    CHECK (classification <> 'sensitive' OR content_text IS NULL)  -- sensitive documents are not indexed
);
CREATE UNIQUE INDEX document_live_sha256 ON oa.document (association_id, sha256) WHERE status <> 'deleted';
CREATE INDEX document_search_idx    ON oa.document USING gin (search);
CREATE INDEX document_extracted_idx ON oa.document USING gin (extracted jsonb_path_ops);
CREATE INDEX document_party_idx     ON oa.document (party_id) WHERE party_id IS NOT NULL;
CREATE INDEX document_retention_idx ON oa.document (retention_until) WHERE status <> 'deleted';

-- Who did what with which document (GDPR art. 5(2) accountability, art. 32 security).
-- Holds pseudonymous user ids only. Pruned after ACCESS_LOG_RETENTION_DAYS.
CREATE TABLE oa.document_access_log (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id bigint      REFERENCES oa.document ON DELETE CASCADE,  -- NULL for actions on a party
    party_id    uuid        REFERENCES oa.party,
    at          timestamptz NOT NULL DEFAULT now(),
    actor       text        NOT NULL,
    role        text        NOT NULL,
    action      text        NOT NULL CHECK (action IN ('upload','download','read_text','search','update','link',
                'denied','erasure','retention_delete','access_request')),
    detail      jsonb       NOT NULL DEFAULT '{}'
);
CREATE INDEX document_access_log_doc_idx ON oa.document_access_log (document_id, at);
CREATE INDEX document_access_log_at_idx  ON oa.document_access_log (at);

-- Work orders: same columns and lifecycle as the oa-work-orders CSV register.
CREATE TABLE oa.work_order (
    id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id     bigint      NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    ref                text        NOT NULL,                         -- WO-2026-001
    type               text        NOT NULL CHECK (type IN ('alteration','repair','maintenance','common_area','other')),
    unit_id            bigint      REFERENCES oa.unit,               -- NULL = common area
    title              text        NOT NULL,
    requested_by_role  text        CHECK (requested_by_role IN ('owner','board','administrator','other')),
    requested_by_party uuid        REFERENCES oa.party,
    status             text        NOT NULL DEFAULT 'received' CHECK (status IN (
                       'received','info_requested','under_review','quote_requested','approved',
                       'approved_with_conditions','rejected','ordered','in_progress','completed',
                       'inspected','closed','cancelled')),
    priority           text        NOT NULL DEFAULT 'normal' CHECK (priority IN ('low','normal','high','urgent')),
    contractor_id      bigint      REFERENCES oa.counterparty,
    received_date      date        NOT NULL DEFAULT current_date,
    due_date           date,
    est_cost           numeric(14,2) CHECK (est_cost >= 0),
    actual_cost        numeric(14,2) CHECK (actual_cost >= 0),
    payer              text        CHECK (payer IN ('owner','association','insurance','shared')),
    approval_ref       text,
    next_action        text,
    notes              text,
    updated_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (association_id, ref)
);
CREATE INDEX ON oa.work_order (unit_id);

-- Purchase invoices = the association's expenditure.
CREATE TABLE oa.invoice (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id  bigint        NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    counterparty_id bigint        NOT NULL REFERENCES oa.counterparty,
    invoice_no      text          NOT NULL,
    issue_date      date          NOT NULL,
    due_date        date,
    amount_excl_vat numeric(14,2) NOT NULL,                          -- negative for credit notes
    vat_amount      numeric(14,2) NOT NULL DEFAULT 0,
    amount_total    numeric(14,2) GENERATED ALWAYS AS (amount_excl_vat + vat_amount) STORED,
    status          text          NOT NULL DEFAULT 'received'
                    CHECK (status IN ('received','approved','paid','disputed','cancelled')),
    document_id     bigint        REFERENCES oa.document,            -- the scanned invoice / receipt
    work_order_id   bigint        REFERENCES oa.work_order,
    notes           text,
    UNIQUE (counterparty_id, invoice_no)
);
CREATE INDEX ON oa.invoice (association_id, issue_date);

-- How an invoice is posted: which account, optionally re-charged to one unit.
CREATE TABLE oa.invoice_line (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    invoice_id      bigint        NOT NULL REFERENCES oa.invoice ON DELETE CASCADE,
    account_id      bigint        NOT NULL REFERENCES oa.account,
    unit_id         bigint        REFERENCES oa.unit,
    description     text,
    amount_excl_vat numeric(14,2) NOT NULL,
    vat_amount      numeric(14,2) NOT NULL DEFAULT 0
);
CREATE INDEX ON oa.invoice_line (invoice_id);

-- What each unit owes the association (fællesudgifter, reserve fund, a-conto, extra charges).
CREATE TABLE oa.charge (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    unit_id        bigint        NOT NULL REFERENCES oa.unit,
    fiscal_year_id bigint        NOT NULL REFERENCES oa.fiscal_year,
    account_id     bigint        NOT NULL REFERENCES oa.account,
    kind           text          NOT NULL CHECK (kind IN ('common_charge','reserve_fund','extra_charge',
                                 'heating_aconto','water_aconto','fee','other')),
    period_start   date          NOT NULL,
    period_end     date          NOT NULL CHECK (period_end >= period_start),
    due_date       date          NOT NULL,
    amount         numeric(14,2) NOT NULL CHECK (amount > 0),
    description    text
);
CREATE INDEX ON oa.charge (unit_id, due_date);

-- Money in (owner payments) and out (paying invoices). A bank-statement line.
CREATE TABLE oa.payment (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id      bigint        NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    direction           text          NOT NULL CHECK (direction IN ('in','out')),
    amount              numeric(14,2) NOT NULL CHECK (amount > 0),
    paid_date           date          NOT NULL,
    method              text          NOT NULL DEFAULT 'bank_transfer' CHECK (method IN
                        ('bank_transfer','betalingsservice','card','mobilepay','cash','offset','other')),
    bank_reference      text,
    counterparty_id     bigint        REFERENCES oa.counterparty,    -- who we paid (out)
    unit_id             bigint        REFERENCES oa.unit,            -- which unit paid (in)
    receipt_document_id bigint        REFERENCES oa.document,
    notes               text,
    CHECK (direction = 'in' OR counterparty_id IS NOT NULL)
);
CREATE INDEX ON oa.payment (association_id, paid_date);

-- Matches a payment to the invoice(s) or charge(s) it settles; allows part-payments.
CREATE TABLE oa.payment_allocation (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    payment_id bigint        NOT NULL REFERENCES oa.payment ON DELETE CASCADE,
    invoice_id bigint        REFERENCES oa.invoice,
    charge_id  bigint        REFERENCES oa.charge,
    amount     numeric(14,2) NOT NULL CHECK (amount > 0),
    CHECK (num_nonnulls(invoice_id, charge_id) = 1)
);
CREATE INDEX ON oa.payment_allocation (invoice_id);
CREATE INDEX ON oa.payment_allocation (charge_id);

-- ---------------------------------------------------------------------------
-- 5. Condition: registered improvements and deficits per unit
-- ---------------------------------------------------------------------------

CREATE TABLE oa.unit_improvement (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    unit_id        bigint        NOT NULL REFERENCES oa.unit ON DELETE CASCADE,
    work_order_id  bigint        REFERENCES oa.work_order,
    category       text          NOT NULL CHECK (category IN ('kitchen','bathroom','floor','windows','doors',
                                 'electrical','plumbing','heating','walls','balcony','other')),
    title          text          NOT NULL,
    description    text,
    completed_date date          NOT NULL,
    cost           numeric(14,2) NOT NULL CHECK (cost >= 0),
    paid_by        text          NOT NULL DEFAULT 'owner' CHECK (paid_by IN ('owner','association','insurance','shared')),
    approved       boolean       NOT NULL DEFAULT false,
    approval_ref   text,                                             -- board decision / minutes
    lifespan_years smallint      CHECK (lifespan_years > 0),
    depreciation   text          NOT NULL DEFAULT 'linear' CHECK (depreciation IN ('linear','none')),
    registered_at  timestamptz   NOT NULL DEFAULT now(),
    CHECK (depreciation = 'none' OR lifespan_years IS NOT NULL)
);
CREATE INDEX ON oa.unit_improvement (unit_id);

-- Deficits (mangler) that need fixing. unit_id NULL + building_id = common-area deficit.
CREATE TABLE oa.deficit (
    id                         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    unit_id                    bigint        REFERENCES oa.unit ON DELETE CASCADE,
    building_id                bigint        REFERENCES oa.building ON DELETE CASCADE,
    component                  text          NOT NULL,               -- "bathroom floor", "roof", "riser pipe"
    title                      text          NOT NULL,
    description                text,
    severity                   text          NOT NULL DEFAULT 'medium' CHECK (severity IN ('low','medium','high','critical')),
    status                     text          NOT NULL DEFAULT 'open'
                               CHECK (status IN ('open','planned','in_progress','resolved','wont_fix')),
    source                     text          NOT NULL DEFAULT 'inspection' CHECK (source IN ('inspection','owner_report',
                               'board','condition_report','energy_label','authority','other')),
    responsibility             text          NOT NULL DEFAULT 'unknown'
                               CHECK (responsibility IN ('owner','association','shared','unknown')),
    identified_date            date          NOT NULL DEFAULT current_date,
    due_date                   date,
    estimated_cost             numeric(14,2) CHECK (estimated_cost >= 0),
    resolved_date              date,
    resolved_by_improvement_id bigint        REFERENCES oa.unit_improvement ON DELETE SET NULL,
    work_order_id              bigint        REFERENCES oa.work_order,
    CHECK (num_nonnulls(unit_id, building_id) >= 1),
    CHECK ((status = 'resolved') = (resolved_date IS NOT NULL))
);
CREATE INDEX ON oa.deficit (unit_id) WHERE status NOT IN ('resolved','wont_fix');

-- Document links (many-to-many) for the entities that need evidence.
CREATE TABLE oa.improvement_document (
    improvement_id bigint NOT NULL REFERENCES oa.unit_improvement ON DELETE CASCADE,
    document_id    bigint NOT NULL REFERENCES oa.document ON DELETE CASCADE,
    PRIMARY KEY (improvement_id, document_id)
);
CREATE TABLE oa.deficit_document (
    deficit_id  bigint NOT NULL REFERENCES oa.deficit ON DELETE CASCADE,
    document_id bigint NOT NULL REFERENCES oa.document ON DELETE CASCADE,
    PRIMARY KEY (deficit_id, document_id)
);
CREATE TABLE oa.sale_document (
    sale_id     bigint NOT NULL REFERENCES oa.sale ON DELETE CASCADE,
    document_id bigint NOT NULL REFERENCES oa.document ON DELETE CASCADE,
    PRIMARY KEY (sale_id, document_id)
);
CREATE TABLE oa.work_order_document (
    work_order_id bigint NOT NULL REFERENCES oa.work_order ON DELETE CASCADE,
    document_id   bigint NOT NULL REFERENCES oa.document ON DELETE CASCADE,
    PRIMARY KEY (work_order_id, document_id)
);

-- ---------------------------------------------------------------------------
-- 6. Reporting views
-- ---------------------------------------------------------------------------

-- Current owner(s) of each unit, as pseudonyms.
CREATE VIEW oa.v_unit_current_owner AS
SELECT o.unit_id, o.party_id, o.share, o.valid_from
FROM oa.ownership o
WHERE o.valid_from <= current_date AND (o.valid_to IS NULL OR o.valid_to > current_date);

-- Charged vs paid per unit, and what is overdue (restance).
CREATE VIEW oa.v_unit_balance AS
WITH paid AS (
    SELECT charge_id, sum(amount) AS paid FROM oa.payment_allocation
    WHERE charge_id IS NOT NULL GROUP BY charge_id
)
SELECT u.id AS unit_id, u.unit_no,
       coalesce(sum(c.amount), 0)                                       AS charged,
       coalesce(sum(p.paid), 0)                                         AS paid,
       coalesce(sum(c.amount - coalesce(p.paid, 0)), 0)                 AS outstanding,
       coalesce(sum(c.amount - coalesce(p.paid, 0))
                FILTER (WHERE c.due_date < current_date), 0)            AS overdue
FROM oa.unit u
LEFT JOIN oa.charge c ON c.unit_id = u.id
LEFT JOIN paid p      ON p.charge_id = c.id
GROUP BY u.id, u.unit_no;

-- Invoices with how much is paid and still open.
CREATE VIEW oa.v_invoice_status AS
SELECT i.id AS invoice_id, i.association_id, i.counterparty_id, i.invoice_no, i.issue_date, i.due_date,
       i.amount_total,
       coalesce(sum(pa.amount), 0)                  AS paid,
       i.amount_total - coalesce(sum(pa.amount), 0) AS open_amount,
       (SELECT coalesce(sum(l.amount_excl_vat + l.vat_amount), 0)
          FROM oa.invoice_line l WHERE l.invoice_id = i.id) = i.amount_total AS lines_balance
FROM oa.invoice i
LEFT JOIN oa.payment_allocation pa ON pa.invoice_id = i.id
GROUP BY i.id;

-- One row per sale with the amounts pivoted and price per m2.
CREATE VIEW oa.v_sale_summary AS
SELECT s.id AS sale_id, s.unit_id, u.unit_no, t.code AS unit_type, s.status, s.sale_type,
       s.agreement_date, s.takeover_date,
       coalesce(s.area_m2_at_sale, u.area_m2)                                         AS area_m2,
       coalesce(sum(a.amount) FILTER (WHERE a.kind = 'purchase_price'), 0)            AS purchase_price,
       coalesce(sum(a.amount) FILTER (WHERE a.kind = 'chattels'), 0)                  AS chattels,
       coalesce(sum(a.amount) FILTER (WHERE a.kind = 'arrears_settled'), 0)           AS arrears_settled,
       round(coalesce(sum(a.amount) FILTER (WHERE a.kind = 'purchase_price'), 0)
             / coalesce(s.area_m2_at_sale, u.area_m2), 2)                             AS price_per_m2
FROM oa.sale s
JOIN oa.unit u      ON u.id = s.unit_id
JOIN oa.unit_type t ON t.id = u.unit_type_id
LEFT JOIN oa.sale_amount a ON a.sale_id = s.id
GROUP BY s.id, u.id, t.code;

-- Condition per unit: open deficits and the remaining value of improvements.
CREATE VIEW oa.v_unit_condition AS
SELECT u.id AS unit_id, u.unit_no,
       (SELECT count(*) FROM oa.deficit d
         WHERE d.unit_id = u.id AND d.status NOT IN ('resolved','wont_fix'))               AS open_deficits,
       (SELECT count(*) FROM oa.deficit d
         WHERE d.unit_id = u.id AND d.status NOT IN ('resolved','wont_fix')
           AND d.severity IN ('high','critical'))                                           AS open_high_or_critical,
       (SELECT coalesce(sum(d.estimated_cost), 0) FROM oa.deficit d
         WHERE d.unit_id = u.id AND d.status NOT IN ('resolved','wont_fix'))               AS open_deficit_est_cost,
       (SELECT count(*) FROM oa.unit_improvement i WHERE i.unit_id = u.id)                  AS improvements,
       (SELECT coalesce(sum(i.cost), 0) FROM oa.unit_improvement i WHERE i.unit_id = u.id)  AS improvement_cost,
       (SELECT coalesce(round(sum(CASE WHEN i.depreciation = 'none' THEN i.cost
                     ELSE i.cost * greatest(0, 1 - ((current_date - i.completed_date) / 365.25)
                                                    / i.lifespan_years) END), 2), 0)
          FROM oa.unit_improvement i WHERE i.unit_id = u.id)                                AS improvement_remaining_value
FROM oa.unit u;
