"""Document upload, download, search and the GDPR controls, end to end."""

import hashlib
import io
from pathlib import Path

import pytest
from conftest import actor
from pdfgen import make_pdf

BOARD, AUDITOR = actor("board"), actor("auditor")


def ok(resp, status=200):
    assert resp.status_code == status, resp.text
    return resp.json() if resp.content else None


@pytest.fixture(scope="module")
def env(client):
    a = ok(client.post("/associations", json={"name": "E/F Documents"}), 201)
    other = ok(client.post("/associations", json={"name": "E/F Other"}), 201)
    b = ok(client.post("/buildings", json={"association_id": a["id"], "name": "B"}), 201)
    t = ok(client.post("/unit-types", json={"association_id": a["id"], "code": "2V", "name": "2-room"}), 201)
    u = ok(client.post("/units", json={"association_id": a["id"], "building_id": b["id"], "unit_type_id": t["id"],
                                       "unit_no": "1A", "area_m2": "60", "allocation_numerator": "60"}), 201)
    fy = ok(client.post("/fiscal-years", json={"association_id": a["id"], "label": "2026",
                                                "start_date": "2026-01-01", "end_date": "2026-12-31"}), 201)
    owner = ok(client.post("/parties", json={}), 201)
    other_owner = ok(client.post("/parties", json={}), 201)
    return {"a": a["id"], "other": other["id"], "b": b["id"], "u": u["id"], "fy": fy["id"],
            "owner": owner["id"], "other_owner": other_owner["id"]}


def stored_files(storage_dir: Path) -> list[Path]:
    return [p for p in storage_dir.rglob("*") if p.is_file()]


def test_upload_encrypts_extracts_and_round_trips(client, env, upload, storage_dir):
    lines = ["Faktura nr. 2026-117", "CVR-nr. 12 34 56 78", "Dato: 15.01.2026",
             "Ejendomsforsikring 2026", "I alt at betale 80.000,00"]
    original = make_pdf(lines)
    doc = ok(upload(env["a"], "invoice", "Insurance 2026", [], data=original, issued_date="2026-01-15"), 201)

    assert doc["classification"] == "internal" and doc["status"] == "available"
    assert doc["sha256"] == hashlib.sha256(original).hexdigest()
    assert doc["page_count"] == 1 and doc["extracted"]["pdf"]["has_text_layer"]
    assert doc["extracted"]["suggested"] == {"cvr": ["12345678"], "invoice_no": "2026-117",
                                             "dates": ["2026-01-15"], "total": "80000.00"}
    assert doc["retention_until"] == "2031-12-31"          # end of fiscal year 2026 + 5 years
    assert "storage_key" not in doc and "wrapped_key" not in doc

    # At rest: the object is named by hash only and is not readable.
    blob = (storage_dir / f"assoc/{env['a']}/{doc['sha256']}").read_bytes()
    assert not blob.startswith(b"%PDF") and b"Ejendomsforsikring" not in blob and blob != original

    r = client.get(f"/documents/{doc['id']}/content")
    assert r.status_code == 200 and r.content == original
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"] == f'attachment; filename="document-{doc["id"]}.pdf"'
    assert r.headers["cache-control"] == "no-store"

    actions = [e["action"] for e in ok(client.get(f"/documents/{doc['id']}/access-log"))]
    assert actions == ["upload", "download"]


def test_rejects_bad_files(env, upload):
    assert upload(env["a"], "other", "Not a pdf", [], data=b"hello world").status_code == 415
    assert upload(env["a"], "other", "Broken", [], data=b"%PDF-1.4\ngarbage").status_code == 422

    from pypdf import PdfReader, PdfWriter

    w = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf(["secret"]))))
    w.encrypt(user_password="pw", owner_password="owner")
    buf = io.BytesIO()
    w.write(buf)
    r = upload(env["a"], "other", "Protected", [], data=buf.getvalue())
    assert r.status_code == 422 and "password" in r.json()["detail"]


def test_duplicate_upload_points_to_existing(env, upload):
    first = ok(upload(env["a"], "quote", "Roof quote", ["Tilbud tag 120.000,00"]), 201)
    r = upload(env["a"], "quote", "Roof quote again", ["Tilbud tag 120.000,00"])
    assert r.status_code == 409 and r.json()["detail"]["document_id"] == first["id"]


def test_personal_data_in_title_rejected(env, upload):
    r = upload(env["a"], "other", "Letter to jens@example.dk", ["x"])
    assert r.status_code == 422


