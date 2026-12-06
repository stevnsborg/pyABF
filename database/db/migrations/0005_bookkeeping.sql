-- 0005_bookkeeping.sql - bank imports without duplicates and a double-entry general ledger.
-- Apply after 0004_document_storage.sql. Additive; safe to run twice.
--
--   1. oa.account: report_group (where the account lands in the annual accounts, the same keys as
--      pyabf.bookkeeping.GROUPS), vat_code and tax_class.
--   2. oa.bank_account: the association's bank accounts, each tied to a ledger (asset) account.
--   3. oa.import_batch: one row per imported file (name, SHA-256, counts, period).
--   4. oa.bank_transaction: one row per bank-statement line. UNIQUE (bank_account_id, fingerprint)
--      makes a duplicate impossible, also when two imports run at the same time. The fingerprint is
--      computed by pyabf.bookkeeping (date, amount, normalised text, occurrence number that day).
--   5. oa.categorization_rule: regular expressions that give a line its account.
--   6. oa.journal_entry / oa.journal_line: the general ledger (debit positive). Every entry balances
--      (checked at commit), gets a gap-free voucher number, and can never be changed or deleted:
--      a mistake is corrected with a reversal (bogføringsloven). Entries dated in a closed fiscal
--      year are refused.
--   7. Views: oa.v_journal_posting (the postings table pyabf's reports read) and
--      oa.v_bank_reconciliation (statement balance vs book balance per bank account).

BEGIN;

-- ---------------------------------------------------------------------------
-- 1. Chart of accounts: report group, VAT and tax class
-- ---------------------------------------------------------------------------

ALTER TABLE oa.account
    ADD COLUMN IF NOT EXISTS report_group text CHECK (report_group IN (
        'boligafgift','leje_bolig','leje_erhverv','andre_indtaegter','ejendomsskatter','forsikringer','forbrug',
        'administration','drift','vedligehold_loebende','vedligehold_genopretning','gi','afskrivninger',
        'renteindtaegter','finansielle_udgifter','ejendom','driftsmidler','tilgodehavender','likvider',
        'prioritetsgaeld','kortfristet_gaeld','andelsindskud','reserver','overfoert_resultat')),
    ADD COLUMN IF NOT EXISTS vat_code  text NOT NULL DEFAULT 'outside' CHECK (vat_code IN ('exempt','standard','outside')),
    ADD COLUMN IF NOT EXISTS tax_class text NOT NULL DEFAULT 'common'
        CHECK (tax_class IN ('member','letting','financial','common','none'));

-- ---------------------------------------------------------------------------
-- 2-5. Bank accounts, imports, transactions, rules
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS oa.bank_account (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id    bigint  NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    name              text    NOT NULL,                              -- "Driftskonto"
    reg_no            text    CHECK (reg_no ~ '^[0-9]{4}$'),
    account_no        text    CHECK (account_no ~ '^[0-9]{1,10}$'),
    ledger_account_id bigint  NOT NULL UNIQUE REFERENCES oa.account,  -- an asset account, e.g. 5300
    active            boolean NOT NULL DEFAULT true,
    UNIQUE (association_id, name)
);

CREATE TABLE IF NOT EXISTS oa.import_batch (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id  bigint      NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    bank_account_id bigint      NOT NULL REFERENCES oa.bank_account ON DELETE CASCADE,
    file_name       text        NOT NULL,
    file_sha256     char(64)    NOT NULL,
    imported_at     timestamptz NOT NULL DEFAULT now(),
    imported_by     text,                                            -- pseudonymous actor id
    rows_read       integer     NOT NULL DEFAULT 0,
    rows_inserted   integer     NOT NULL DEFAULT 0,
    rows_duplicate  integer     NOT NULL DEFAULT 0,
    rows_rejected   integer     NOT NULL DEFAULT 0,
    date_from       date,
    date_to         date
);
CREATE INDEX IF NOT EXISTS import_batch_file_idx ON oa.import_batch (bank_account_id, file_sha256);

CREATE TABLE IF NOT EXISTS oa.bank_transaction (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id   bigint        NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    bank_account_id  bigint        NOT NULL REFERENCES oa.bank_account ON DELETE CASCADE,
    import_batch_id  bigint        REFERENCES oa.import_batch ON DELETE SET NULL,
    booking_date     date          NOT NULL,
    value_date       date,
    amount           numeric(14,2) NOT NULL,                         -- in +, out -
    text             text          NOT NULL DEFAULT '',
    counterparty     text,
    reference        text,
    external_id      text,
    balance_after    numeric(14,2),
    source_row       integer,
    fingerprint      char(64)      NOT NULL,
    account_id       bigint        REFERENCES oa.account,             -- category (counter-account)
    status           text          NOT NULL DEFAULT 'new'
                     CHECK (status IN ('new','categorized','posted','ignored')),
    journal_entry_id bigint,                                          -- FK below
    payment_id       bigint        REFERENCES oa.payment,
    notes            text,
    UNIQUE (bank_account_id, fingerprint),
    CHECK (status <> 'categorized' OR account_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS bank_transaction_date_idx ON oa.bank_transaction (association_id, booking_date);
CREATE INDEX IF NOT EXISTS bank_transaction_status_idx ON oa.bank_transaction (association_id, status);

CREATE TABLE IF NOT EXISTS oa.categorization_rule (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id bigint        NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    pattern        text          NOT NULL,                           -- regular expression, case-insensitive
    account_id     bigint        NOT NULL REFERENCES oa.account,
    direction      text          CHECK (direction IN ('in','out')),
    min_amount     numeric(14,2) CHECK (min_amount >= 0),
    max_amount     numeric(14,2) CHECK (max_amount >= 0),
    priority       integer       NOT NULL DEFAULT 100,
    note           text,
    active         boolean       NOT NULL DEFAULT true
);

-- ---------------------------------------------------------------------------
-- 6. General ledger
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS oa.journal_entry (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id      bigint      NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    voucher_no          text        NOT NULL,                        -- '2026-001', gap-free per year
    entry_date          date        NOT NULL,
    description         text        NOT NULL,
    source              text        NOT NULL DEFAULT 'manual'
                        CHECK (source IN ('bank','manual','opening','closing','adjustment','reversal')),
    bank_transaction_id bigint      REFERENCES oa.bank_transaction,  -- a line reposted after a reversal has two
    reverses_id         bigint      UNIQUE REFERENCES oa.journal_entry,
    document_id         bigint      REFERENCES oa.document,          -- the voucher (bilag)
    created_at          timestamptz NOT NULL DEFAULT now(),
    created_by          text,
    UNIQUE (association_id, voucher_no)
);
CREATE INDEX IF NOT EXISTS journal_entry_date_idx ON oa.journal_entry (association_id, entry_date);
CREATE INDEX IF NOT EXISTS journal_entry_bank_idx ON oa.journal_entry (bank_transaction_id);

CREATE TABLE IF NOT EXISTS oa.journal_line (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    journal_entry_id bigint        NOT NULL REFERENCES oa.journal_entry ON DELETE CASCADE,
    account_id       bigint        NOT NULL REFERENCES oa.account,
    amount           numeric(14,2) NOT NULL CHECK (amount <> 0),     -- debit +, credit -
    unit_id          bigint        REFERENCES oa.unit,
    description      text
);
CREATE INDEX IF NOT EXISTS journal_line_entry_idx ON oa.journal_line (journal_entry_id);
CREATE INDEX IF NOT EXISTS journal_line_account_idx ON oa.journal_line (account_id);

DO $$ BEGIN
    ALTER TABLE oa.bank_transaction
        ADD CONSTRAINT bank_transaction_journal_entry_fk FOREIGN KEY (journal_entry_id) REFERENCES oa.journal_entry;
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- Every entry balances and uses the association's own accounts; checked at commit.
CREATE OR REPLACE FUNCTION oa.check_journal_entry() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    e_id  bigint := coalesce(NEW.journal_entry_id, OLD.journal_entry_id);
    total numeric;
    n     integer;
    bad   integer;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM oa.journal_entry WHERE id = e_id) THEN
        RETURN NULL;                                       -- entry deleted with its lines
    END IF;
    SELECT coalesce(sum(amount), 0), count(*) INTO total, n FROM oa.journal_line WHERE journal_entry_id = e_id;
    IF total <> 0 OR n < 2 THEN
        RAISE EXCEPTION 'Journal entry % does not balance (sum %, % lines)', e_id, total, n
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT count(*) INTO bad FROM oa.journal_line l
      JOIN oa.journal_entry e ON e.id = l.journal_entry_id
      JOIN oa.account a ON a.id = l.account_id
     WHERE l.journal_entry_id = e_id AND a.association_id <> e.association_id;
    IF bad > 0 THEN
        RAISE EXCEPTION 'Journal entry % uses another association''s account', e_id USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END $$;

DROP TRIGGER IF EXISTS journal_line_balanced ON oa.journal_line;
CREATE CONSTRAINT TRIGGER journal_line_balanced AFTER INSERT OR UPDATE OR DELETE ON oa.journal_line
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION oa.check_journal_entry();

-- Posted entries are final. Set oa.allow_ledger_delete = 'on' in a session only to delete a whole
-- association (ON DELETE CASCADE) after the retention period.
CREATE OR REPLACE FUNCTION oa.ledger_is_final() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' AND current_setting('oa.allow_ledger_delete', true) = 'on' THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'Posted journal entries cannot be changed or deleted; post a reversal'
        USING ERRCODE = 'integrity_constraint_violation';
END $$;

DROP TRIGGER IF EXISTS journal_entry_final ON oa.journal_entry;
CREATE TRIGGER journal_entry_final BEFORE UPDATE OR DELETE ON oa.journal_entry
    FOR EACH ROW EXECUTE FUNCTION oa.ledger_is_final();
DROP TRIGGER IF EXISTS journal_line_final ON oa.journal_line;
CREATE TRIGGER journal_line_final BEFORE UPDATE OR DELETE ON oa.journal_line
    FOR EACH ROW EXECUTE FUNCTION oa.ledger_is_final();

-- No postings into a closed fiscal year.
CREATE OR REPLACE FUNCTION oa.journal_entry_open_period() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM oa.fiscal_year f
                WHERE f.association_id = NEW.association_id AND f.closed
                  AND NEW.entry_date BETWEEN f.start_date AND f.end_date) THEN
        RAISE EXCEPTION 'Fiscal year containing % is closed', NEW.entry_date USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS journal_entry_open_period ON oa.journal_entry;
CREATE TRIGGER journal_entry_open_period BEFORE INSERT ON oa.journal_entry
    FOR EACH ROW EXECUTE FUNCTION oa.journal_entry_open_period();

-- ---------------------------------------------------------------------------
-- 7. Views
-- ---------------------------------------------------------------------------

-- One row per journal line in the shape pyabf.bookkeeping.reports reads.
CREATE OR REPLACE VIEW oa.v_journal_posting AS
SELECT e.association_id, e.id AS journal_entry_id, e.entry_date AS date, e.voucher_no AS voucher,
       a.number AS account, l.amount, coalesce(l.description, e.description) AS text, e.source, l.unit_id
FROM oa.journal_line l
JOIN oa.journal_entry e ON e.id = l.journal_entry_id
JOIN oa.account a       ON a.id = l.account_id;

-- Per bank account: the statement's latest balance and the ledger's balance on the same account.
CREATE OR REPLACE VIEW oa.v_bank_reconciliation AS
SELECT b.id AS bank_account_id, b.association_id, b.name, a.number AS ledger_account,
       (SELECT count(*) FROM oa.bank_transaction t WHERE t.bank_account_id = b.id)                  AS transactions,
       (SELECT count(*) FROM oa.bank_transaction t
         WHERE t.bank_account_id = b.id AND t.status IN ('new','categorized'))                      AS unposted,
       (SELECT max(t.booking_date) FROM oa.bank_transaction t WHERE t.bank_account_id = b.id)       AS last_date,
       (SELECT t.balance_after FROM oa.bank_transaction t
         WHERE t.bank_account_id = b.id AND t.balance_after IS NOT NULL
         ORDER BY t.booking_date DESC, t.source_row DESC NULLS LAST, t.id DESC LIMIT 1)             AS statement_balance,
       (SELECT coalesce(sum(l.amount), 0) FROM oa.journal_line l WHERE l.account_id = a.id)         AS book_balance
FROM oa.bank_account b
JOIN oa.account a ON a.id = b.ledger_account_id;

COMMIT;
