-- 0003: VAT on charges and invoices (25 % by default), valuation reports and deductions.
--
-- Additive and idempotent: apply after schema.sql and 0002_documents.sql.
--
-- VAT
--   oa.association.default_vat_rate (default 0.25) is the rate used when a charge or an invoice
--   is created without one. oa.charge.amount stays the amount excl. VAT; vat_rate, vat_amount and
--   amount_total are new, and what an owner owes (balances, reminders, invoices) is amount_total.
--   Charges that exist when this migration runs keep vat_rate 0, so their totals do not change.
--   Purchase invoices (oa.invoice, oa.invoice_line) get vat_amount = 25 % of amount_excl_vat
--   when none is given.
--
-- Valuation reports (vurderingsrapporter)
--   A valuer's report on one unit lists improvements, chattels and deductions (fradrag). The
--   deductions registered on a unit are the 'deduction' items of its latest final report that
--   are still 'registered' (not remedied or waived). They are copied onto a sale as
--   sale_amount rows of kind 'deduction', one per item, by POST /valuation-reports/{id}/apply.

BEGIN;

-- ---------------------------------------------------------------------------
-- 1. VAT
-- ---------------------------------------------------------------------------

ALTER TABLE oa.association
    ADD COLUMN IF NOT EXISTS default_vat_rate numeric(5,4) NOT NULL DEFAULT 0.25
        CHECK (default_vat_rate >= 0 AND default_vat_rate < 1);

-- Existing charges get 0 (they were raised without VAT); new rows get the association's rate.
ALTER TABLE oa.charge
    ADD COLUMN IF NOT EXISTS vat_rate numeric(5,4) NOT NULL DEFAULT 0
        CHECK (vat_rate >= 0 AND vat_rate < 1);
ALTER TABLE oa.charge ALTER COLUMN vat_rate DROP DEFAULT;
ALTER TABLE oa.charge
    ADD COLUMN IF NOT EXISTS vat_amount numeric(14,2)
        GENERATED ALWAYS AS (round(amount * vat_rate, 2)) STORED;
ALTER TABLE oa.charge
    ADD COLUMN IF NOT EXISTS amount_total numeric(14,2)
        GENERATED ALWAYS AS (amount + round(amount * vat_rate, 2)) STORED;
COMMENT ON COLUMN oa.charge.amount IS 'Amount excl. VAT. What the owner owes is amount_total.';

CREATE OR REPLACE FUNCTION oa.charge_default_vat() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.vat_rate IS NULL THEN
        SELECT a.default_vat_rate INTO NEW.vat_rate
        FROM oa.unit u JOIN oa.association a ON a.id = u.association_id
        WHERE u.id = NEW.unit_id;
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS charge_default_vat ON oa.charge;
CREATE TRIGGER charge_default_vat BEFORE INSERT ON oa.charge
    FOR EACH ROW EXECUTE FUNCTION oa.charge_default_vat();

-- Purchase invoices: VAT defaults to the association's rate of the amount excl. VAT.
ALTER TABLE oa.invoice      ALTER COLUMN vat_amount DROP DEFAULT;
ALTER TABLE oa.invoice_line ALTER COLUMN vat_amount DROP DEFAULT;

CREATE OR REPLACE FUNCTION oa.invoice_default_vat() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.vat_amount IS NULL THEN
        NEW.vat_amount := round(NEW.amount_excl_vat * (SELECT default_vat_rate FROM oa.association
                                                       WHERE id = NEW.association_id), 2);
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS invoice_default_vat ON oa.invoice;
CREATE TRIGGER invoice_default_vat BEFORE INSERT ON oa.invoice
    FOR EACH ROW EXECUTE FUNCTION oa.invoice_default_vat();

CREATE OR REPLACE FUNCTION oa.invoice_line_default_vat() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.vat_amount IS NULL THEN
        NEW.vat_amount := round(NEW.amount_excl_vat * (
            SELECT a.default_vat_rate FROM oa.invoice i JOIN oa.association a ON a.id = i.association_id
            WHERE i.id = NEW.invoice_id), 2);
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS invoice_line_default_vat ON oa.invoice_line;
CREATE TRIGGER invoice_line_default_vat BEFORE INSERT ON oa.invoice_line
    FOR EACH ROW EXECUTE FUNCTION oa.invoice_line_default_vat();

-- Balances are on the amount incl. VAT.
CREATE OR REPLACE VIEW oa.v_unit_balance AS
WITH paid AS (
    SELECT charge_id, sum(amount) AS paid FROM oa.payment_allocation
    WHERE charge_id IS NOT NULL GROUP BY charge_id
)
SELECT u.id AS unit_id, u.unit_no,
       coalesce(sum(c.amount_total), 0)                                 AS charged,
       coalesce(sum(p.paid), 0)                                         AS paid,
       coalesce(sum(c.amount_total - coalesce(p.paid, 0)), 0)           AS outstanding,
       coalesce(sum(c.amount_total - coalesce(p.paid, 0))
                FILTER (WHERE c.due_date < current_date), 0)            AS overdue
FROM oa.unit u
LEFT JOIN oa.charge c ON c.unit_id = u.id
LEFT JOIN paid p      ON p.charge_id = c.id
GROUP BY u.id, u.unit_no;

-- ---------------------------------------------------------------------------
-- 2. Valuation reports and deductions
-- ---------------------------------------------------------------------------