def test_cpr_makes_document_sensitive_and_unindexed(client, env, upload):
    doc = ok(upload(env["a"], "sales_statement", "Sales statement 1A", ["Kober CPR 010180-1234",
                                                                        "Kobesum 3.400.000,00"],
                    party_id=env["owner"], unit_id=env["u"]), 201)
    assert doc["classification"] == "sensitive"
    assert doc["extracted"]["personal_data_found"] == {"cpr": 1}
    assert "010180" not in str(doc)
    assert ok(client.get(f"/documents/{doc['id']}/text"))["text"] is None

    # Sensitive: not for the board, readable by the auditor. Refusals are logged.
    assert client.get(f"/documents/{doc['id']}", headers=BOARD).status_code == 404
    assert client.get(f"/documents/{doc['id']}/content", headers=AUDITOR).status_code == 200
    log = ok(client.get(f"/documents/{doc['id']}/access-log", headers=AUDITOR))
    assert [e["action"] for e in log] == ["upload", "read_text", "denied", "download"]

    # It stays sensitive: CPR numbers were found.
    r = client.patch(f"/documents/{doc['id']}", json={"classification": "personal"})
    assert r.status_code == 409


def test_email_makes_document_personal_and_masks_nothing_else(client, env, upload):
    doc = ok(upload(env["a"], "minutes", "Board meeting March", ["Referat", "Kontakt: formand@example.dk"]), 201)
    assert doc["classification"] == "personal"
    assert doc["extracted"]["personal_data_found"] == {"email": 1}
    assert "formand@example.dk" in ok(client.get(f"/documents/{doc['id']}/text"))["text"]


def test_active_content_is_quarantined(client, env, upload):
    doc = ok(upload(env["a"], "other", "Brochure", ["hello"], javascript="app.alert(1)"), 201)
    assert doc["status"] == "quarantined"
    assert "JavaScript" in doc["extracted"]["pdf"]["active_content"]
    assert client.get(f"/documents/{doc['id']}/content").status_code == 423


def test_owner_sees_only_own_documents(client, env, upload):
    mine = ok(upload(env["a"], "photo", "Bathroom before renovation", ["foto badevaerelse"],
                     party_id=env["owner"]), 201)
    theirs = ok(upload(env["a"], "photo", "Balcony", ["foto altan"], party_id=env["other_owner"]), 201)
    bylaws = ok(upload(env["a"], "bylaws", "Vedtaegter 2024", ["Vedtaegter for ejerforeningen"]), 201)
    me = actor("owner", party=env["owner"])
    assert client.get(f"/documents/{mine['id']}/content", headers=me).status_code == 200
    assert client.get(f"/documents/{theirs['id']}/content", headers=me).status_code == 404
    seen = {d["id"] for d in ok(client.get(f"/documents?association_id={env['a']}", headers=me))}
    assert mine["id"] in seen and bylaws["id"] in seen and theirs["id"] not in seen
    assert all(d["classification"] == "public" or d["party_id"] == env["owner"]
               for d in ok(client.get(f"/documents?association_id={env['a']}", headers=me)))
    # Owners cannot upload.
    assert upload(env["a"], "other", "x", ["y"], headers=me).status_code == 403


def test_danish_full_text_search(client, env, upload):
    report = ok(upload(env["a"], "inspection_report", "Inspection riser pipes",
                       ["Faldstammen i badevaerelset er utaet og skal udskiftes."]), 201)
    hits = ok(client.get(f"/documents/search?association_id={env['a']}&q=faldstamme", headers=BOARD))
    assert [h["id"] for h in hits] == [report["id"]]
    assert "Faldstammen" in hits[0]["snippet"]
    # Sensitive documents are never in results; the search words are not logged.
    assert ok(client.get(f"/documents/search?association_id={env['a']}&q=kobesum")) == []


def test_tampered_file_is_refused(client, env, upload, storage_dir):
    doc = ok(upload(env["a"], "receipt", "Receipt plumber", ["Kvittering 2.500,00"]), 201)
    path = storage_dir / f"assoc/{env['a']}/{doc['sha256']}"
    data = bytearray(path.read_bytes())
    data[-1] ^= 1
    path.write_bytes(bytes(data))
    r = client.get(f"/documents/{doc['id']}/content")
    assert r.status_code == 500 and "integrity" in r.json()["detail"]


def test_classification_changes(client, env, upload):
    doc = ok(upload(env["a"], "condition_report", "Condition report 2026", ["Tag og facade i god stand"]), 201)
    assert ok(client.patch(f"/documents/{doc['id']}", json={"classification": "sensitive"},
                           headers=BOARD))["classification"] == "sensitive"
    assert ok(client.get(f"/documents/{doc['id']}/text"))["text"] is None
    # Only the administrator lowers it; the text is indexed again.
    assert client.patch(f"/documents/{doc['id']}", json={"classification": "internal"},
                        headers=AUDITOR).status_code == 403
    ok(client.patch(f"/documents/{doc['id']}", json={"classification": "internal"}))
    assert "facade" in ok(client.get(f"/documents/{doc['id']}/text"))["text"]
    assert client.patch(f"/documents/{doc['id']}", json={"legal_hold": True}, headers=BOARD).status_code == 403


