"""Tests run against a real PostgreSQL. Set TEST_ADMIN_URL to a superuser connection
(default: postgres@localhost:5432). A fresh database `oa_test` is created from db/schema.sql."""

import base64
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


ADMIN = {"X-Actor-Id": "u-admin-1", "X-Actor-Role": "administrator"}


def actor(role: str, party: str | None = None, actor_id: str | None = None) -> dict:
    h = {"X-Actor-Id": actor_id or f"u-{role}-1", "X-Actor-Role": role}
    if party:
        h["X-Actor-Party"] = party
    return h


@pytest.fixture(scope="session")
def storage_dir(tmp_path_factory):
    return tmp_path_factory.mktemp("documents")


@pytest.fixture(scope="session")
def client(storage_dir):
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
    os.environ["STORAGE_BACKEND"] = "local"
    os.environ["LOCAL_STORAGE_DIR"] = str(storage_dir)
    os.environ["DOCUMENT_MASTER_KEY"] = base64.b64encode(os.urandom(32)).decode()
    os.environ["ACTOR_HEADERS_TRUSTED"] = "1"

    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app, headers=ADMIN) as c:
        yield c


@pytest.fixture(scope="session")
def upload(client):
    """Upload a generated one-page PDF; returns the response."""
    from pdfgen import make_pdf

    def _upload(association_id: int, kind: str, title: str, lines: list[str], headers: dict | None = None,
                javascript: str | None = None, data: bytes | None = None, **form):
        body = data if data is not None else make_pdf(lines, javascript)
        fields = {"association_id": str(association_id), "kind": kind, "title": title,
                  **{k: str(v) for k, v in form.items() if v is not None}}
        return client.post("/documents", data=fields, files={"file": ("x.pdf", body, "application/pdf")},
                           headers=headers or ADMIN)
    return _upload