ALTER TABLE oa.document DROP CONSTRAINT IF EXISTS document_kind_check;
ALTER TABLE oa.document ADD CONSTRAINT document_kind_check CHECK (kind IN (
    'invoice','receipt','credit_note','quote','statement','inspection_report','condition_report',
    'contract','photo','other',
    'owner_invoice','payment_reminder','sales_notice','agenda','minutes','letter','notice',
    'valuation_report'));

CREATE TABLE IF NOT EXISTS oa.valuation_report (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    unit_id        bigint      NOT NULL REFERENCES oa.unit ON DELETE CASCADE,
    sale_id        bigint      REFERENCES oa.sale ON DELETE SET NULL,   -- the sale it was made for
    report_date    date        NOT NULL,                                -- date of the inspection
    purpose        text        NOT NULL DEFAULT 'sale'
                   CHECK (purpose IN ('sale','periodic','reassessment','other')),
    status         text        NOT NULL DEFAULT 'final'
                   CHECK (status IN ('draft','final','disputed','superseded')),
    valuer_id      bigint      REFERENCES oa.counterparty,              -- vurderingsmand (a business)
    reference      text,                                                -- the valuer's case number
    document_id    bigint      REFERENCES oa.document,                  -- the report (PDF)
    notes          text,
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS valuation_report_unit_idx ON oa.valuation_report (unit_id, report_date);

CREATE TABLE IF NOT EXISTS oa.valuation_item (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    report_id      bigint        NOT NULL REFERENCES oa.valuation_report ON DELETE CASCADE,
    kind           text          NOT NULL CHECK (kind IN ('deduction','improvement','chattels')),
    item_ref       text,                                               -- "3.1" in the report
    title          text          NOT NULL,
    description    text,
    amount         numeric(14,2) NOT NULL CHECK (amount >= 0),         -- positive; deductions are subtracted
    deficit_id     bigint        REFERENCES oa.deficit ON DELETE SET NULL,
    improvement_id bigint        REFERENCES oa.unit_improvement ON DELETE SET NULL,
    status         text          NOT NULL DEFAULT 'registered'
                   CHECK (status IN ('registered','remedied','waived')),
    status_date    date,                                               -- when remedied / waived
    CHECK (status = 'registered' OR status_date IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS valuation_item_report_idx ON oa.valuation_item (report_id);

-- A sale amount can come from a valuation item. New kind 'deduction' (fradrag), positive.
ALTER TABLE oa.sale_amount
    ADD COLUMN IF NOT EXISTS valuation_item_id bigint REFERENCES oa.valuation_item ON DELETE SET NULL;
ALTER TABLE oa.sale_amount DROP CONSTRAINT IF EXISTS sale_amount_kind_check;
ALTER TABLE oa.sale_amount ADD CONSTRAINT sale_amount_kind_check CHECK (kind IN (
    'purchase_price','chattels','improvements','deduction','arrears_settled','owner_change_fee',
    'reserve_fund_share','other'));
CREATE UNIQUE INDEX IF NOT EXISTS sale_amount_item_uq
    ON oa.sale_amount (sale_id, valuation_item_id) WHERE valuation_item_id IS NOT NULL;

-- The deductions registered on each unit: the open deduction items of its latest final report.
CREATE OR REPLACE VIEW oa.v_unit_deduction AS
WITH latest AS (
    SELECT DISTINCT ON (unit_id) id, unit_id, report_date
    FROM oa.valuation_report
    WHERE status = 'final'
    ORDER BY unit_id, report_date DESC, id DESC
)
SELECT l.unit_id, l.id AS report_id, l.report_date, i.id AS valuation_item_id, i.item_ref,
       i.title, i.description, i.amount, i.deficit_id
FROM latest l
JOIN oa.valuation_item i ON i.report_id = l.id
WHERE i.kind = 'deduction' AND i.status = 'registered';

-- Sale summary with deductions and the resulting price.
CREATE OR REPLACE VIEW oa.v_sale_summary AS
SELECT s.id AS sale_id, s.unit_id, u.unit_no, t.code AS unit_type, s.status, s.sale_type,
       s.agreement_date, s.takeover_date,
       coalesce(s.area_m2_at_sale, u.area_m2)                                         AS area_m2,
       coalesce(sum(a.amount) FILTER (WHERE a.kind = 'purchase_price'), 0)            AS purchase_price,
       coalesce(sum(a.amount) FILTER (WHERE a.kind = 'chattels'), 0)                  AS chattels,
       coalesce(sum(a.amount) FILTER (WHERE a.kind = 'arrears_settled'), 0)           AS arrears_settled,
       round(coalesce(sum(a.amount) FILTER (WHERE a.kind = 'purchase_price'), 0)
             / coalesce(s.area_m2_at_sale, u.area_m2), 2)                             AS price_per_m2,
       coalesce(sum(a.amount) FILTER (WHERE a.kind = 'improvements'), 0)              AS improvements,
       coalesce(sum(a.amount) FILTER (WHERE a.kind = 'deduction'), 0)                 AS deductions,
       coalesce(sum(a.amount) FILTER (WHERE a.kind IN ('purchase_price','chattels','improvements')), 0)
         - coalesce(sum(a.amount) FILTER (WHERE a.kind = 'deduction'), 0)             AS total_price
FROM oa.sale s
JOIN oa.unit u      ON u.id = s.unit_id
JOIN oa.unit_type t ON t.id = u.unit_type_id
LEFT JOIN oa.sale_amount a ON a.sale_id = s.id
GROUP BY s.id, u.id, t.code;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'oa_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA oa TO oa_app;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA oa TO oa_app;
    END IF;
END $$;

COMMIT;
