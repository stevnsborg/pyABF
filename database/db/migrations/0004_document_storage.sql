-- 0004_document_storage.sql - encrypted document storage, PDF text search, access log.
-- Apply after schema.sql, 0002_documents.sql and 0003_vat_and_valuation.sql.
--
--   1. oa.document stops pointing at files stored elsewhere (storage_uri) and instead holds the
--      metadata of a file the API has encrypted (AES-256-GCM, one key per file) and put in the
--      S3-compatible object store under a key with no names in it: assoc/<id>/<sha256>.
--      It also gets a classification, the person and unit it concerns, a retention date,
--      legal hold, erasure state and the extracted text (CPR numbers masked) for Danish search.
--   2. document.kind: every kind from 0002/0003 (generated documents and valuation reports),
--      plus sales statements, energy labels, insurance policies and bylaws.
--   3. oa.document_access_log: who did what with which document (GDPR art. 5(2), 32).
--   4. oa.work_order_document: documents attached to work orders.
--
-- Rows created under the old design point at unencrypted files the API cannot check, so the
-- migration stops if any exist: re-upload those files through POST /documents, or delete
-- them, then run it again. Safe to run twice.

BEGIN;

DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = 'oa' AND table_name = 'document' AND column_name = 'storage_uri')
       AND EXISTS (SELECT 1 FROM oa.document) THEN
        RAISE EXCEPTION 'oa.document has % rows stored the old way; re-upload them through the API first',
            (SELECT count(*) FROM oa.document);
    END IF;
END $$;

-- ---------------------------------------------------------------------------
-- 1. Encrypted storage, classification, retention, search
-- ---------------------------------------------------------------------------

ALTER TABLE oa.document DROP CONSTRAINT IF EXISTS document_association_id_sha256_key;
ALTER TABLE oa.document DROP COLUMN IF EXISTS storage_uri;
ALTER TABLE oa.document ALTER COLUMN sha256 SET NOT NULL;          -- of the original: proves it is unchanged
ALTER TABLE oa.document ALTER COLUMN mime_type SET DEFAULT 'application/pdf';
ALTER TABLE oa.document ALTER COLUMN mime_type SET NOT NULL;

ALTER TABLE oa.document
    ADD COLUMN IF NOT EXISTS status               text        NOT NULL DEFAULT 'available'
        CONSTRAINT document_status_check CHECK (status IN ('available','quarantined','deleted')),
    ADD COLUMN IF NOT EXISTS classification       text        NOT NULL DEFAULT 'internal'
        CONSTRAINT document_classification_check
        CHECK (classification IN ('public','internal','personal','sensitive')),
    ADD COLUMN IF NOT EXISTS party_id             uuid        REFERENCES oa.party,       -- the person it concerns
    ADD COLUMN IF NOT EXISTS unit_id              bigint      REFERENCES oa.unit,
    ADD COLUMN IF NOT EXISTS fiscal_year_id       bigint      REFERENCES oa.fiscal_year,
    ADD COLUMN IF NOT EXISTS size_bytes           bigint      CHECK (size_bytes >= 0),
    ADD COLUMN IF NOT EXISTS page_count           integer     CHECK (page_count >= 0),
    ADD COLUMN IF NOT EXISTS storage_key          text,                                  -- NULL once deleted
    ADD COLUMN IF NOT EXISTS key_id               text,                                  -- master key that wraps it
    ADD COLUMN IF NOT EXISTS wrapped_key          bytea,                                 -- data key, encrypted
    ADD COLUMN IF NOT EXISTS extracted            jsonb       NOT NULL DEFAULT '{}',     -- PDF facts, suggestions
    ADD COLUMN IF NOT EXISTS content_text         text,                                  -- CPR numbers masked
    ADD COLUMN IF NOT EXISTS search               tsvector    GENERATED ALWAYS AS (
        to_tsvector('danish', coalesce(title, '') || ' ' || coalesce(content_text, ''))) STORED,
    ADD COLUMN IF NOT EXISTS retention_until      date,                                  -- NULL = not decided
    ADD COLUMN IF NOT EXISTS legal_hold           boolean     NOT NULL DEFAULT false,    -- dispute: never delete
    ADD COLUMN IF NOT EXISTS supersedes_id        bigint      REFERENCES oa.document,
    ADD COLUMN IF NOT EXISTS uploaded_by          text,                                  -- pseudonymous user id
    ADD COLUMN IF NOT EXISTS erasure_requested_at timestamptz,                           -- GDPR art. 17
    ADD COLUMN IF NOT EXISTS deleted_at           timestamptz;

