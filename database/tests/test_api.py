"""End-to-end walk through the main flows against PostgreSQL."""

from decimal import Decimal

import pytest


def ok(resp, status=200):
    assert resp.status_code == status, resp.text
    return resp.json() if resp.content else None


@pytest.fixture(scope="module")
def seed(client):
    a = ok(client.post("/associations", json={"name": "E/F Example", "cvr": "12345678"}), 201)
    b = ok(client.post("/buildings", json={"association_id": a["id"], "name": "Main", "bfe_number": 6018310}), 201)
    t2 = ok(client.post("/unit-types", json={"association_id": a["id"], "code": "2V", "name": "2-room",
                                              "rooms": 2, "typical_area_m2": "62"}), 201)
    t3 = ok(client.post("/unit-types", json={"association_id": a["id"], "code": "3V", "name": "3-room",
                                              "rooms": 3, "typical_area_m2": "85"}), 201)
    units = []
    for no, t, area in [("1A", t2, 62), ("1B", t3, 85), ("2A", t2, 62), ("2B", t3, 85)]:
        units.append(ok(client.post("/units", json={
            "association_id": a["id"], "building_id": b["id"], "unit_type_id": t["id"],
            "unit_no": no, "area_m2": str(area), "allocation_numerator": str(area)}), 201))
    fy = ok(client.post("/fiscal-years", json={"association_id": a["id"], "label": "2026",
                                                "start_date": "2026-01-01", "end_date": "2026-12-31"}), 201)
    acc = {}
    for number, name, kind in [("1010", "Fællesudgifter", "income"), ("2110", "Forsikring", "expense"),
                               ("2400", "Vedligeholdelse", "expense")]:
        acc[number] = ok(client.post("/accounts", json={"association_id": a["id"], "number": number,
                                                         "name": name, "kind": kind}), 201)
    return {"a": a, "b": b, "types": (t2, t3), "units": units, "fy": fy, "acc": acc}


def test_unit_type_must_belong_to_same_association(client, seed):
    other = ok(client.post("/associations", json={"name": "Other"}), 201)
    r = client.post("/units", json={"association_id": other["id"], "unit_type_id": seed["types"][0]["id"],
                                    "unit_no": "X", "area_m2": "50", "allocation_numerator": "50"})
    assert r.status_code == 409


def test_list_filter_by_type(client, seed):
    t3 = seed["types"][1]["id"]
    units = ok(client.get(f"/units?unit_type_id={t3}&active=true"))
    assert [u["unit_no"] for u in units] == ["1B", "2B"]


def test_charges_split_by_allocation_key_and_payments(client, seed):
    a, fy, acc = seed["a"], seed["fy"], seed["acc"]
    charges = ok(client.post("/charges/generate", json={
        "association_id": a["id"], "fiscal_year_id": fy["id"], "account_id": acc["1010"]["id"],
        "kind": "common_charge", "annual_amount": "100000.00", "instalments": 4}), 201)
    assert len(charges) == 16
    assert sum(Decimal(c["amount"]) for c in charges) == Decimal("100000.00")
    unit1 = seed["units"][0]["id"]
    mine = [c for c in charges if c["unit_id"] == unit1]
    assert sum(Decimal(c["amount"]) for c in mine) == Decimal("21088.44")  # 100000 * 62/294, rounded
    assert mine[0]["period_start"] == "2026-01-01" and mine[0]["period_end"] == "2026-03-31"
    # 25 % VAT by default, rounded per charge.
    assert all(c["vat_rate"] == "0.2500" for c in charges)
    assert mine[0]["vat_amount"] == "1318.03" and mine[0]["amount_total"] == "6590.14"  # 5272.11 * 1.25
    owed = sum(Decimal(c["amount_total"]) for c in mine)

    # Owner of 1A pays the first quarter.
    ok(client.post("/payments", json={
        "association_id": a["id"], "direction": "in", "amount": mine[0]["amount_total"],
        "paid_date": "2026-01-02", "method": "betalingsservice", "unit_id": unit1,
        "allocations": [{"charge_id": mine[0]["id"], "amount": mine[0]["amount_total"]}]}), 201)
    bal = ok(client.get(f"/units/{unit1}/balance"))
    assert Decimal(bal["paid"]) == Decimal(mine[0]["amount_total"])
    assert Decimal(bal["outstanding"]) == owed - Decimal(mine[0]["amount_total"])
    assert len(ok(client.get(f"/reports/balances?association_id={a['id']}"))) == 4


