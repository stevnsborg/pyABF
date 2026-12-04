"""Documents: upload and check PDFs, download, search, link, and the GDPR operations.

Every read of a file or its text, every change, and every refusal is written to
oa.document_access_log with the caller's pseudonymous id.
"""

import hashlib
import uuid
from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, undefer

from .. import models as m
from .. import schemas as s
from ..access import LEVEL, Actor, can_read, get_actor, readable_sql
from ..config import get_settings
from ..crypto import CryptoError, decrypt_document, encrypt_document
from ..db import get_db
from ..documents import builders as b
from ..documents import rendering
from ..pdf import PdfRejected, analyse_pdf, detect_personal_data
from ..retention import POLICY, delete_document_content, retention_until
from ..retention import run as run_retention
from ..storage import Storage, StorageNotFound, get_storage, storage_key
from .documents import get_identities

router = APIRouter(prefix="/documents", tags=["documents"])
party_router = APIRouter(prefix="/parties/{party_id}/documents", tags=["documents (GDPR)"])

# Erasure requests: these kinds are deleted at once when no retention period or legal hold
# applies. Governance and building records are restricted and left for the board to decide.
ERASE_ON_REQUEST = {"photo", "other"}


def log(db: Session, actor: Actor, action: str, document_id: int | None = None,
        party_id: uuid.UUID | None = None, **detail) -> None:
    db.add(m.DocumentAccessLog(document_id=document_id, party_id=party_id, actor=actor.id,
                               role=actor.role, action=action, detail=detail))


def _master_key() -> bytes:
    key = get_settings().master_key
    if key is None:
        raise HTTPException(503, "Document encryption is not configured (DOCUMENT_MASTER_KEY). "
                                 "Files are never stored unencrypted.")
    return key


def _max_class(*levels: str) -> str:
    return max(levels, key=LEVEL.__getitem__)


def _check_title(title: str) -> str:
    title = title.strip()
    if not title:
        raise HTTPException(422, "Title is required")
    _, found = detect_personal_data(title)
    if found:
        raise HTTPException(422, "Titles are shown in lists, so leave out CPR numbers, e-mail addresses "
                                 "and phone numbers. Link the person with party_id instead.")
    return title


def _readable_doc(db: Session, actor: Actor, document_id: int, *, with_text: bool = False) -> m.Document:
    stmt = select(m.Document).where(m.Document.id == document_id)
    if with_text:
        stmt = stmt.options(undefer(m.Document.content_text))
    doc = db.scalars(stmt).first()
    if doc is None:
        raise HTTPException(404, "Document not found")
    if not can_read(actor, doc):
        log(db, actor, "denied", doc.id)
        db.commit()
        raise HTTPException(404, "Document not found")   # do not reveal that it exists
    return doc


def _decrypt(doc: m.Document, storage: Storage) -> bytes:
    try:
        blob = storage.get(doc.storage_key)
        data = decrypt_document(blob, doc.wrapped_key, _master_key(), doc.storage_key.encode())
    except StorageNotFound:
        raise HTTPException(500, "The stored file is missing") from None
    except CryptoError:
        raise HTTPException(500, "The stored file failed its integrity check") from None
    if hashlib.sha256(data).hexdigest() != doc.sha256:
        raise HTTPException(500, "The stored file failed its integrity check")
    return data


# --- upload ------------------------------------------------------------------------------------

@router.post("", response_model=s.DocumentOut, status_code=201,
             summary="Upload a PDF: checked, classified, encrypted and stored")
async def upload(
    file: UploadFile = File(...),
    association_id: int = Form(...),
    kind: s.DocumentKind = Form(...),
    title: str = Form(..., max_length=200),
    classification: s.Classification | None = Form(None),
    issued_date: date | None = Form(None),
    party_id: uuid.UUID | None = Form(None),
    unit_id: int | None = Form(None),
    fiscal_year_id: int | None = Form(None),
    supersedes_id: int | None = Form(None),
    actor: Actor = Depends(get_actor),
    db: Session = Depends(get_db),
    storage: Storage = Depends(get_storage),
):
    if not actor.can_write():
        raise HTTPException(403, "Only the board and the administrator can upload documents")
    limit = get_settings().max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"The file is larger than {get_settings().max_upload_mb} MB")
    return store_pdf(db, storage, actor, data, association_id=association_id, kind=kind, title=title,
                     classification=classification, issued_date=issued_date, party_id=party_id,
                     unit_id=unit_id, fiscal_year_id=fiscal_year_id, supersedes_id=supersedes_id)


