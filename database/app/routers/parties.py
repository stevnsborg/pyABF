"""Pseudonymous parties, ownership, and the separate identity store (GDPR)."""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from .. import models as m
from .. import schemas as s
from ..crud import _get_or_404, crud_router
from ..db import get_db, get_pii_db

parties = crud_router(m.Party, s.PartyIn, s.PartyOut, "/parties", "parties",
                      filters=("kind",), delete=False, id_type=uuid.UUID)
ownerships = crud_router(m.Ownership, s.OwnershipIn, s.OwnershipOut, "/ownerships", "parties",
                         filters=("unit_id", "party_id"))

# The identity endpoints use the PII connection (a role that may read pii.*).
# The main application role has no grant on that schema.
identity = APIRouter(prefix="/parties/{party_id}/identity", tags=["identity (PII)"])


@identity.get("", response_model=s.PartyIdentityOut)
def get_identity(party_id: uuid.UUID, db: Session = Depends(get_pii_db)):
    return _get_or_404(db, m.PartyIdentity, party_id)


@identity.put("", response_model=s.PartyIdentityOut)
def put_identity(party_id: uuid.UUID, body: s.PartyIdentityIn, db: Session = Depends(get_pii_db)):
    party = _get_or_404(db, m.Party, party_id)
    if party.erased_at is not None:
        raise HTTPException(409, "Party has been erased; create a new party instead")
    obj = db.get(m.PartyIdentity, party_id) or m.PartyIdentity(party_id=party_id)
    for k, v in body.model_dump().items():
        setattr(obj, k, v)
    obj.updated_at = func.now()
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


@identity.delete("", status_code=204)
def erase_identity(party_id: uuid.UUID, db: Session = Depends(get_pii_db)):
    """Right to erasure: delete the only link to the person. Ownership, sales and
    payments keep the party UUID, which can no longer be tied to anyone."""
    party = _get_or_404(db, m.Party, party_id)
    if (ident := db.get(m.PartyIdentity, party_id)) is not None:
        db.delete(ident)
    party.erased_at = func.now()
    db.commit()


routers = [parties, ownerships, identity]
