"""Generated documents (PR #7: /generate, /owner-invoices) kept in the encrypted document store,
the document kinds added there, and links to owner invoices and valuation reports."""

from pathlib import Path

import psycopg
import pytest
from conftest import ADMIN_URL, ROOT, _url_for, actor
from pdfgen import make_pdf

pytest.importorskip("pyabf.documents")

BOARD, OWNER_ROLE = actor("board"), "owner"


def ok(resp, status=200):
    assert resp.status_code == status, resp.text
    return resp.json() if resp.content else None


@pytest.fixture(scope="module")
def town(client):
    a = ok(client.post("/associations", json={
        "name": "E/F Arkivet", "cvr": "55667788", "address": "Arkivvej 2, 8000 Aarhus C",
        "bank_reg": "4321", "bank_account": "0087654321",
        "email": "bestyrelsen@arkivet.dk", "phone": "86 12 34 56"}), 201)
    aid = a["id"]
    b = ok(client.post("/buildings", json={"association_id": aid, "name": "A"}), 201)
    t = ok(client.post("/unit-types", json={"association_id": aid, "code": "2V", "name": "2 værelser"}), 201)
    u = ok(client.post("/units", json={"association_id": aid, "building_id": b["id"], "unit_type_id": t["id"],
                                       "unit_no": "1A", "address": "Arkivvej 2, st. tv.", "area_m2": "60",
                                       "allocation_numerator": "60"}), 201)
    owner = ok(client.post("/parties", json={}), 201)["id"]
    ok(client.put(f"/parties/{owner}/identity", json={"full_name": "Grethe Arkiv",
                                                      "postal_address": "Arkivvej 2, st. tv.\n8000 Aarhus C",
                                                      "email": "grethe@example.dk"}))
    ok(client.post("/ownerships", json={"unit_id": u["id"], "party_id": owner, "valid_from": "2019-01-01"}), 201)
    fy = ok(client.post("/fiscal-years", json={"association_id": aid, "label": "2026",
                                               "start_date": "2026-01-01", "end_date": "2026-12-31"}), 201)
    acc = ok(client.post("/accounts", json={"association_id": aid, "number": "1010", "name": "Fællesudgifter",
                                            "kind": "income"}), 201)
    ok(client.post("/charges/generate", json={
        "association_id": aid, "fiscal_year_id": fy["id"], "account_id": acc["id"],
        "kind": "common_charge", "annual_amount": "24000.00", "instalments": 4}), 201)
    inv = ok(client.post("/owner-invoices/issue", json={"unit_id": u["id"], "issue_date": "2026-03-15"}), 201)
    return {"aid": aid, "u": u["id"], "owner": owner, "fy": fy["id"], "inv": inv}


def test_archive_owner_invoice(client, town, storage_dir):
    inv = town["inv"]
    doc = ok(client.post(f"/owner-invoices/{inv['id']}/archive"), 201)
    assert doc["kind"] == "owner_invoice" and doc["status"] == "available"
    assert doc["title"] == f"Faktura {inv['invoice_no']}"                    # no name in the title
    assert doc["classification"] == "personal"                              # it names the owner
    assert doc["party_id"] == town["owner"] and doc["unit_id"] == town["u"]
    assert doc["retention_until"] == "2031-12-31"                            # 5 years after FY 2026
    assert doc["extracted"]["generated_from"] == {"owner_invoice_id": inv["id"]}
    assert ok(client.get(f"/owner-invoices/{inv['id']}"))["document_id"] == doc["id"]

    # The PDF is stored encrypted: the owner's name is not readable in the stored object.
    stored = [p.read_bytes() for p in Path(storage_dir).rglob("*") if p.is_file()]
    assert stored and not any(b"Grethe" in blob or b"%PDF" in blob for blob in stored)

    # Download gives the rendered PDF; the text is searchable for the board.
    pdf = client.get(f"/documents/{doc['id']}/content", headers=BOARD)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    text = client.get(f"/documents/{doc['id']}/text", headers=BOARD).json()["text"]
    assert inv["invoice_no"] in text and "Grethe Arkiv" in text

    # The owner it is about can open it; another owner cannot (and is not told it exists).
    mine = actor(OWNER_ROLE, town["owner"])
    assert client.get(f"/documents/{doc['id']}/content", headers=mine).status_code == 200
    stranger = ok(client.post("/parties", json={}), 201)["id"]
    assert client.get(f"/documents/{doc['id']}", headers=actor(OWNER_ROLE, stranger)).status_code == 404

    # Archived once; the access log records the archive.
    assert client.post(f"/owner-invoices/{inv['id']}/archive").status_code == 409
    log = ok(client.get(f"/documents/{doc['id']}/access-log"))
    assert [e["action"] for e in log][:1] == ["archive"]

    # Owners and the subject access request see it.
    assert doc["id"] in [d["id"] for d in ok(client.get(f"/parties/{town['owner']}/documents"))]
    # Only the board and the administrator can archive.
    assert client.post(f"/owner-invoices/{inv['id']}/archive", headers=mine).status_code == 403