ALTER TABLE oa.document DROP CONSTRAINT IF EXISTS document_deleted_check;
ALTER TABLE oa.document ADD CONSTRAINT document_deleted_check
    CHECK ((status = 'deleted') = (deleted_at IS NOT NULL));
ALTER TABLE oa.document DROP CONSTRAINT IF EXISTS document_stored_check;
ALTER TABLE oa.document ADD CONSTRAINT document_stored_check
    CHECK (status = 'deleted' OR (storage_key IS NOT NULL AND key_id IS NOT NULL AND wrapped_key IS NOT NULL));
ALTER TABLE oa.document DROP CONSTRAINT IF EXISTS document_erased_check;
ALTER TABLE oa.document ADD CONSTRAINT document_erased_check
    CHECK (status <> 'deleted' OR (storage_key IS NULL AND wrapped_key IS NULL AND content_text IS NULL
                                   AND extracted = '{}'));
ALTER TABLE oa.document DROP CONSTRAINT IF EXISTS document_sensitive_check;
ALTER TABLE oa.document ADD CONSTRAINT document_sensitive_check       -- sensitive documents are not indexed
    CHECK (classification <> 'sensitive' OR content_text IS NULL);

CREATE UNIQUE INDEX IF NOT EXISTS document_live_sha256 ON oa.document (association_id, sha256)
    WHERE status <> 'deleted';
CREATE INDEX IF NOT EXISTS document_search_idx    ON oa.document USING gin (search);
CREATE INDEX IF NOT EXISTS document_extracted_idx ON oa.document USING gin (extracted jsonb_path_ops);
CREATE INDEX IF NOT EXISTS document_party_idx     ON oa.document (party_id) WHERE party_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS document_retention_idx ON oa.document (retention_until) WHERE status <> 'deleted';

-- ---------------------------------------------------------------------------
-- 2. Kinds
-- ---------------------------------------------------------------------------

ALTER TABLE oa.document DROP CONSTRAINT IF EXISTS document_kind_check;
ALTER TABLE oa.document ADD CONSTRAINT document_kind_check CHECK (kind IN (
    'invoice','receipt','credit_note','quote','statement','owner_invoice','payment_reminder',
    'sales_statement','sales_notice','valuation_report',
    'inspection_report','condition_report','energy_label',
    'contract','insurance_policy','agenda','minutes','bylaws',
    'letter','notice','photo','other'));

-- ---------------------------------------------------------------------------
-- 3. Access log. Pseudonymous user ids only; pruned after ACCESS_LOG_RETENTION_DAYS.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS oa.document_access_log (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id bigint      REFERENCES oa.document ON DELETE CASCADE,  -- NULL for actions on a party
    party_id    uuid        REFERENCES oa.party,
    at          timestamptz NOT NULL DEFAULT now(),
    actor       text        NOT NULL,
    role        text        NOT NULL,
    action      text        NOT NULL CHECK (action IN ('upload','download','read_text','search','update','link',
                'denied','erasure','retention_delete','access_request','archive')),
    detail      jsonb       NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS document_access_log_doc_idx ON oa.document_access_log (document_id, at);
CREATE INDEX IF NOT EXISTS document_access_log_at_idx  ON oa.document_access_log (at);

-- ---------------------------------------------------------------------------
-- 4. Documents on work orders
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS oa.work_order_document (
    work_order_id bigint NOT NULL REFERENCES oa.work_order ON DELETE CASCADE,
    document_id   bigint NOT NULL REFERENCES oa.document ON DELETE CASCADE,
    PRIMARY KEY (work_order_id, document_id)
);

-- ---------------------------------------------------------------------------
-- Grants (when db/roles.sql has already been run)
-- ---------------------------------------------------------------------------

DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'oa_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA oa TO oa_app;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA oa TO oa_app;
        REVOKE UPDATE ON oa.document_access_log FROM oa_app;   -- append-only for the API
    END IF;
END $$;

COMMIT;