def store_pdf(db: Session, storage: Storage, actor: Actor, data: bytes, *, association_id: int, kind: str,
              title: str, classification: str | None = None, issued_date: date | None = None,
              party_id: uuid.UUID | None = None, unit_id: int | None = None, fiscal_year_id: int | None = None,
              supersedes_id: int | None = None, action: str = "upload", source: dict | None = None,
              commit: bool = True) -> m.Document:
    """Check, classify, encrypt and store a PDF. Used for uploads and for archiving the PDFs
    the API generates itself (/generate, /owner-invoices), so both get the same treatment."""
    master_key = _master_key()
    title = _check_title(title)
    assoc = db.get(m.Association, association_id)
    if assoc is None:
        raise HTTPException(404, "Association not found")
    own = tuple(c for c in (assoc.email, assoc.phone) if c)   # letterhead details are not personal data
    try:
        pdf = analyse_pdf(data, kind, own)
    except PdfRejected as e:
        raise HTTPException(415 if "not a PDF" in str(e) else 422, str(e)) from None

    sha = hashlib.sha256(data).hexdigest()
    existing = db.scalars(select(m.Document.id).where(
        m.Document.association_id == association_id, m.Document.sha256 == sha,
        m.Document.status != "deleted")).first()
    if existing:
        raise HTTPException(409, {"message": "This file is already stored", "document_id": existing})

    final_class = _max_class(POLICY[kind].default_class, classification or "public", pdf.detected_classification)
    key = storage_key(association_id, sha)
    blob, wrapped = encrypt_document(data, master_key, key.encode())

    doc = m.Document(
        association_id=association_id, kind=kind, title=title, classification=final_class,
        status="quarantined" if pdf.active_content else "available",
        party_id=party_id, unit_id=unit_id, fiscal_year_id=fiscal_year_id, issued_date=issued_date,
        mime_type="application/pdf", size_bytes=len(data), page_count=pdf.pages, sha256=sha,
        storage_key=key, key_id=get_settings().master_key_id, wrapped_key=wrapped,
        extracted={"pdf": pdf.facts(), "personal_data_found": pdf.personal_data,
                   **({"suggested": pdf.suggested} if pdf.suggested else {}),
                   **({"generated_from": source} if source else {})},
        content_text=None if final_class == "sensitive" else (pdf.text or None),
        retention_until=retention_until(db, kind, issued_date, fiscal_year_id, association_id),
        supersedes_id=supersedes_id, uploaded_by=actor.id,
    )
    storage.put(key, blob)
    try:
        db.add(doc)
        db.flush()
        log(db, actor, action, doc.id, classification=final_class, status=doc.status)
        if commit:
            db.commit()
    except IntegrityError:
        db.rollback()
        storage.delete(key)
        raise
    if commit:
        db.refresh(doc)
    return doc


# --- list, search, retention (fixed paths before /{document_id}) -------------------------------

@router.get("", response_model=list[s.DocumentOut])
def list_documents(association_id: int, kind: str | None = None, unit_id: int | None = None,
                   party_id: uuid.UUID | None = None, status: str | None = None,
                   limit: int = Query(100, le=500), offset: int = 0,
                   actor: Actor = Depends(get_actor), db: Session = Depends(get_db)):
    """Documents the caller may see. Metadata only."""
    cond, params = readable_sql(actor)
    sql = f"SELECT d.id FROM oa.document d WHERE d.association_id = :a AND {cond}"
    params["a"] = association_id
    for col, val in (("kind", kind), ("unit_id", unit_id), ("party_id", party_id), ("status", status)):
        if val is not None:
            sql += f" AND d.{col} = :{col}"
            params[col] = val
    ids = db.execute(text(sql + " ORDER BY d.id LIMIT :limit OFFSET :offset"),
                     {**params, "limit": limit, "offset": offset}).scalars().all()
    return db.scalars(select(m.Document).where(m.Document.id.in_(ids)).order_by(m.Document.id)).all()