def test_archive_generated_notice_and_reminder(client, town):
    data = {"title": "Varsling om vandafbrydelse",
            "body": "Vandet lukkes tirsdag kl. 9-12 på grund af arbejde på faldstammen."}
    notice = ok(client.post("/documents/generated", json={
        "association_id": town["aid"], "render_kind": "notice", "data": data,
        "title": "Varsel vandafbrydelse maj 2026", "issued_date": "2026-05-02"}), 201)
    # The letterhead carries the association's own e-mail and phone: that is not personal data.
    assert notice["kind"] == "notice" and notice["classification"] == "internal"
    assert notice["extracted"]["personal_data_found"] == {}
    assert notice["retention_until"] is None                                 # governance record
    hits = ok(client.get(f"/documents/search?association_id={town['aid']}&q=faldstamme"))
    assert notice["id"] in [h["id"] for h in hits]                          # Danish stemming

    # A rendered document whose kind is chosen explicitly, about one person.
    reminder = ok(client.post("/documents/generated", json={
        "association_id": town["aid"], "render_kind": "notice", "kind": "payment_reminder",
        "data": {**data, "title": "Rykker", "body": "Betal venligst restancen."},
        "title": "Rykker 1A", "party_id": town["owner"], "unit_id": town["u"], "issued_date": "2026-05-10"}),
        201)
    assert reminder["kind"] == "payment_reminder" and reminder["classification"] == "personal"
    assert reminder["retention_until"] == "2031-12-31"

    # Names, e-mails and phone numbers are refused in titles; unknown associations are 404.
    bad = {"association_id": town["aid"], "render_kind": "notice", "data": data}
    assert client.post("/documents/generated", json={**bad, "title": "Rykker til grethe@example.dk"}
                       ).status_code == 422
    assert client.post("/documents/generated", json={**bad, "association_id": 999999, "title": "x"}
                       ).status_code == 404
    assert client.post("/documents/generated", json={**bad, "title": "x", "data": {"colour": "red"}}
                       ).status_code == 422


