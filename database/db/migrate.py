"""Bring a database up to date: schema, migrations, roles. Safe to run at every deploy.

    python db/migrate.py                       # uses MIGRATION_DATABASE_URL
    python db/migrate.py postgresql://owner@host:5432/oa

Connect as the owner of the database (or a superuser): the script creates schemas, the
btree_gist extension and the roles in db/roles.sql.

1. Takes an advisory lock, so two runs (two Jobs, or a Job and a person) never overlap.
2. Applies db/schema.sql once. A database that already has the schema (set up by hand with
   psql, as in the README) is recorded as having it, not changed.
3. Applies every file in db/migrations/ that is not recorded yet, in name order, each in one
   transaction, and records it with its SHA-256 in oa_meta.applied_migration. A recorded file
   whose content has changed stops the run: write a new migration instead.
4. Applies db/roles.sql every time, so tables added by a migration get their grants.
5. Sets the passwords of oa_app and oa_pii from OA_APP_PASSWORD and OA_PII_PASSWORD, if set.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path

import psycopg
from psycopg import sql

DB_DIR = Path(__file__).resolve().parent
LOCK_ID = 7_316_221_043  # any constant; shared by every run of this script
ROLE_PASSWORDS = {"oa_app": "OA_APP_PASSWORD", "oa_pii": "OA_PII_PASSWORD"}
_OWN_TRANSACTION = re.compile(r"^\s*BEGIN\s*;", re.M | re.I)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_file(conn: psycopg.Connection, path: Path) -> None:
    """Run a SQL file in one transaction (files with their own BEGIN/COMMIT run as they are)."""
    text = path.read_text(encoding="utf-8")
    if not _OWN_TRANSACTION.search(text):
        text = f"BEGIN;\n{text}\nCOMMIT;"
    try:
        conn.execute(text)
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _record(conn: psycopg.Connection, name: str, sha: str) -> None:
    conn.execute("INSERT INTO oa_meta.applied_migration (name, sha256) VALUES (%s, %s)", (name, sha))


def migrate(url: str, log=print) -> list[str]:
    """Apply what is missing. Returns the names of the files applied (roles.sql excluded)."""
    applied: list[str] = []
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_ID,))
        try:
            conn.execute("CREATE SCHEMA IF NOT EXISTS oa_meta")
            conn.execute("""CREATE TABLE IF NOT EXISTS oa_meta.applied_migration (
                                name       text PRIMARY KEY,
                                sha256     char(64) NOT NULL,
                                applied_at timestamptz NOT NULL DEFAULT now())""")
            done = dict(conn.execute("SELECT name, sha256 FROM oa_meta.applied_migration").fetchall())

            schema = DB_DIR / "schema.sql"
            if "schema.sql" not in done:
                if conn.execute("SELECT to_regclass('oa.association')").fetchone()[0] is None:
                    log("apply schema.sql")
                    _run_file(conn, schema)
                    applied.append("schema.sql")
                else:
                    log("schema.sql: schema exists, recorded as applied")
                _record(conn, "schema.sql", _sha256(schema))

            for path in sorted((DB_DIR / "migrations").glob("*.sql")):
                sha = _sha256(path)
                if path.name in done:
                    if done[path.name] != sha:
                        raise RuntimeError(f"{path.name} changed after it was applied; add a new migration instead")
                    continue
                log(f"apply migrations/{path.name}")
                _run_file(conn, path)
                _record(conn, path.name, sha)
                applied.append(path.name)

            log("apply roles.sql")
            _run_file(conn, DB_DIR / "roles.sql")
            for role, env in ROLE_PASSWORDS.items():
                if password := os.environ.get(env):
                    statement = sql.SQL("ALTER ROLE {} PASSWORD {}")
                    conn.execute(statement.format(sql.Identifier(role), sql.Literal(password)))
                    log(f"password set for {role}")
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_ID,))
    return applied


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    url = argv[0] if argv else os.environ.get("MIGRATION_DATABASE_URL")
    if not url:
        print("Give a database URL or set MIGRATION_DATABASE_URL", file=sys.stderr)
        return 2
    applied = migrate(url.replace("postgresql+psycopg://", "postgresql://", 1))
    print(f"done: {len(applied)} file(s) applied")
    return 0


if __name__ == "__main__":
    sys.exit(main())