def test_vat_defaults(client, seed):
    a, acc = seed["a"], seed["acc"]
    sup = ok(client.post("/counterparties", json={"association_id": a["id"], "name": "VVS ApS"}), 201)
    # No VAT given: 25 % on each line, header = sum of the lines.
    inv = ok(client.post("/invoices", json={
        "association_id": a["id"], "counterparty_id": sup["id"], "invoice_no": "V1",
        "issue_date": "2026-02-01", "amount_excl_vat": "1000.10",
        "lines": [{"account_id": acc["2110"]["id"], "amount_excl_vat": "500.05"},
                  {"account_id": acc["2110"]["id"], "amount_excl_vat": "500.05"}]}), 201)
    assert [l["vat_amount"] for l in inv["lines"]] == ["125.01", "125.01"]
    assert inv["vat_amount"] == "250.02" and inv["amount_total"] == "1250.12"
    status = ok(client.get(f"/reports/open-invoices?association_id={a['id']}"))
    assert status[0]["lines_balance"] is True
    head = ok(client.post("/invoices", json={
        "association_id": a["id"], "counterparty_id": sup["id"], "invoice_no": "V2",
        "issue_date": "2026-02-01", "amount_excl_vat": "-200"}), 201)            # credit note
    assert head["vat_amount"] == "-50.00"

    # The association's rate is the default; a charge can set its own.
    ok(client.patch(f"/associations/{a['id']}", json={"default_vat_rate": "0"}))
    unit = seed["units"][0]["id"]
    body = {"unit_id": unit, "fiscal_year_id": seed["fy"]["id"], "account_id": acc["1010"]["id"],
            "kind": "fee", "period_start": "2026-03-01", "period_end": "2026-03-01", "due_date": "2026-03-10",
            "amount": "100"}
    assert ok(client.post("/charges", json=body), 201)["amount_total"] == "100.00"
    c = ok(client.post("/charges", json={**body, "vat_rate": "0.25"}), 201)
    assert (c["vat_amount"], c["amount_total"]) == ("25.00", "125.00")

    # Leave the shared seed as it was.
    ok(client.patch(f"/associations/{a['id']}", json={"default_vat_rate": "0.25"}))
    for path in (f"/invoices/{inv['id']}", f"/invoices/{head['id']}", f"/charges/{c['id']}"):
        assert client.delete(path).status_code == 204
    assert client.delete(f"/charges/{c['id'] - 1}").status_code == 204


def test_invoice_with_receipt_and_payment(client, seed):
    a, acc = seed["a"], seed["acc"]
    insurer = ok(client.post("/counterparties", json={"association_id": a["id"], "name": "Insurer A/S",
                                                       "cvr": "87654321", "kind": "insurer"}), 201)
    doc = ok(client.post("/documents", json={"association_id": a["id"], "kind": "invoice",
                                              "title": "Insurance 2026", "storage_uri": "s3://bucket/inv1.pdf"}), 201)
    # Lines must balance with the header.
    bad = client.post("/invoices", json={
        "association_id": a["id"], "counterparty_id": insurer["id"], "invoice_no": "1001",
        "issue_date": "2026-01-15", "amount_excl_vat": "80000", "vat_amount": "0",
        "lines": [{"account_id": acc["2110"]["id"], "amount_excl_vat": "70000"}]})
    assert bad.status_code == 422
    inv = ok(client.post("/invoices", json={
        "association_id": a["id"], "counterparty_id": insurer["id"], "invoice_no": "1001",
        "issue_date": "2026-01-15", "due_date": "2026-02-01", "amount_excl_vat": "80000", "vat_amount": "0",
        "document_id": doc["id"], "lines": [{"account_id": acc["2110"]["id"], "amount_excl_vat": "80000",
                                             "vat_amount": "0"}]}), 201)   # insurance: no VAT
    assert inv["amount_total"] == "80000.00"
    assert len(ok(client.get(f"/reports/open-invoices?association_id={a['id']}"))) == 1

    receipt = ok(client.post("/documents", json={"association_id": a["id"], "kind": "receipt",
                                                  "title": "Bank receipt", "storage_uri": "s3://bucket/r1.pdf"}), 201)
    ok(client.post("/payments", json={
        "association_id": a["id"], "direction": "out", "amount": "80000", "paid_date": "2026-01-30",
        "counterparty_id": insurer["id"], "receipt_document_id": receipt["id"],
        "allocations": [{"invoice_id": inv["id"], "amount": "80000"}]}), 201)
    assert ok(client.get(f"/reports/open-invoices?association_id={a['id']}")) == []
    ok(client.patch(f"/invoices/{inv['id']}", json={"status": "paid"}))

    ok(client.put("/budget-lines", json={"fiscal_year_id": seed["fy"]["id"],
                                         "account_id": acc["2110"]["id"], "amount": "85000"}))
    bva = {r["number"]: r for r in ok(client.get(f"/fiscal-years/{seed['fy']['id']}/budget-vs-actual"))}
    assert Decimal(bva["2110"]["actual"]) == 80000 and Decimal(bva["2110"]["difference"]) == -5000
    assert Decimal(bva["1010"]["actual"]) == 100000


