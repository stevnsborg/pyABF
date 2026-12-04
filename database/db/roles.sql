-- Database roles. Run once as a superuser after schema.sql.
-- oa_app   : the FastAPI service. Full access to oa, NO access to pii.
-- oa_pii   : a separate, audited service/person that may re-identify parties.
-- Passwords are set outside version control: ALTER ROLE oa_app PASSWORD '...';

DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'oa_app') THEN CREATE ROLE oa_app LOGIN; END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'oa_pii') THEN CREATE ROLE oa_pii LOGIN; END IF;
END $$;

GRANT USAGE ON SCHEMA oa TO oa_app, oa_pii;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA oa TO oa_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA oa TO oa_app;

REVOKE ALL ON SCHEMA pii FROM PUBLIC, oa_app;
GRANT USAGE ON SCHEMA pii TO oa_pii;
GRANT SELECT, INSERT, UPDATE, DELETE ON pii.party_identity TO oa_pii;
GRANT SELECT, UPDATE (erased_at) ON oa.party TO oa_pii;

-- The access log (db/migrations/0004_document_storage.sql) is append-only for the API:
-- it may add entries and prune old ones, but never rewrite them.
DO $$ BEGIN
    IF to_regclass('oa.document_access_log') IS NOT NULL THEN
        REVOKE UPDATE ON oa.document_access_log FROM oa_app;
    END IF;
END $$;
