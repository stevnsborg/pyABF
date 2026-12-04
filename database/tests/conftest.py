"""Tests run against a real PostgreSQL. Set TEST_ADMIN_URL to a superuser connection
(default: postgres@localhost:5432). A fresh database `oa_test` is created from db/schema.sql."""

import os
import sys
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")
pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

ADMIN_URL = os.environ.get("TEST_ADMIN_URL", "postgresql://postgres@localhost:5432/postgres")
DB_NAME = "oa_test"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))   # so `app` imports when pytest runs from the repo root


def _url_for(dbname: str) -> str:
    base, _, query = ADMIN_URL.partition("?")
    base = base.rsplit("/", 1)[0] + "/" + dbname
    return base + ("?" + query if query else "")


@pytest.fixture(scope="session")
def client():
    try:
        conn = psycopg.connect(ADMIN_URL, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as e:
        pytest.skip(f"PostgreSQL not reachable at TEST_ADMIN_URL ({e.__class__.__name__})")
    with conn:
        conn.execute(f"DROP DATABASE IF EXISTS {DB_NAME}")
        conn.execute(f"CREATE DATABASE {DB_NAME}")
    with psycopg.connect(_url_for(DB_NAME), autocommit=True) as conn:
        conn.execute((ROOT / "db" / "schema.sql").read_text())
        for migration in sorted((ROOT / "db" / "migrations").glob("*.sql")):
            conn.execute(migration.read_text())

    url = _url_for(DB_NAME).replace("postgresql://", "postgresql+psycopg://", 1)
    os.environ["DATABASE_URL"] = url
    os.environ["PII_DATABASE_URL"] = url   # in production: a different role (db/roles.sql)

    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c
