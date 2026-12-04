-- 0002_documents.sql - additions for document generation (invoices, notices, agendas, minutes).
--
-- Additive only: new columns with defaults, new tables, one widened CHECK. Nothing existing is
-- renamed or dropped, so the API and data from 0001 (db/schema.sql) keep working.
-- Apply after schema.sql:   psql $URL -f db/schema.sql -f db/migrations/0002_documents.sql -f db/roles.sql
--
-- What each part is for
--   1. association: sender details for letterheads and the bank account owners pay into.
--   2. number_series + oa.next_number(): gap-free invoice numbers (bogføringsloven).
--   3. owner_invoice: invoices/opkrævninger the association sends to owners; charges point to the
--      invoice they were billed on. (oa.invoice stays what it is: incoming purchase invoices.)
--   4. board_membership, meeting, meeting_item, meeting_attendance, action_item: agendas, minutes,
--      decisions and follow-ups. People appear as party UUIDs only, as in 0001.
--   5. document.kind: generated documents can be registered like scanned ones.

-- ---------------------------------------------------------------------------
-- 1. Sender details
-- ---------------------------------------------------------------------------

ALTER TABLE oa.association
    ADD COLUMN IF NOT EXISTS email          text,
    ADD COLUMN IF NOT EXISTS phone          text,
    ADD COLUMN IF NOT EXISTS website        text,
    ADD COLUMN IF NOT EXISTS bank_reg       text CHECK (bank_reg ~ '^[0-9]{4}$'),
    ADD COLUMN IF NOT EXISTS bank_account   text CHECK (bank_account ~ '^[0-9]{1,10}$'),
    ADD COLUMN IF NOT EXISTS vat_registered boolean  NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS payment_days   smallint NOT NULL DEFAULT 14 CHECK (payment_days BETWEEN 0 AND 90),
    -- Design overrides for pyabf.documents.HouseStyle (colours, logo, language, signature,
    -- footer_text, labels ...). Keys are validated by the renderer.
    ADD COLUMN IF NOT EXISTS document_style jsonb    NOT NULL DEFAULT '{}'::jsonb
        CHECK (jsonb_typeof(document_style) = 'object');

-- ---------------------------------------------------------------------------
-- 2. Gap-free number series
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS oa.number_series (
    association_id bigint   NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    series         text     NOT NULL,                                -- 'owner_invoice'
    year           smallint NOT NULL,
    last_value     integer  NOT NULL DEFAULT 0 CHECK (last_value >= 0),
    PRIMARY KEY (association_id, series, year)
);

-- Next number as '<year>-<nnn>'. The row stays locked until the transaction ends, and a rollback
-- also rolls back the increment, so numbers are never skipped or handed out twice.
CREATE OR REPLACE FUNCTION oa.next_number(p_association bigint, p_series text, p_year int)
RETURNS text LANGUAGE sql AS $$
    INSERT INTO oa.number_series AS n (association_id, series, year, last_value)
    VALUES (p_association, p_series, p_year, 1)
    ON CONFLICT (association_id, series, year) DO UPDATE SET last_value = n.last_value + 1
    RETURNING p_year::text || '-' || lpad(n.last_value::text, 3, '0');
$$;

-- ---------------------------------------------------------------------------
-- 3. Invoices to owners
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS oa.owner_invoice (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id bigint      NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    unit_id        bigint      NOT NULL REFERENCES oa.unit,
    invoice_no     text        NOT NULL,
    issue_date     date        NOT NULL,
    due_date       date        NOT NULL CHECK (due_date >= issue_date),
    status         text        NOT NULL DEFAULT 'issued' CHECK (status IN ('issued','cancelled')),
    document_id    bigint      REFERENCES oa.document,                -- the PDF that was sent
    notes          text,
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (association_id, invoice_no)
);
CREATE INDEX IF NOT EXISTS owner_invoice_unit_idx ON oa.owner_invoice (unit_id);

-- Which invoice a charge was billed on. Paid / open is still derived from payment_allocation.
ALTER TABLE oa.charge
    ADD COLUMN IF NOT EXISTS owner_invoice_id bigint REFERENCES oa.owner_invoice ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS charge_owner_invoice_idx ON oa.charge (owner_invoice_id);

-- ---------------------------------------------------------------------------
-- 4. Board, meetings, agenda items, decisions, attendance, action items
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS oa.board_membership (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id bigint NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    party_id       uuid   NOT NULL REFERENCES oa.party,
    role           text   NOT NULL CHECK (role IN ('chair','vice_chair','treasurer','secretary','member','alternate')),
    valid_from     date   NOT NULL,
    valid_to       date   CHECK (valid_to IS NULL OR valid_to > valid_from),           -- exclusive
    EXCLUDE USING gist (association_id WITH =, party_id WITH =,
                        daterange(valid_from, valid_to, '[)') WITH &&)
);