@router.get("/search", response_model=list[s.DocumentSearchHit])
def search(association_id: int, q: str = Query(..., min_length=2, max_length=200),
           limit: int = Query(20, le=100), actor: Actor = Depends(get_actor), db: Session = Depends(get_db)):
    """Danish full-text search over titles and document text (sensitive documents are not indexed)."""
    cond, params = readable_sql(actor)
    rows = db.execute(text(f"""
        SELECT d.id, d.title, d.kind, d.classification, d.issued_date,
               ts_rank(d.search, query) AS rank,
               CASE WHEN d.content_text IS NULL THEN NULL ELSE
                    ts_headline('danish', d.content_text, query, 'MaxFragments=2, MaxWords=18, MinWords=6')
               END AS snippet
        FROM oa.document d, websearch_to_tsquery('danish', :q) AS query
        WHERE d.association_id = :a AND d.status <> 'deleted' AND d.search @@ query AND {cond}
        ORDER BY rank DESC, d.id LIMIT :limit"""), {**params, "q": q, "a": association_id, "limit": limit})
    hits = [dict(r._mapping) for r in rows]
    # The search words are not logged: they can contain names.
    log(db, actor, "search", None, association_id=association_id, hits=[h["id"] for h in hits])
    db.commit()
    return hits


@router.get("/retention-policy", summary="How long each kind of document is kept")
def retention_policy(actor: Actor = Depends(get_actor)):
    return {k: {"years": r.years, "counted_from": r.basis or None, "default_classification": r.default_class,
                "reason": r.reason} for k, r in POLICY.items()}


@router.post("/retention/run", summary="Delete documents past their retention date")
def retention_run(actor: Actor = Depends(get_actor), db: Session = Depends(get_db),
                  storage: Storage = Depends(get_storage)):
    if not actor.is_admin():
        raise HTTPException(403, "Only the administrator can run the retention job")
    return run_retention(db, storage, actor=actor.id, role=actor.role)


# --- one document ------------------------------------------------------------------------------

@router.get("/{document_id}", response_model=s.DocumentOut)
def get_document(document_id: int, actor: Actor = Depends(get_actor), db: Session = Depends(get_db)):
    return _readable_doc(db, actor, document_id)