def test_new_kinds_and_links(client, town, upload):
    # Kinds from PR #7 and this PR can be uploaded; the old 'valuation' is now 'valuation_report'.
    report = ok(client.post("/valuation-reports", json={"unit_id": town["u"], "report_date": "2026-04-01",
                                                        "items": []}), 201)
    vdoc = ok(upload(town["aid"], "valuation_report", "Vurderingsrapport 1A",
                     ["Vurderingsrapport", "Fradrag: revne i flisegulv 8.000,00"], unit_id=town["u"]), 201)
    assert vdoc["classification"] == "personal" and vdoc["retention_until"] is None
    ok(client.post(f"/documents/{vdoc['id']}/links", json={"target": "valuation_report",
                                                           "target_id": report["id"]}), 204)
    assert ok(client.get(f"/valuation-reports/{report['id']}"))["document_id"] == vdoc["id"]

    for kind in ("agenda", "minutes", "letter", "sales_notice", "energy_label", "bylaws"):
        d = ok(upload(town["aid"], kind, f"Test {kind}", [f"Dokument {kind} {town['aid']}"]), 201)
        assert d["kind"] == kind
    r = client.post("/documents", data={"association_id": town["aid"], "kind": "valuation", "title": "x"},
                    files={"file": ("x.pdf", make_pdf(["x"]), "application/pdf")})
    assert r.status_code == 422

    # A signed copy of an owner invoice can be linked by hand too.
    inv2 = ok(client.post("/owner-invoices/issue", json={"unit_id": town["u"], "issue_date": "2026-09-15"}), 201)
    signed = ok(upload(town["aid"], "owner_invoice", "Faktura underskrevet", ["Faktura kopi", "2026-09"],
                    party_id=town["owner"]), 201)
    ok(client.post(f"/documents/{signed['id']}/links", json={"target": "owner_invoice",
                                                             "target_id": inv2["id"]}), 204)
    assert ok(client.get(f"/owner-invoices/{inv2['id']}"))["document_id"] == signed["id"]

    # Records of another association cannot be linked.
    other = ok(client.post("/associations", json={"name": "E/F Fremmed"}), 201)
    foreign = ok(upload(other["id"], "valuation_report", "Fremmed rapport", ["fremmed", "rapport"]), 201)
    assert client.post(f"/documents/{foreign['id']}/links", json={
        "target": "valuation_report", "target_id": report["id"]}).status_code == 409


def test_migration_upgrades_a_pr7_database():
    """schema.sql + 0002 + 0003 (main before this PR) -> 0004: refuses old-style rows, upgrades
    an empty table, and can run twice."""
    name = "oa_test_upgrade"
    try:
        admin = psycopg.connect(ADMIN_URL, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as e:
        pytest.skip(f"PostgreSQL not reachable ({e.__class__.__name__})")
    with admin:
        admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {name}")
    mig = ROOT / "db" / "migrations"
    try:
        with psycopg.connect(_url_for(name), autocommit=True) as conn:
            conn.execute((ROOT / "db" / "schema.sql").read_text())
            conn.execute((mig / "0002_documents.sql").read_text())
            conn.execute((mig / "0003_vat_and_valuation.sql").read_text())
            conn.execute("INSERT INTO oa.association (name) VALUES ('x')")
            conn.execute("INSERT INTO oa.document (association_id, kind, title, storage_uri) "
                         "VALUES (1, 'minutes', 'old', 's3://bucket/old.pdf')")
            with pytest.raises(psycopg.errors.RaiseException, match="stored the old way"):
                conn.execute((mig / "0004_document_storage.sql").read_text())
            conn.execute("ROLLBACK")
            conn.execute("DELETE FROM oa.document")
            conn.execute((mig / "0004_document_storage.sql").read_text())
            conn.execute((mig / "0004_document_storage.sql").read_text())     # idempotent
            cols = {r[0] for r in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'oa' AND table_name = 'document'")}
            assert "storage_uri" not in cols and {"wrapped_key", "search", "classification"} <= cols
            fks = {r[0] for r in conn.execute(
                "SELECT conrelid::regclass::text FROM pg_constraint "
                "WHERE contype = 'f' AND confrelid = 'oa.document'::regclass")}
            assert {"oa.owner_invoice", "oa.valuation_report", "oa.work_order_document",
                    "oa.document_access_log"} <= fks
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def test_generated_documents_name_people_only_for_the_board(client, town):
    url = f"/owner-invoices/{town['inv']['id']}/draft"
    board = ok(client.get(url, headers=BOARD))
    assert board["data"]["recipient"]["name"] == "Grethe Arkiv"
    for role in ("owner", "auditor"):
        d = ok(client.get(url, headers=actor(role, town["owner"] if role == "owner" else None)))
        assert "Grethe" not in str(d["data"]) and d["data"]["recipient"]["name"].startswith("[[")
