-- 0005: organising expenses against the budget, and a double-entry general ledger.
--
-- Additive and idempotent: apply after 0004_document_storage.sql.
--
-- Expenses and budget
--   cost_center            an optional second dimension on expenses (a building, a project, the garden)
--   invoice_line.cost_center_id
--   work_order.account_id  the budget account an approved work order will be paid from; its estimate
--                          counts as committed spend until it is invoiced
--   budget_line.notes
--   budget_line_period     phasing of a budget line over the months of the fiscal year (period 1 =
--                          the fiscal year's first month). Without rows, a line is spread evenly by day.
--
-- General ledger (bogføring)
--   ledger_setting         the accounts automatic postings use: bank, receivables from owners,
--                          supplier payables, input and output VAT, retained earnings; and a lock date
--   journal_entry          a voucher (bilag): date, text, source document, draft or posted
--   journal_line           debit or credit on one account, optionally tagged with unit, counterparty
--                          and cost centre
--
--   Rules enforced in the database (bogføringsloven: complete, ordered, traceable, unalterable):
--   * a posted entry balances (debit = credit) and has at least two lines;
--   * posted entries and their lines can't be changed or deleted; a correction is a reversal entry;
--   * posted entries get a gap-free number per fiscal year from oa.next_number;
--   * no posting into a closed fiscal year, on or before the lock date, or outside the fiscal year;
--   * every line's account belongs to the entry's association.

BEGIN;

-- ---------------------------------------------------------------------------
-- 1. Organising expenses
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS oa.cost_center (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id bigint  NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    code           text    NOT NULL,                                 -- "BYG-A", "TAG-2026"
    name           text    NOT NULL,
    active         boolean NOT NULL DEFAULT true,
    UNIQUE (association_id, code)
);

ALTER TABLE oa.invoice_line ADD COLUMN IF NOT EXISTS cost_center_id bigint REFERENCES oa.cost_center;
ALTER TABLE oa.work_order   ADD COLUMN IF NOT EXISTS account_id     bigint REFERENCES oa.account;
ALTER TABLE oa.budget_line  ADD COLUMN IF NOT EXISTS notes          text;

CREATE TABLE IF NOT EXISTS oa.budget_line_period (
    fiscal_year_id bigint        NOT NULL,
    account_id     bigint        NOT NULL,
    period         smallint      NOT NULL CHECK (period BETWEEN 1 AND 36),  -- month of the fiscal year
    amount         numeric(14,2) NOT NULL,
    PRIMARY KEY (fiscal_year_id, account_id, period),
    FOREIGN KEY (fiscal_year_id, account_id) REFERENCES oa.budget_line ON DELETE CASCADE
);

-- ---------------------------------------------------------------------------
-- 2. Ledger settings
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS oa.ledger_setting (
    association_id               bigint PRIMARY KEY REFERENCES oa.association ON DELETE CASCADE,
    bank_account_id              bigint REFERENCES oa.account,       -- asset
    receivable_account_id        bigint REFERENCES oa.account,       -- asset: owners' arrears
    payable_account_id           bigint REFERENCES oa.account,       -- liability: suppliers
    vat_input_account_id         bigint REFERENCES oa.account,       -- købsmoms (VAT-registered only)
    vat_output_account_id        bigint REFERENCES oa.account,       -- salgsmoms
    retained_earnings_account_id bigint REFERENCES oa.account,       -- equity: overført resultat
    lock_date                    date,                               -- nothing posted on or before
    updated_at                   timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- 3. Journal
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS oa.journal_entry (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id bigint      NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    fiscal_year_id bigint      NOT NULL REFERENCES oa.fiscal_year,
    entry_no       text,                                             -- '2026-001', set on posting
    entry_date     date        NOT NULL,
    description    text        NOT NULL,
    source_type    text        NOT NULL DEFAULT 'manual' CHECK (source_type IN
                   ('manual','opening','invoice','charge','payment','closing','reversal')),
    source_id      bigint,                                           -- invoice / charge / payment id
    status         text        NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','posted')),
    posted_at      timestamptz,
    reverses_id    bigint      REFERENCES oa.journal_entry,
    reversed_by_id bigint      REFERENCES oa.journal_entry,
    document_id    bigint      REFERENCES oa.document,               -- the voucher (bilag)
    created_at     timestamptz NOT NULL DEFAULT now(),
    CHECK ((status = 'posted') = (entry_no IS NOT NULL AND posted_at IS NOT NULL)),
    CHECK ((source_type IN ('invoice','charge','payment')) = (source_id IS NOT NULL)),
    CHECK ((source_type = 'reversal') = (reverses_id IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS journal_entry_no_key
    ON oa.journal_entry (association_id, entry_no) WHERE entry_no IS NOT NULL;
-- A source document is posted at most once, unless that posting was reversed.
CREATE UNIQUE INDEX IF NOT EXISTS journal_entry_source_key
    ON oa.journal_entry (source_type, source_id) WHERE source_id IS NOT NULL AND reversed_by_id IS NULL;
-- One standing closing entry per fiscal year.
CREATE UNIQUE INDEX IF NOT EXISTS journal_entry_closing_key
    ON oa.journal_entry (fiscal_year_id) WHERE source_type = 'closing' AND reversed_by_id IS NULL;
CREATE INDEX IF NOT EXISTS journal_entry_date_idx ON oa.journal_entry (association_id, entry_date);

CREATE TABLE IF NOT EXISTS oa.journal_line (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entry_id        bigint        NOT NULL REFERENCES oa.journal_entry ON DELETE CASCADE,
    account_id      bigint        NOT NULL REFERENCES oa.account,
    debit           numeric(14,2) NOT NULL DEFAULT 0 CHECK (debit >= 0),
    credit          numeric(14,2) NOT NULL DEFAULT 0 CHECK (credit >= 0),
    description     text,
    unit_id         bigint        REFERENCES oa.unit,
    counterparty_id bigint        REFERENCES oa.counterparty,
    cost_center_id  bigint        REFERENCES oa.cost_center,
    CHECK ((debit = 0) <> (credit = 0))                              -- exactly one side
);
CREATE INDEX IF NOT EXISTS journal_line_entry_idx   ON oa.journal_line (entry_id);
CREATE INDEX IF NOT EXISTS journal_line_account_idx ON oa.journal_line (account_id);

-- Header: fiscal year from the date; periods; immutability once posted.
CREATE OR REPLACE FUNCTION oa.journal_entry_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    fy   oa.fiscal_year;
    lock date;
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.status = 'posted' THEN
            RAISE EXCEPTION 'journal entry % is posted and cannot be deleted; reverse it instead', OLD.entry_no;
        END IF;
        RETURN OLD;
    END IF;

    IF TG_OP = 'UPDATE' AND OLD.status = 'posted' THEN
        -- The only change allowed on a posted entry is recording the entry that reverses it.
        IF OLD.reversed_by_id IS NOT NULL
           OR to_jsonb(NEW) - 'reversed_by_id' IS DISTINCT FROM to_jsonb(OLD) - 'reversed_by_id' THEN
            RAISE EXCEPTION 'journal entry % is posted and cannot be changed; reverse it instead', OLD.entry_no;
        END IF;
        RETURN NEW;
    END IF;

    IF NEW.fiscal_year_id IS NULL THEN
        SELECT id INTO NEW.fiscal_year_id FROM oa.fiscal_year
        WHERE association_id = NEW.association_id AND NEW.entry_date BETWEEN start_date AND end_date;
        IF NEW.fiscal_year_id IS NULL THEN
            RAISE EXCEPTION 'no fiscal year covers %', NEW.entry_date;
        END IF;
    END IF;
    SELECT * INTO fy FROM oa.fiscal_year WHERE id = NEW.fiscal_year_id;
    IF fy.association_id <> NEW.association_id THEN
        RAISE EXCEPTION 'fiscal year % belongs to another association', fy.label;
    END IF;
    IF NEW.entry_date NOT BETWEEN fy.start_date AND fy.end_date THEN
        RAISE EXCEPTION 'entry date % is outside fiscal year % (% to %)',
            NEW.entry_date, fy.label, fy.start_date, fy.end_date;
    END IF;
    IF NEW.status = 'posted' THEN
        IF fy.closed THEN
            RAISE EXCEPTION 'fiscal year % is closed', fy.label;
        END IF;
        SELECT lock_date INTO lock FROM oa.ledger_setting WHERE association_id = NEW.association_id;
        IF lock IS NOT NULL AND NEW.entry_date <= lock THEN
            RAISE EXCEPTION 'the ledger is locked up to and including %', lock;
        END IF;
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS journal_entry_guard ON oa.journal_entry;
CREATE TRIGGER journal_entry_guard BEFORE INSERT OR UPDATE OR DELETE ON oa.journal_entry
    FOR EACH ROW EXECUTE FUNCTION oa.journal_entry_guard();

-- A posted entry balances and has at least two lines.
CREATE OR REPLACE FUNCTION oa.journal_entry_balanced() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    d numeric; c numeric; n int;
BEGIN
    IF NEW.status = 'posted' AND (TG_OP = 'INSERT' OR OLD.status = 'draft') THEN
        SELECT coalesce(sum(debit), 0), coalesce(sum(credit), 0), count(*) INTO d, c, n
        FROM oa.journal_line WHERE entry_id = NEW.id;
        IF n < 2 THEN
            RAISE EXCEPTION 'journal entry needs at least two lines (has %)', n;
        END IF;
        IF d <> c THEN
            RAISE EXCEPTION 'journal entry does not balance: debit %, credit %', d, c;
        END IF;
    END IF;
    RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS journal_entry_balanced ON oa.journal_entry;
CREATE CONSTRAINT TRIGGER journal_entry_balanced AFTER INSERT OR UPDATE ON oa.journal_entry
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION oa.journal_entry_balanced();

-- Lines: not on a posted entry, and only on the entry's own association's accounts.
CREATE OR REPLACE FUNCTION oa.journal_line_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    e oa.journal_entry;
BEGIN
    SELECT * INTO e FROM oa.journal_entry
    WHERE id = CASE WHEN TG_OP = 'DELETE' THEN OLD.entry_id ELSE NEW.entry_id END;
    IF e.status = 'posted' THEN
        RAISE EXCEPTION 'journal entry % is posted; its lines cannot be changed', e.entry_no;
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.entry_id <> OLD.entry_id THEN
        PERFORM 1 FROM oa.journal_entry WHERE id = OLD.entry_id AND status = 'posted';
        IF FOUND THEN
            RAISE EXCEPTION 'lines of a posted entry cannot be moved';
        END IF;
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    PERFORM 1 FROM oa.account WHERE id = NEW.account_id AND association_id = e.association_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'account % does not belong to the entry''s association', NEW.account_id;
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS journal_line_guard ON oa.journal_line;
CREATE TRIGGER journal_line_guard BEFORE INSERT OR UPDATE OR DELETE ON oa.journal_line
    FOR EACH ROW EXECUTE FUNCTION oa.journal_line_guard();

-- Post a draft: gap-free number in the fiscal year's own series. Checks run in the triggers.
CREATE OR REPLACE FUNCTION oa.post_journal_entry(p_entry bigint) RETURNS text LANGUAGE plpgsql AS $$
DECLARE
    e  oa.journal_entry;
    fy oa.fiscal_year;
    no text;
BEGIN
    SELECT * INTO e FROM oa.journal_entry WHERE id = p_entry FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'journal entry % not found', p_entry;
    END IF;
    IF e.status = 'posted' THEN
        RETURN e.entry_no;
    END IF;
    SELECT * INTO fy FROM oa.fiscal_year WHERE id = e.fiscal_year_id;
    no := oa.next_number(e.association_id, 'journal:' || fy.id, extract(year FROM fy.start_date)::int);
    UPDATE oa.journal_entry SET status = 'posted', entry_no = no, posted_at = now() WHERE id = p_entry;
    RETURN no;
END $$;

-- ---------------------------------------------------------------------------
-- 4. Views
-- ---------------------------------------------------------------------------

-- Posted lines with their entry and account. `amount` is debit - credit; `normal_amount` has the
-- account's normal sign (positive = a debit on asset/expense, a credit on liability/equity/income).
-- `is_closing` marks year-end closing entries and their reversals: left out of income statements.
CREATE OR REPLACE VIEW oa.v_ledger_line AS
SELECT l.id AS line_id, e.id AS entry_id, e.association_id, e.fiscal_year_id, e.entry_no, e.entry_date,
       e.description AS entry_description, e.source_type, e.source_id, e.document_id,
       (e.source_type = 'closing' OR coalesce(r.source_type = 'closing', false)) AS is_closing,
       l.account_id, a.number AS account_number, a.name AS account_name, a.kind AS account_kind,
       l.debit, l.credit, l.debit - l.credit AS amount,
       CASE WHEN a.kind IN ('asset','expense') THEN l.debit - l.credit ELSE l.credit - l.debit END
           AS normal_amount,
       l.description, l.unit_id, l.counterparty_id, l.cost_center_id
FROM oa.journal_line l
JOIN oa.journal_entry e ON e.id = l.entry_id
JOIN oa.account a       ON a.id = l.account_id
LEFT JOIN oa.journal_entry r ON r.id = e.reverses_id
WHERE e.status = 'posted';

COMMIT;