CREATE TABLE IF NOT EXISTS oa.meeting (
    id                    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id        bigint      NOT NULL REFERENCES oa.association ON DELETE CASCADE,
    meeting_type          text        NOT NULL DEFAULT 'board'
                          CHECK (meeting_type IN ('board','general','extraordinary','committee','other')),
    title                 text,                                       -- overrides the default heading
    meeting_date          date        NOT NULL,
    start_time            time,
    end_time              time        CHECK (end_time IS NULL OR start_time IS NULL OR end_time > start_time),
    place                 text,
    status                text        NOT NULL DEFAULT 'planned'
                          CHECK (status IN ('planned','notice_sent','held','minutes_approved','cancelled')),
    notice_sent_date      date,
    intro                 text,                                       -- formal notice text above the agenda
    contact               text,                                       -- apologies / questions to (role, not a name)
    quorum                text,                                       -- quorum statement in the minutes
    minutes_approved_date date,
    created_at            timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS meeting_assoc_date_idx ON oa.meeting (association_id, meeting_date);

-- Agenda item and, after the meeting, what happened under it. parent_id gives sub-items (5.1, 5.2).
CREATE TABLE IF NOT EXISTS oa.meeting_item (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    meeting_id       bigint   NOT NULL REFERENCES oa.meeting ON DELETE CASCADE,
    parent_id        bigint   REFERENCES oa.meeting_item ON DELETE CASCADE,
    position         smallint NOT NULL CHECK (position > 0),
    title            text     NOT NULL,
    description      text,
    kind             text     CHECK (kind IN ('decision','orientation','discussion')),
    presenter_party  uuid     REFERENCES oa.party,
    duration_minutes smallint CHECK (duration_minutes > 0),
    work_order_id    bigint   REFERENCES oa.work_order,               -- what the item is about, if anything
    deficit_id       bigint   REFERENCES oa.deficit,
    sale_id          bigint   REFERENCES oa.sale,
    -- minutes
    notes            text,
    decision         text,
    votes_for        integer  CHECK (votes_for >= 0),
    votes_against    integer  CHECK (votes_against >= 0),
    votes_abstain    integer  CHECK (votes_abstain >= 0),
    majority         text,
    UNIQUE NULLS NOT DISTINCT (meeting_id, parent_id, position)
);

-- Who was invited / present. A party (owner, board member) or a business (administrator, auditor).
CREATE TABLE IF NOT EXISTS oa.meeting_attendance (
    id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    meeting_id         bigint NOT NULL REFERENCES oa.meeting ON DELETE CASCADE,
    party_id           uuid   REFERENCES oa.party,
    counterparty_id    bigint REFERENCES oa.counterparty,
    role               text   NOT NULL DEFAULT 'member'
                       CHECK (role IN ('member','chair','minute_taker','owner','administrator','auditor','guest')),
    attendance         text   NOT NULL DEFAULT 'invited'
                       CHECK (attendance IN ('invited','present','absent','proxy')),
    proxy_holder_party uuid   REFERENCES oa.party,                    -- who held the proxy (general meetings)
    represents_unit_id bigint REFERENCES oa.unit,
    CHECK (num_nonnulls(party_id, counterparty_id) = 1),
    CHECK ((attendance = 'proxy') = (proxy_holder_party IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS meeting_attendance_party_uq
    ON oa.meeting_attendance (meeting_id, party_id) WHERE party_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS oa.action_item (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    meeting_item_id bigint NOT NULL REFERENCES oa.meeting_item ON DELETE CASCADE,
    title           text   NOT NULL,
    owner_party     uuid   REFERENCES oa.party,
    due_date        date,
    status          text   NOT NULL DEFAULT 'open' CHECK (status IN ('open','done','cancelled')),
    done_date       date,
    work_order_id   bigint REFERENCES oa.work_order,
    CHECK ((status = 'done') = (done_date IS NOT NULL))
);

-- ---------------------------------------------------------------------------
-- 5. Generated documents can be registered in oa.document
-- ---------------------------------------------------------------------------

ALTER TABLE oa.document DROP CONSTRAINT IF EXISTS document_kind_check;
ALTER TABLE oa.document ADD CONSTRAINT document_kind_check CHECK (kind IN (
    'invoice','receipt','credit_note','quote','statement','inspection_report','condition_report',
    'contract','photo','other',
    'owner_invoice','payment_reminder','sales_notice','agenda','minutes','letter','notice'));

-- ---------------------------------------------------------------------------
-- Grants (when db/roles.sql has already been run)
-- ---------------------------------------------------------------------------

DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'oa_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA oa TO oa_app;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA oa TO oa_app;
        GRANT EXECUTE ON FUNCTION oa.next_number(bigint, text, int) TO oa_app;
    END IF;
END $$;
