import os
from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql+psycopg://oa_app@localhost:5432/oa")
# Separate connection for the pii schema. Leave unset to disable the identity endpoints.
PII_DATABASE_URL = os.environ.get("PII_DATABASE_URL")

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(engine, expire_on_commit=False)

pii_engine = create_engine(PII_DATABASE_URL, pool_pre_ping=True) if PII_DATABASE_URL else None
PiiSessionLocal = sessionmaker(pii_engine, expire_on_commit=False) if pii_engine else None


def get_db() -> Iterator[Session]:
    with SessionLocal() as session:
        yield session


def get_pii_db() -> Iterator[Session]:
    if PiiSessionLocal is None:
        from fastapi import HTTPException

        raise HTTPException(503, "Identity store is not configured (PII_DATABASE_URL)")
    with PiiSessionLocal() as session:
        yield session
