-- 0002: encrypted document storage, PDF text search, access log, work-order documents.
-- Upgrades a database created from the first version of db/schema.sql (PR #5).
-- New installs: use db/schema.sql, which already contains this.
--
-- The old oa.document only pointed at files stored elsewhere, unencrypted. Those rows cannot
-- be carried over safely, so the migration stops if any exist: re-upload those files through
-- POST /documents/upload first, or delete them, then run it again.

BEGIN;

DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM oa.document) THEN
        RAISE EXCEPTION 'oa.document has % rows; re-upload them through the API before migrating',
            (SELECT count(*) FROM oa.document);
    END IF;
END $$;

DROP TABLE oa.document CASCADE;   -- also drops the foreign keys that point at it (re-added below)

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

ALTER TABLE oa.invoice ADD FOREIGN KEY (document_id) REFERENCES oa.document;
ALTER TABLE oa.payment ADD FOREIGN KEY (receipt_document_id) REFERENCES oa.document;
ALTER TABLE oa.improvement_document ADD FOREIGN KEY (document_id) REFERENCES oa.document ON DELETE CASCADE;
ALTER TABLE oa.deficit_document     ADD FOREIGN KEY (document_id) REFERENCES oa.document ON DELETE CASCADE;
ALTER TABLE oa.sale_document        ADD FOREIGN KEY (document_id) REFERENCES oa.document ON DELETE CASCADE;

CREATE TABLE oa.work_order_document (
    work_order_id bigint NOT NULL REFERENCES oa.work_order ON DELETE CASCADE,
    document_id   bigint NOT NULL REFERENCES oa.document ON DELETE CASCADE,
    PRIMARY KEY (work_order_id, document_id)
);

COMMIT;