def test_links(client, env, upload):
    doc = ok(upload(env["a"], "inspection_report", "Moisture survey 1A", ["Fugt i badevaerelse"]), 201)
    deficit = ok(client.post("/deficits", json={"unit_id": env["u"], "component": "bathroom",
                                                "title": "Moisture"}), 201)
    ok(client.post(f"/documents/{doc['id']}/links", json={"target": "deficit", "target_id": deficit["id"]}), 204)
    ok(client.post(f"/documents/{doc['id']}/links", json={"target": "deficit", "target_id": deficit["id"]}), 204)
    wo = ok(client.post("/work-orders", json={"association_id": env["other"], "ref": "WO-2026-900",
                                              "type": "repair", "title": "x"}), 201)
    r = client.post(f"/documents/{doc['id']}/links", json={"target": "work_order", "target_id": wo["id"]})
    assert r.status_code == 409


def test_erasure_request(client, env, upload, storage_dir):
    person = ok(client.post("/parties", json={}), 201)["id"]
    photo = ok(upload(env["a"], "photo", "Water damage hallway", ["foto 1"], party_id=person), 201)
    statement = ok(upload(env["a"], "sales_statement", "Sales statement 2B", ["Kobesum 2.100.000,00"],
                          party_id=person, issued_date="2026-03-01"), 201)
    minutes = ok(upload(env["a"], "minutes", "Extraordinary meeting", ["Referat ekstraordinaer"],
                        party_id=person), 201)

    found = ok(client.get(f"/parties/{person}/documents"))
    assert {d["id"] for d in found} == {photo["id"], statement["id"], minutes["id"]}
    assert client.post(f"/parties/{person}/documents/erasure", headers=BOARD).status_code == 403

    res = ok(client.post(f"/parties/{person}/documents/erasure"))
    assert res["deleted"] == [photo["id"]]
    assert [d["id"] for d in res["restricted_until_retention"]] == [statement["id"]]
    assert res["restricted_until_retention"][0]["until"] == "2031-12-31"
    assert res["needs_board_decision"] == [{"id": minutes["id"], "kind": "minutes"}]

    # Deleted: file gone, metadata kept as a record without content.
    gone = ok(client.get(f"/documents/{photo['id']}"))
    assert gone["status"] == "deleted" and gone["extracted"] == {}
    assert not (storage_dir / f"assoc/{env['a']}/{photo['sha256']}").exists()
    assert client.get(f"/documents/{photo['id']}/content").status_code == 410
    # Restricted: the board can no longer read it, the administrator still can.
    assert client.get(f"/documents/{statement['id']}", headers=BOARD).status_code == 404
    assert client.get(f"/documents/{statement['id']}/content").status_code == 200


def test_retention_job_respects_legal_hold(client, env, upload, storage_dir):
    old = ok(upload(env["a"], "receipt", "Old receipt", ["Kvittering 2019"], issued_date="2019-05-01"), 201)
    held = ok(upload(env["a"], "receipt", "Disputed receipt", ["Kvittering tvist"], issued_date="2019-06-01"), 201)
    assert old["retention_until"] == "2024-12-31"           # calendar year (no fiscal year 2019 on record)
    ok(client.patch(f"/documents/{held['id']}", json={"legal_hold": True}))
    assert client.post("/documents/retention/run", headers=BOARD).status_code == 403

    res = ok(client.post("/documents/retention/run"))
    assert old["id"] in res["deleted"] and held["id"] not in res["deleted"]
    assert ok(client.get(f"/documents/{old['id']}"))["status"] == "deleted"
    assert not (storage_dir / f"assoc/{env['a']}/{old['sha256']}").exists()
    assert ok(client.get(f"/documents/{held['id']}"))["status"] == "available"
    assert ok(client.get(f"/documents/{old['id']}/access-log"))[-1]["action"] == "retention_delete"


def test_caller_identity_is_required(client, env):
    assert client.get(f"/documents?association_id={env['a']}", headers={"X-Actor-Id": "", "X-Actor-Role": ""}
                      ).status_code == 401
    assert client.get(f"/documents?association_id={env['a']}",
                      headers={"X-Actor-Id": "jens@example.dk", "X-Actor-Role": "board"}).status_code == 401
    assert client.get(f"/documents?association_id={env['a']}",
                      headers={"X-Actor-Id": "u1", "X-Actor-Role": "owner"}).status_code == 401
    assert "retention" not in str(ok(client.get("/documents/retention-policy"))["bylaws"]["years"])
