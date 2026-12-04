"""Who is calling, and what they may do with documents.

AUTHENTICATION IS NOT IMPLEMENTED YET. Until it is, the caller is read from three headers,
and only when ACTOR_HEADERS_TRUSTED=1 (development and tests, or behind a gateway that
authenticates users and sets the headers itself):

    X-Actor-Id     pseudonymous user id (letters, digits, . _ : -). Never a name or e-mail:
                   it is written to the access log.
    X-Actor-Role   administrator | board | auditor | owner
    X-Actor-Party  for owners: their party UUID (an owner sees documents about themselves)

Replace `get_actor` with real authentication (e.g. OpenID Connect) before production.

Access rules (need to know, GDPR art. 5(1)(c) and 32):

    classification   administrator  board  auditor  owner
    public                 yes        yes     yes     yes
    internal               yes        yes     yes     -
    personal               yes        yes     yes     own documents only
    sensitive              yes        -       yes     own documents only

A document with a pending erasure request is restricted (art. 18): only the administrator
and the auditor can read it until it is deleted.
"""

import re
import uuid
from dataclasses import dataclass

from fastapi import Header, HTTPException

from .config import get_settings

ROLES = ("administrator", "board", "auditor", "owner")
READERS = {
    "public": {"administrator", "board", "auditor", "owner"},
    "internal": {"administrator", "board", "auditor"},
    "personal": {"administrator", "board", "auditor"},
    "sensitive": {"administrator", "auditor"},
}
LEVEL = {"public": 0, "internal": 1, "personal": 2, "sensitive": 3}
_ACTOR_ID = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


@dataclass(frozen=True)
class Actor:
    id: str
    role: str
    party_id: uuid.UUID | None = None

    def can_write(self) -> bool:
        return self.role in ("administrator", "board")

    def is_admin(self) -> bool:
        return self.role == "administrator"


def get_actor(x_actor_id: str | None = Header(None), x_actor_role: str | None = Header(None),
              x_actor_party: uuid.UUID | None = Header(None)) -> Actor:
    if not get_settings().actor_headers_trusted:
        raise HTTPException(501, "Authentication is not configured. Set ACTOR_HEADERS_TRUSTED=1 only "
                                 "for development or behind an authenticating gateway.")
    if not x_actor_id or not _ACTOR_ID.match(x_actor_id):
        raise HTTPException(401, "X-Actor-Id is missing or not a pseudonymous id (no names or e-mails)")
    if x_actor_role not in ROLES:
        raise HTTPException(401, f"X-Actor-Role must be one of {', '.join(ROLES)}")
    if x_actor_role == "owner" and x_actor_party is None:
        raise HTTPException(401, "Owners must send X-Actor-Party")
    return Actor(x_actor_id, x_actor_role, x_actor_party)


def can_read(actor: Actor, doc) -> bool:
    if doc.erasure_requested_at is not None:
        return actor.role in ("administrator", "auditor")
    if actor.role == "owner" and doc.party_id is not None and doc.party_id == actor.party_id \
            and doc.classification != "public":
        return True
    return actor.role in READERS[doc.classification]


def readable_sql(actor: Actor) -> tuple[str, dict]:
    """The same rules as can_read, as a SQL condition on alias `d`."""
    classes = [c for c, roles in READERS.items() if actor.role in roles]
    cond = "(d.erasure_requested_at IS NULL AND (d.classification = ANY(:classes)"
    params: dict = {"classes": classes}
    if actor.role == "owner":
        cond += " OR d.party_id = :own_party"
        params["own_party"] = actor.party_id
    cond += "))"
    if actor.role in ("administrator", "auditor"):
        cond = f"({cond} OR d.erasure_requested_at IS NOT NULL)"
    return cond, params
