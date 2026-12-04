from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from .db import SessionLocal
from .routers import condition, document_store, documents, finance, meetings, parties, sales, structure, valuation

app = FastAPI(
    title="Owners' association API",
    version="0.1.0",
    description="Units and unit types, pseudonymous ownership, sales, expenditure and payments, "
                "per-unit improvements and deficits, valuation reports and deductions, meetings, "
                "VAT on charges and invoices (25 % by default), and document generation "
                "(invoices, reminders, sales notices, agendas, minutes, letters), and encrypted document "
                "storage with PDF handling and GDPR controls. "
                "PostgreSQL schema: db/schema.sql + db/migrations/.",
)

for module in (structure, parties, sales, finance, condition, valuation, meetings, documents, document_store):
    for router in module.routers:
        app.include_router(router)


@app.exception_handler(IntegrityError)
def integrity_error(request: Request, exc: IntegrityError):
    # Foreign key, unique, check and exclusion violations -> 409 with the constraint name.
    diag = getattr(exc.orig, "diag", None)
    return JSONResponse(status_code=409, content={
        "detail": "Constraint violation",
        "constraint": getattr(diag, "constraint_name", None),
        "message": getattr(diag, "message_primary", str(exc.orig)),
    })


@app.exception_handler(DBAPIError)
def db_error(request: Request, exc: DBAPIError):
    diag = getattr(exc.orig, "diag", None)
    return JSONResponse(status_code=400, content={
        "detail": "Database rejected the request",
        "message": getattr(diag, "message_primary", str(exc.orig)),
    })


@app.get("/health", tags=["meta"])
def health():
    """Liveness: the process answers. Does not touch the database."""
    return {"status": "ok"}


@app.get("/health/ready", tags=["meta"])
def ready():
    """Readiness: the database answers. 503 while it does not."""
    try:
        with SessionLocal() as session:
            session.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse(status_code=503, content={"status": "database unavailable"})
    return {"status": "ok"}
