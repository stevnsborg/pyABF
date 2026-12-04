"""db/migrate.py and the health endpoints."""

import os
import sys

import pytest
from conftest import ADMIN_URL, ROOT, _url_for, psycopg

sys.path.insert(0, str(ROOT / "db"))
import migrate

DB_NAME = "oa_migrate_test"
MIGRATIONS = sorted(p.name for p in (ROOT / "db" / "migrations").glob("*.sql"))


@pytest.fixture
def fresh_db():
    try:
        admin = psycopg.connect(ADMIN_URL, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as e:
        pytest.skip(f"PostgreSQL not reachable at TEST_ADMIN_URL ({e.__class__.__name__})")
    with admin:
        admin.execute(f"DROP DATABASE IF EXISTS {DB_NAME}")
        admin.execute(f"CREATE DATABASE {DB_NAME}")
    yield _url_for(DB_NAME)
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {DB_NAME} WITH (FORCE)")


def _tables(url: str) -> int:
    with psycopg.connect(url) as conn:
        return conn.execute("SELECT count(*) FROM information_schema.tables "
                            "WHERE table_schema IN ('oa','pii') AND table_type='BASE TABLE'").fetchone()[0]


def test_fresh_database_then_rerun(fresh_db, monkeypatch):
    monkeypatch.setenv("OA_APP_PASSWORD", "app-pw")
    monkeypatch.delenv("OA_PII_PASSWORD", raising=False)
    assert migrate.migrate(fresh_db, log=lambda m: None) == ["schema.sql", *MIGRATIONS]
    assert _tables(fresh_db) == 37
    assert migrate.migrate(fresh_db, log=lambda m: None) == []
    with psycopg.connect(fresh_db) as conn:
        grants = conn.execute("SELECT has_table_privilege('oa_app', 'oa.document', 'INSERT'), "
                              "has_table_privilege('oa_app', 'oa.document_access_log', 'UPDATE'), "
                              "has_table_privilege('oa_app', 'pii.party_identity', 'SELECT')").fetchone()
    assert grants == (True, False, False)
    app_url = fresh_db.split("://", 1)[1].split("@", 1)[1]
    with psycopg.connect(f"postgresql://oa_app:app-pw@{app_url}") as conn:
        assert conn.execute("SELECT count(*) FROM oa.association").fetchone()[0] == 0


def test_database_set_up_by_hand_is_adopted(fresh_db):
    with psycopg.connect(fresh_db, autocommit=True) as conn:
        conn.execute((ROOT / "db" / "schema.sql").read_text())
        conn.execute((ROOT / "db" / "migrations" / MIGRATIONS[0]).read_text())
    # schema.sql is recorded, not re-run; the migrations are idempotent and all get recorded.
    assert migrate.migrate(fresh_db, log=lambda m: None) == MIGRATIONS
    assert _tables(fresh_db) == 37


def test_changed_migration_stops_the_run(fresh_db):
    migrate.migrate(fresh_db, log=lambda m: None)
    with psycopg.connect(fresh_db, autocommit=True) as conn:
        conn.execute("UPDATE oa_meta.applied_migration SET sha256 = repeat('0', 64) WHERE name = %s",
                     (MIGRATIONS[-1],))
    with pytest.raises(RuntimeError, match="changed after it was applied"):
        migrate.migrate(fresh_db, log=lambda m: None)


def test_failed_migration_rolls_back(fresh_db, tmp_path, monkeypatch):
    db_dir = tmp_path / "db"
    (db_dir / "migrations").mkdir(parents=True)
    for name in ("schema.sql", "roles.sql"):
        (db_dir / name).write_text((ROOT / "db" / name).read_text())
    (db_dir / "migrations" / "0002_bad.sql").write_text(
        "CREATE TABLE oa.half_done (id int);\nSELECT 1/0;\n")
    monkeypatch.setattr(migrate, "DB_DIR", db_dir)
    with pytest.raises(psycopg.errors.DivisionByZero):
        migrate.migrate(fresh_db, log=lambda m: None)
    with psycopg.connect(fresh_db) as conn:
        assert conn.execute("SELECT to_regclass('oa.half_done')").fetchone()[0] is None
        assert [r[0] for r in conn.execute("SELECT name FROM oa_meta.applied_migration")] == ["schema.sql"]


def test_main_needs_a_url(monkeypatch, capsys):
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    assert migrate.main([]) == 2
    assert "MIGRATION_DATABASE_URL" in capsys.readouterr().err


def test_health_endpoints(client, monkeypatch):
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/health/ready").json() == {"status": "ok"}

    import app.main

    class Down:
        def __enter__(self):
            raise OSError("connection refused")

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(app.main, "SessionLocal", Down)
    response = client.get("/health/ready")
    assert response.status_code == 503 and response.json() == {"status": "database unavailable"}


def test_pool_settings_from_environment():
    from app import db
    assert db.POOL["pool_size"] == int(os.environ.get("DB_POOL_SIZE", "5"))
    assert db.engine.pool.size() == db.POOL["pool_size"]