@router.get("/{document_id}/content", summary="Download the original PDF")
def download(document_id: int, actor: Actor = Depends(get_actor), db: Session = Depends(get_db),
             storage: Storage = Depends(get_storage)):
    doc = _readable_doc(db, actor, document_id)
    if doc.status == "deleted":
        raise HTTPException(410, "The file was deleted")
    if doc.status == "quarantined":
        raise HTTPException(423, {"message": "The PDF contains active content and is not served",
                                  "active_content": doc.extracted.get("pdf", {}).get("active_content")})
    data = _decrypt(doc, storage)
    log(db, actor, "download", doc.id)
    db.commit()
    return Response(data, media_type=doc.mime_type, headers={
        # A neutral file name: titles can contain more than they should.
        "Content-Disposition": f'attachment; filename="document-{doc.id}.pdf"',
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox", "X-Document-SHA256": doc.sha256})


@router.get("/{document_id}/text", summary="The extracted text (CPR numbers masked)")
def document_text(document_id: int, actor: Actor = Depends(get_actor), db: Session = Depends(get_db)):
    doc = _readable_doc(db, actor, document_id, with_text=True)
    if doc.status == "deleted":
        raise HTTPException(410, "The document was deleted")
    log(db, actor, "read_text", doc.id)
    db.commit()
    reason = None
    if doc.content_text is None:
        reason = ("sensitive documents are not indexed" if doc.classification == "sensitive"
                  else "no text layer (scanned PDF; OCR not run)")
    return {"id": doc.id, "text": doc.content_text, "reason": reason}


@router.patch("/{document_id}", response_model=s.DocumentOut)
def update_document(document_id: int, body: s.DocumentPatch, actor: Actor = Depends(get_actor),
                    db: Session = Depends(get_db), storage: Storage = Depends(get_storage)):
    if not actor.can_write():
        raise HTTPException(403, "Only the board and the administrator can change documents")
    doc = _readable_doc(db, actor, document_id, with_text=True)
    if doc.status == "deleted":
        raise HTTPException(410, "The document was deleted")
    changes = body.model_dump(exclude_unset=True)
    if "title" in changes:
        changes["title"] = _check_title(changes["title"])
    if ("legal_hold" in changes or "retention_until" in changes) and not actor.is_admin():
        raise HTTPException(403, "Only the administrator can change legal hold or retention")
    if "retention_until" in changes and doc.legal_hold and changes["retention_until"] is not None \
            and changes["retention_until"] < date.today():
        raise HTTPException(409, "The document is on legal hold")

    new_class = changes.get("classification", doc.classification)
    if LEVEL[new_class] < LEVEL[doc.classification]:
        if not actor.is_admin():
            raise HTTPException(403, "Only the administrator can lower a classification")
        found = doc.extracted.get("personal_data_found", {})
        if found.get("cpr") and new_class != "sensitive":
            raise HTTPException(409, "The PDF contains CPR numbers; it stays sensitive")

    before = {k: str(getattr(doc, k)) for k in changes}
    for k, v in changes.items():
        setattr(doc, k, v)
    if {"kind", "issued_date", "fiscal_year_id"} & changes.keys() and "retention_until" not in changes:
        doc.retention_until = retention_until(db, doc.kind, doc.issued_date, doc.fiscal_year_id,
                                              doc.association_id)
    if doc.classification == "sensitive":
        doc.content_text = None
    elif doc.content_text is None and doc.extracted.get("pdf", {}).get("has_text_layer"):
        # Lowered from sensitive: index the text again (CPR numbers masked).
        doc.content_text = analyse_pdf(_decrypt(doc, storage), doc.kind).text or None   # text only
    log(db, actor, "update", doc.id, before=before, after={k: str(v) for k, v in changes.items()})
    db.commit()
    db.refresh(doc)
    return doc


_LINK_TARGETS = {  # target -> (model, how to find its association id)
    "invoice": (m.Invoice, lambda db, o: o.association_id),
    "payment_receipt": (m.Payment, lambda db, o: o.association_id),
    "sale": (m.Sale, lambda db, o: db.get(m.Unit, o.unit_id).association_id),
    "improvement": (m.UnitImprovement, lambda db, o: db.get(m.Unit, o.unit_id).association_id),
    "deficit": (m.Deficit, lambda db, o: (db.get(m.Unit, o.unit_id) if o.unit_id else
                                           db.get(m.Building, o.building_id)).association_id),
    "work_order": (m.WorkOrder, lambda db, o: o.association_id),
    "owner_invoice": (m.OwnerInvoice, lambda db, o: o.association_id),
    "valuation_report": (m.ValuationReport, lambda db, o: db.get(m.Unit, o.unit_id).association_id),
}


@router.post("/{document_id}/links", status_code=204, summary="Attach the document to a record")
def link(document_id: int, body: s.DocumentLinkIn, actor: Actor = Depends(get_actor),
         db: Session = Depends(get_db)):
    if not actor.can_write():
        raise HTTPException(403, "Only the board and the administrator can link documents")
    doc = _readable_doc(db, actor, document_id)
    model, assoc_of = _LINK_TARGETS[body.target]
    obj = db.get(model, body.target_id)
    if obj is None:
        raise HTTPException(404, f"{body.target} {body.target_id} not found")
    if assoc_of(db, obj) != doc.association_id:
        raise HTTPException(409, "The document and the record belong to different associations")
    if body.target in ("invoice", "owner_invoice", "valuation_report"):
        obj.document_id = doc.id
    elif body.target == "payment_receipt":
        obj.receipt_document_id = doc.id
    else:
        join = {"sale": (m.SaleDocument, "sale_id"), "improvement": (m.ImprovementDocument, "improvement_id"),
                "deficit": (m.DeficitDocument, "deficit_id"), "work_order": (m.WorkOrderDocument, "work_order_id")}
        jm, col = join[body.target]
        if db.get(jm, (obj.id, doc.id)) is None:
            db.add(jm(**{col: obj.id, "document_id": doc.id}))
    log(db, actor, "link", doc.id, target=body.target, target_id=body.target_id)
    db.commit()


@router.get("/{document_id}/access-log", summary="Who accessed the document")
def access_log(document_id: int, actor: Actor = Depends(get_actor), db: Session = Depends(get_db)):
    if actor.role not in ("administrator", "auditor"):
        raise HTTPException(403, "Only the administrator and the auditor can read the access log")
    rows = db.scalars(select(m.DocumentAccessLog).where(m.DocumentAccessLog.document_id == document_id)
                      .order_by(m.DocumentAccessLog.at)).all()
    return [{"at": r.at, "actor": r.actor, "role": r.role, "action": r.action, "detail": r.detail} for r in rows]


# --- GDPR: access requests and erasure for one person (party) ------------------------------------

@party_router.get("", response_model=list[s.DocumentOut],
                  summary="Right of access (art. 15): every document about this person")
def subject_documents(party_id: uuid.UUID, actor: Actor = Depends(get_actor), db: Session = Depends(get_db)):
    if not actor.is_admin():
        raise HTTPException(403, "Only the administrator handles access requests")
    docs = db.scalars(select(m.Document).where(m.Document.party_id == party_id).order_by(m.Document.id)).all()
    log(db, actor, "access_request", party_id=party_id, documents=[d.id for d in docs])
    db.commit()
    return docs


@party_router.post("/erasure", summary="Right to erasure (art. 17) for this person's documents")
def erase_subject_documents(party_id: uuid.UUID, actor: Actor = Depends(get_actor),
                            db: Session = Depends(get_db), storage: Storage = Depends(get_storage)):
    """Deletes what can be deleted now. Documents the association must keep (accounting material
    within its retention period, legal hold) are restricted instead: only the administrator and
    auditor can read them, and the retention job deletes them when their period ends.
    Governance and building records are restricted and listed for the board to decide."""
    if not actor.is_admin():
        raise HTTPException(403, "Only the administrator handles erasure requests")
    if db.get(m.Party, party_id) is None:
        raise HTTPException(404, "Party not found")
    today, now = date.today(), datetime.now(timezone.utc)
    result: dict[str, list] = {"deleted": [], "restricted_until_retention": [], "needs_board_decision": []}
    docs = db.scalars(select(m.Document).where(m.Document.party_id == party_id,
                                               m.Document.status != "deleted")).all()
    for doc in docs:
        must_keep = doc.legal_hold or (doc.retention_until is not None and doc.retention_until >= today)
        if not must_keep and (doc.kind in ERASE_ON_REQUEST or doc.retention_until is not None):
            delete_document_content(db, storage, doc)
            result["deleted"].append(doc.id)
        else:
            doc.erasure_requested_at = doc.erasure_requested_at or now
            if must_keep:
                result["restricted_until_retention"].append(
                    {"id": doc.id, "until": None if doc.legal_hold else doc.retention_until.isoformat(),
                     "reason": "legal hold" if doc.legal_hold else POLICY[doc.kind].reason})
            else:
                result["needs_board_decision"].append({"id": doc.id, "kind": doc.kind})
    log(db, actor, "erasure", party_id=party_id, **result)
    db.commit()
    return result


# --- archiving generated documents ------------------------------------------------------------
#
# /generate and /owner-invoices render PDFs on request and keep nothing. A PDF that is sent to an
# owner is a record (an invoice is accounting material), so archive the exact file that was sent:
# it is then checked, classified, encrypted and kept for its retention period like an upload.

archive_router = APIRouter(tags=["documents"])

# pyabf render kind -> default document kind
GENERATED_KIND = {"invoice": "owner_invoice", "agenda": "agenda", "minutes": "minutes",
                  "sales_notice": "sales_notice", "notice": "notice"}


def _render_pdf(kind: str, data: dict, style: dict) -> bytes:
    try:
        content, _ = rendering.render(kind, data, style, "pdf")
    except rendering.RenderingUnavailable as exc:
        raise HTTPException(501, str(exc)) from None
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, f"Cannot render: {exc}") from None
    except RuntimeError as exc:          # no PDF backend
        raise HTTPException(501, str(exc)) from None
    return content


def _sole_owner(db: Session, unit_id: int, on: date) -> uuid.UUID | None:
    """The owner on that date, if there is exactly one (the document's data subject)."""
    owners = db.scalars(select(m.Ownership.party_id).where(
        m.Ownership.unit_id == unit_id, m.Ownership.valid_from <= on,
        (m.Ownership.valid_to.is_(None)) | (m.Ownership.valid_to > on))).all()
    return owners[0] if len(set(owners)) == 1 else None


@archive_router.post("/owner-invoices/{invoice_id}/archive", response_model=s.DocumentOut, status_code=201,
                     summary="Render the issued invoice as PDF and keep it in the encrypted store")
def archive_owner_invoice(invoice_id: int, actor: Actor = Depends(get_actor), db: Session = Depends(get_db),
                          storage: Storage = Depends(get_storage),
                          who: b.Identities = Depends(get_identities)):
    if not actor.can_write():
        raise HTTPException(403, "Only the board and the administrator can archive documents")
    inv = db.get(m.OwnerInvoice, invoice_id)
    if inv is None:
        raise HTTPException(404, "Owner invoice not found")
    if inv.document_id is not None:
        raise HTTPException(409, {"message": "The invoice is already archived", "document_id": inv.document_id})
    if not inv.charges:
        raise HTTPException(409, "The invoice has no charges (cancelled?)")
    try:
        draft = b.stored_owner_invoice(db, who, invoice_id)
    except b.BuildError as exc:
        raise HTTPException(exc.status, exc.message) from None
    pdf = _render_pdf(draft.kind, draft.data, draft.style)
    doc = store_pdf(db, storage, actor, pdf, association_id=inv.association_id, kind="owner_invoice",
                    title=f"Faktura {inv.invoice_no}", issued_date=inv.issue_date, unit_id=inv.unit_id,
                    party_id=_sole_owner(db, inv.unit_id, inv.issue_date), action="archive",
                    source={"owner_invoice_id": inv.id}, commit=False)
    inv.document_id = doc.id
    db.commit()
    db.refresh(doc)
    return doc


@archive_router.post("/documents/generated", response_model=s.DocumentOut, status_code=201,
                     summary="Render a generated document (as /generate/render) and keep the PDF")
def archive_generated(body: s.GeneratedDocumentIn, actor: Actor = Depends(get_actor),
                      db: Session = Depends(get_db), storage: Storage = Depends(get_storage)):
    """Send the data you rendered (from a /generate/.../prefill draft, edited as needed).
    The PDF is rendered once more from that data, so what is kept is what was sent."""
    if not actor.can_write():
        raise HTTPException(403, "Only the board and the administrator can archive documents")
    try:
        style = rendering.deep_merge(b.house_style(db, body.association_id), body.style)
    except b.BuildError as exc:
        raise HTTPException(exc.status, exc.message) from None
    pdf = _render_pdf(body.render_kind, body.data, style)
    return store_pdf(db, storage, actor, pdf, association_id=body.association_id,
                     kind=body.kind or GENERATED_KIND[body.render_kind], title=body.title,
                     classification=body.classification, issued_date=body.issued_date,
                     party_id=body.party_id, unit_id=body.unit_id, fiscal_year_id=body.fiscal_year_id,
                     action="archive", source={"render_kind": body.render_kind})


routers = [router, party_router, archive_router]