def test_sale_moves_ownership_without_personal_data(client, seed):
    unit = seed["units"][1]
    seller = ok(client.post("/parties", json={}), 201)
    buyer1 = ok(client.post("/parties", json={}), 201)
    buyer2 = ok(client.post("/parties", json={}), 201)
    ok(client.post("/ownerships", json={"unit_id": unit["id"], "party_id": seller["id"],
                                        "valid_from": "2015-06-01"}), 201)
    sale = ok(client.post("/sales", json={
        "unit_id": unit["id"], "agreement_date": "2026-03-01", "takeover_date": "2026-05-01",
        "parties": [{"party_id": seller["id"], "role": "seller"},
                    {"party_id": buyer1["id"], "role": "buyer", "share": "0.5"},
                    {"party_id": buyer2["id"], "role": "buyer", "share": "0.5"}],
        "amounts": [{"kind": "purchase_price", "amount": "3400000"},
                    {"kind": "chattels", "amount": "25000"}]}), 201)
    ok(client.post(f"/sales/{sale['id']}/amounts", json={"kind": "owner_change_fee", "amount": "4500"}), 201)
    done = ok(client.post(f"/sales/{sale['id']}/complete"))
    assert done["status"] == "completed" and done["area_m2_at_sale"] == "85.00"

    history = ok(client.get(f"/units/{unit['id']}/owners?current_only=false"))
    assert [(h["party_id"], h["valid_to"]) for h in history][0] == (seller["id"], "2026-05-01")
    current = ok(client.get(f"/units/{unit['id']}/owners"))
    assert {c["party_id"] for c in current} == {buyer1["id"], buyer2["id"]}

    summary = ok(client.get(f"/sales/summary?association_id={seed['a']['id']}&unit_type=3V"))
    assert summary[0]["price_per_m2"] == "40000.00" and summary[0]["chattels"] == "25000.00"
    assert client.post(f"/sales/{sale['id']}/complete").status_code == 409


def test_gdpr_erasure_keeps_records(client, seed):
    p = ok(client.post("/parties", json={"kind": "person"}), 201)
    ok(client.put(f"/parties/{p['id']}/identity", json={"full_name": "Test Person", "email": "t@example.com"}))
    unit = seed["units"][2]
    ok(client.post("/ownerships", json={"unit_id": unit["id"], "party_id": p["id"],
                                        "valid_from": "2020-01-01"}), 201)
    assert client.delete(f"/parties/{p['id']}/identity").status_code == 204
    assert client.get(f"/parties/{p['id']}/identity").status_code == 404
    assert ok(client.get(f"/parties/{p['id']}"))["erased_at"] is not None
    assert ok(client.get(f"/units/{unit['id']}/owners"))[0]["party_id"] == p["id"]   # record kept
    assert client.put(f"/parties/{p['id']}/identity", json={"full_name": "X"}).status_code == 409
    assert "identity" not in ok(client.get(f"/parties/{p['id']}"))


def test_overlapping_ownership_rejected(client, seed):
    p = ok(client.post("/parties", json={}), 201)
    unit = seed["units"][3]["id"]
    ok(client.post("/ownerships", json={"unit_id": unit, "party_id": p["id"], "valid_from": "2020-01-01"}), 201)
    r = client.post("/ownerships", json={"unit_id": unit, "party_id": p["id"], "valid_from": "2022-01-01"})
    assert r.status_code == 409


def test_improvements_and_deficits(client, seed):
    unit = seed["units"][0]["id"]
    wo = ok(client.post("/work-orders", json={
        "association_id": seed["a"]["id"], "ref": "WO-2026-001", "type": "alteration", "unit_id": unit,
        "title": "Bathroom renovation", "requested_by_role": "owner", "status": "approved",
        "payer": "owner", "approval_ref": "2026-02-10 board"}), 201)
    imp = ok(client.post("/improvements", json={
        "unit_id": unit, "work_order_id": wo["id"], "category": "bathroom", "title": "New bathroom",
        "completed_date": "2026-01-01", "cost": "150000", "approved": True,
        "approval_ref": "2026-02-10 board", "lifespan_years": 30}), 201)
    assert client.post("/improvements", json={
        "unit_id": unit, "category": "kitchen", "title": "x", "completed_date": "2026-01-01",
        "cost": "1"}).status_code == 422   # linear without lifespan

    d = ok(client.post("/deficits", json={"unit_id": unit, "component": "bathroom floor",
                                          "title": "Membrane missing", "severity": "high",
                                          "responsibility": "owner", "estimated_cost": "40000"}), 201)
    ok(client.post("/deficits", json={"building_id": seed["b"]["id"], "component": "roof",
                                      "title": "Loose tiles", "severity": "medium"}), 201)
    cond = ok(client.get(f"/units/{unit}/condition"))
    assert cond["open_deficits"] == 1 and cond["open_high_or_critical"] == 1
    assert Decimal(cond["improvement_cost"]) == 150000
    assert 0 < Decimal(cond["improvement_remaining_value"]) <= 150000

    # Resolving needs a date - enforced in the database too.
    assert client.patch(f"/deficits/{d['id']}", json={"status": "resolved"}).status_code == 409
    ok(client.patch(f"/deficits/{d['id']}", json={"status": "resolved", "resolved_date": "2026-03-01",
                                                  "resolved_by_improvement_id": imp["id"]}))
    assert ok(client.get(f"/units/{unit}/condition"))["open_deficits"] == 0
    rows = ok(client.get(f"/reports/condition?association_id={seed['a']['id']}"))
    assert len(rows) == 4
