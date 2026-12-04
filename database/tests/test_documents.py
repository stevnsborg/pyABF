"""Document generation from the database (db/migrations/0002_documents.sql + /documents)."""

from decimal import Decimal

import pytest


docs = pytest.importorskip("pyabf.documents")


def ok(resp, status=200):
    assert resp.status_code == status, resp.text
    return resp.json() if resp.content else None


@pytest.fixture(scope="module")
def world(client):
    return seed_world(client)


def seed_world(client):
    """An association with units, owners (with identities), charges, a sale, defects,
    work orders, a board and two meetings."""
    a = ok(client.post("/associations", json={
        "name": "E/F Solgården", "cvr": "11223344", "address": "Solvej 1, 2100 København Ø",
        "email": "bestyrelsen@solgaarden.dk", "bank_reg": "1234", "bank_account": "0012345678",
        "document_style": {"primary_color": "#234d20", "signature": "Bestyrelsen, E/F Solgården"}}), 201)
    aid = a["id"]
    bld = ok(client.post("/buildings", json={"association_id": aid, "name": "Opgang A",
                                             "address": "Solvej 1, 2100 København Ø"}), 201)
    t3 = ok(client.post("/unit-types", json={"association_id": aid, "code": "3V", "name": "3 værelser, hjørne",
                                             "rooms": 3, "description": "Altan mod vest."}), 201)
    units = {}
    for no, floor, area in [("1A", "1. sal", 72), ("1B", "1. sal", 85), ("2A", "2. sal", 72)]:
        units[no] = ok(client.post("/units", json={
            "association_id": aid, "building_id": bld["id"], "unit_type_id": t3["id"], "unit_no": no,
            "address": f"Solvej 1, {floor.split('.')[0]}. {'tv' if no.endswith('A') else 'th'}.",
            "floor": floor, "area_m2": str(area), "allocation_numerator": str(area)}), 201)

    people = {}
    for key, name, addr in [("anna", "Anna Holm", "Solvej 1, 1. tv.\n2100 København Ø"),
                            ("bo", "Bo Holm", None), ("carl", "Carl Berg", None),
                            ("dina", "Dina Lund", None), ("erik", "Erik Juul", None)]:
        p = ok(client.post("/parties", json={}), 201)
        ok(client.put(f"/parties/{p['id']}/identity", json={"full_name": name, "postal_address": addr,
                                                            "email": f"{key}@example.dk"}))
        people[key] = p["id"]
    for unit, who, share in [("1A", "anna", "0.5"), ("1A", "bo", "0.5"), ("1B", "carl", "1"),
                             ("2A", "dina", "1")]:
        ok(client.post("/ownerships", json={"unit_id": units[unit]["id"], "party_id": people[who],
                                            "share": share, "valid_from": "2018-01-01"}), 201)

    fy = ok(client.post("/fiscal-years", json={"association_id": aid, "label": "2026",
                                               "start_date": "2026-01-01", "end_date": "2026-12-31"}), 201)
    acc = {n: ok(client.post("/accounts", json={"association_id": aid, "number": n, "name": name,
                                                "kind": kind}), 201)
           for n, name, kind in [("1010", "Fællesudgifter", "income"), ("2110", "Forsikring", "expense"),
                                 ("2400", "Vedligeholdelse", "expense")]}
    charges = ok(client.post("/charges/generate", json={
        "association_id": aid, "fiscal_year_id": fy["id"], "account_id": acc["1010"]["id"],
        "kind": "common_charge", "annual_amount": "114000.00", "instalments": 4}), 201)
    first_1a = next(c for c in charges if c["unit_id"] == units["1A"]["id"] and c["due_date"] == "2026-01-01")
    paid = first_1a["amount_total"]                                     # incl. 25 % VAT
    ok(client.post("/payments", json={"association_id": aid, "direction": "in", "amount": paid,
                                      "paid_date": "2026-01-02", "unit_id": units["1A"]["id"],
                                      "allocations": [{"charge_id": first_1a["id"], "amount": paid}]}),
       201)
    ok(client.put("/budget-lines", json={"fiscal_year_id": fy["id"], "account_id": acc["2400"]["id"],
                                         "amount": "50000"}))
    insurer = ok(client.post("/counterparties", json={"association_id": aid, "name": "Forsikring A/S",
                                                      "kind": "insurer"}), 201)
    ok(client.post("/invoices", json={"association_id": aid, "counterparty_id": insurer["id"], "invoice_no": "77",
                                      "issue_date": "2026-03-01", "amount_excl_vat": "40000",
                                      "lines": [{"account_id": acc["2400"]["id"], "amount_excl_vat": "40000"}]}),
       201)
    admin = ok(client.post("/counterparties", json={"association_id": aid, "name": "Admin ApS",
                                                    "kind": "administrator"}), 201)

    sale = ok(client.post("/sales", json={
        "unit_id": units["1B"]["id"], "agreement_date": "2026-04-20", "takeover_date": "2026-07-01",
        "amounts": [{"kind": "purchase_price", "amount": "3150000"}, {"kind": "chattels", "amount": "15000"}]}),
        201)
    ok(client.post("/improvements", json={"unit_id": units["1B"]["id"], "category": "kitchen",
                                           "title": "Nyt køkken", "completed_date": "2022-05-01",
                                           "cost": "120000", "approved": True, "lifespan_years": 15}), 201)
    crack = ok(client.post("/deficits", json={"unit_id": units["1B"]["id"], "component": "badeværelsesgulv",
                                              "title": "Revne i flisegulv", "severity": "medium",
                                              "responsibility": "owner", "estimated_cost": "12000"}), 201)
    ok(client.post("/deficits", json={"unit_id": units["1B"]["id"], "component": "dør",
                                      "title": "Dørpumpe defekt", "severity": "low",
                                      "responsibility": "owner"}), 201)
    valuer = ok(client.post("/counterparties", json={"association_id": aid, "name": "Vurdering ApS",
                                                     "kind": "supplier"}), 201)
    # An older report that is superseded, and the final one for the sale.
    ok(client.post("/valuation-reports", json={
        "unit_id": units["1B"]["id"], "report_date": "2025-03-01", "purpose": "periodic", "status": "superseded",
        "items": [{"kind": "deduction", "title": "Gammel fradrag", "amount": "99999"}]}), 201)
    report = ok(client.post("/valuation-reports", json={
        "unit_id": units["1B"]["id"], "report_date": "2026-04-10", "valuer_id": valuer["id"],
        "reference": "V-2026-118",
        "items": [
            {"kind": "deduction", "item_ref": "3.1", "title": "Revne i flisegulv på badeværelset",
             "amount": "8000", "deficit_id": crack["id"]},
            {"kind": "deduction", "item_ref": "3.2", "title": "Manglende fuger i køkken", "amount": "2500"},
            {"kind": "deduction", "item_ref": "3.3", "title": "Løs stikkontakt", "amount": "500",
             "status": "remedied", "status_date": "2026-04-15"},
        ]}), 201)
    roof = ok(client.post("/deficits", json={"building_id": bld["id"], "component": "tag",
                                             "title": "Løse tagsten", "severity": "high",
                                             "responsibility": "association", "due_date": "2026-09-01"}), 201)
    wo = ok(client.post("/work-orders", json={
        "association_id": aid, "ref": "WO-2026-004", "type": "alteration", "unit_id": units["2A"]["id"],
        "title": "Nyt badeværelse", "requested_by_role": "owner", "requested_by_party": people["dina"],
        "status": "under_review", "est_cost": "180000", "payer": "owner"}), 201)

    for who, role in [("anna", "chair"), ("carl", "treasurer"), ("erik", "member")]:
        ok(client.post("/board-memberships", json={"association_id": aid, "party_id": people[who],
                                                   "role": role, "valid_from": "2025-04-01"}), 201)
    meeting = ok(client.post("/meetings", json={
        "association_id": aid, "meeting_type": "board", "meeting_date": "2026-05-20",
        "start_time": "19:00", "end_time": "21:00", "place": "Fælleslokalet"}), 201)
    ok(client.post("/meetings", json={"association_id": aid, "meeting_type": "board",
                                      "meeting_date": "2026-06-17"}), 201)
    return {"a": a, "aid": aid, "units": units, "people": people, "sale": sale, "wo": wo, "roof": roof,
            "meeting": meeting, "admin": admin, "fy": fy, "report": report, "crack": crack}


def test_templates_and_style(client, world):
    listing = ok(client.get("/generate/templates"))
    assert listing["rendering_available"] is True
    assert {"owner-invoice", "payment-reminder", "sales-notice", "agenda", "minutes",
            "work-order-letter", "deficit-notice"} <= set(listing["templates"])
    style = ok(client.get(f"/generate/style?association_id={world['aid']}"))
    assert style["name"] == "E/F Solgården"
    assert style["address_lines"] == ["Solvej 1", "2100 København Ø"]
    assert style["bank_reg"] == "1234" and style["primary_color"] == "#234d20"


def test_owner_invoice_prefill_issue_and_rerender(client, world):
    unit = world["units"]["1A"]["id"]
    body = {"unit_id": unit, "issue_date": "2026-06-15"}
    draft = ok(client.post("/generate/owner-invoice/prefill", json=body))
    d = draft["data"]
    assert draft["kind"] == "invoice"
    assert d["recipient"]["name"] == "Anna Holm og Bo Holm"
    assert d["recipient"]["address_lines"] == ["Solvej 1, 1. tv.", "2100 København Ø"]
    assert [i["description"] for i in d["items"]] == ["Fællesudgifter, juli–september 2026"]
    assert d["vat_rate"] == 0.25 and d["items"][0]["vat_rate"] == 0.25
    assert d["due_date"] == "2026-07-01"
    assert "Restance fra tidligere opkrævninger" in d["notes"]     # April charge is unpaid
    assert any(x.startswith("number") for x in draft["missing"])

    md = client.post("/generate/owner-invoice?format=md", json=body).text
    assert "[[tildeles ved udstedelse]]" in md and "reg.nr. 1234, konto 0012345678" in md
    charge = ok(client.get(f"/charges/{draft['sources']['charge_ids'][0]}"))
    assert "Moms 25 %" in md and charge["vat_amount"] in md.replace(".", "").replace(",", ".")
    assert f"**Til betaling** | **" in md

    inv = ok(client.post("/owner-invoices/issue", json=body), 201)
    assert inv["invoice_no"] == "2026-001" and len(inv["charges"]) == 1
    assert inv["charges"][0]["owner_invoice_id"] == inv["id"]
    # The same charges cannot be invoiced twice, and a failed issue uses no number.
    assert client.post("/owner-invoices/issue", json={
        "unit_id": unit, "charge_ids": [inv["charges"][0]["id"]]}).status_code == 409
    assert client.post("/owner-invoices/issue", json=body).status_code == 422   # nothing left
    other = ok(client.post("/owner-invoices/issue", json={"unit_id": world["units"]["2A"]["id"],
                                                         "issue_date": "2026-06-15"}), 201)
    assert other["invoice_no"] == "2026-002"

    pdf = client.get(f"/owner-invoices/{inv['id']}/document?format=pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    md = client.get(f"/owner-invoices/{inv['id']}/document?format=md").text
    assert "# Faktura 2026-001" in md and "2026-001 / 1A" in md

    ok(client.patch(f"/owner-invoices/{other['id']}", json={"status": "cancelled"}))
    assert ok(client.get(f"/owner-invoices/{other['id']}"))["charges"] == []


def test_without_personal_data(client, world):
    draft = ok(client.post("/generate/owner-invoice/prefill?personal_data=false",
                           json={"unit_id": world["units"]["1B"]["id"], "issue_date": "2026-06-15"}))
    assert draft["data"]["recipient"]["name"] == "[[ejer af lejl. 1B]]"
    assert draft["data"]["recipient"]["address_lines"] == ["Solvej 1, 1. th."]
    assert any("identity store" in x for x in draft["missing"])


def test_payment_reminder(client, world):
    body = {"unit_id": world["units"]["1A"]["id"], "as_of": "2026-05-15", "reminder_no": 2,
            "reminder_fee": "100"}
    draft = ok(client.post("/generate/payment-reminder/prefill", json=body))
    d = draft["data"]
    assert d["title"] == "2. rykker for betaling"
    assert d["facts"]["Betales senest"] == "25. maj 2026"
    assert "| 1. april 2026 | Fællesudgifter, april–juni 2026 |" in d["body"]
    assert "Rykkergebyr" in d["body"]
    md = client.post("/generate/payment-reminder?format=md", json=body).text
    assert "Anna Holm og Bo Holm" in md
    assert client.post("/generate/payment-reminder/prefill", json={
        "unit_id": world["units"]["1A"]["id"], "as_of": "2026-01-15"}).status_code == 422


def test_sales_notice(client, world):
    body = {"unit_id": world["units"]["1B"]["id"], "as_of": "2026-05-01"}
    draft = ok(client.post("/generate/sales-notice/prefill", json=body))
    d = draft["data"]
    assert d["share_value"] == 3150000 and d["chattels"] == 15000
    assert d["monthly_charge"] == pytest.approx(114000 * 85 / 229 / 12 * 1.25, abs=0.02)   # incl. VAT
    assert d["available_from"] == "2026-07-01" and d["rooms"] == 3
    assert d["highlights"] == ["Nyt køkken (2022)"]
    # Registered deductions from the final valuation report; the remedied one is left out.
    assert d["deductions"] == [
        {"description": "Revne i flisegulv på badeværelset", "amount": 8000.0, "reference": "pkt. 3.1"},
        {"description": "Manglende fuger i køkken", "amount": 2500.0, "reference": "pkt. 3.2"}]
    assert d["valuation"] == "vurderingsrapport af 10. april 2026 ved Vurdering ApS (sag V-2026-118)"
    assert draft["sources"]["valuation_report_id"] == world["report"]["id"]
    # The crack is covered by a deduction, so it is not repeated under known issues.
    assert d["disclosures"][0].startswith("Dørpumpe defekt (dør). Ansvar: ejer.")
    assert d["disclosures"][1].startswith("Fælles: Løse tagsten (tag), planlagt udbedret senest")
    assert {"viewings", "deadline", "how_to_apply"} <= set(draft["missing"])
    assert draft["sources"]["sale_id"] == world["sale"]["id"]

    md = client.post("/generate/sales-notice?format=md", json={
        **body, "overrides": {"viewings": ["Søndag 7. juni kl. 13-14"], "deadline": "2026-06-10",
                              "how_to_apply": "Kontakt ejendomsmægleren."}}).text
    assert "| Købesum | 3.150.000 kr. |" in md
    assert "| Fradrag: Revne i flisegulv på badeværelset (pkt. 3.1) | -8.000 kr. |" in md
    assert "**Samlet pris 3.154.500 kr.**" in md                    # 3.150.000 + 15.000 - 10.500
    assert "ifølge vurderingsrapport af 10. april 2026 ved Vurdering ApS" in md
    assert "## Kendte forhold" in md and "Søndag 7. juni kl. 13-14" in md
    assert "[[" not in md


def test_valuation_deductions_applied_to_sale(client, world):
    unit, sale, report = world["units"]["1B"]["id"], world["sale"]["id"], world["report"]
    reg = ok(client.get(f"/units/{unit}/deductions"))
    assert reg["report_id"] == report["id"] and reg["total"] == "10500.00"
    assert [i["item_ref"] for i in reg["items"]] == ["3.1", "3.2"]
    assert ok(client.get(f"/units/{world['units']['1A']['id']}/deductions"))["items"] == []

    # Copy them onto the sale; repeating it does not duplicate.
    ok(client.post(f"/valuation-reports/{report['id']}/apply?sale_id={sale}"))
    after = ok(client.post(f"/valuation-reports/{report['id']}/apply"))     # now linked to the sale
    ded = [a for a in after["amounts"] if a["kind"] == "deduction"]
    assert [(a["description"], a["amount"]) for a in ded] == [
        ("3.1 Revne i flisegulv på badeværelset", "8000.00"), ("3.2 Manglende fuger i køkken", "2500.00")]
    summary = next(r for r in ok(client.get("/sales/summary?status=agreed")) if r["sale_id"] == sale)
    assert summary["deductions"] == "10500.00" and summary["total_price"] == "3154500.00"

    # An item remedied before the sale drops out when the report is applied again.
    item = report["items"][1]
    assert client.patch(f"/valuation-items/{item['id']}", json={"status": "remedied"}).status_code == 409
    ok(client.patch(f"/valuation-items/{item['id']}",
                    json={"status": "remedied", "status_date": "2026-05-01"}))
    after = ok(client.post(f"/valuation-reports/{report['id']}/apply"))
    assert [a["amount"] for a in after["amounts"] if a["kind"] == "deduction"] == ["8000.00"]
    draft = ok(client.post("/generate/sales-notice/prefill", json={"unit_id": unit, "as_of": "2026-05-01"}))
    assert [d["amount"] for d in draft["data"]["deductions"]] == [8000.0]

    # Only a final report, for the same unit, on an agreed sale.
    draft_report = ok(client.post("/valuation-reports", json={
        "unit_id": unit, "report_date": "2026-05-02", "status": "draft"}), 201)
    assert client.post(f"/valuation-reports/{draft_report['id']}/apply?sale_id={sale}").status_code == 409
    other = ok(client.post("/valuation-reports", json={
        "unit_id": world["units"]["1A"]["id"], "report_date": "2026-05-02"}), 201)
    assert client.post(f"/valuation-reports/{other['id']}/apply?sale_id={sale}").status_code == 422


def test_suggested_agenda_stored_items_and_render(client, world):
    meeting = world["meeting"]["id"]
    draft = ok(client.post("/generate/agenda/prefill", json={"meeting_id": meeting}))
    titles = [i["title"] for i in draft["data"]["items"]]
    assert titles[0].startswith("Godkendelse af dagsorden") and titles[-1] == "Eventuelt"
    assert {"Økonomi", "Ejerskifter", "Ansøgninger og arbejdsordrer", "Mangler med høj prioritet"} <= set(titles)
    wo_item = next(i for i in draft["data"]["items"] if i["title"] == "Ansøgninger og arbejdsordrer")
    assert wo_item["sub_items"][0]["title"] == "WO-2026-004 lejl. 2A: Nyt badeværelse (anslået 180.000 kr.)"
    finance = next(i for i in draft["data"]["items"] if i["title"] == "Økonomi")["description"]
    assert "Vedligeholdelse 80 % af budget" in finance and "Restancer: 3 lejligheder" in finance
    assert draft["data"]["invited"] == ["Anna Holm (formand)", "Carl Berg (kasserer)",
                                        "Erik Juul (bestyrelsesmedlem)"]

    stored = ok(client.post(f"/meetings/{meeting}/items/suggest"), 201)
    assert any(i["work_order_id"] == world["wo"]["id"] for i in stored)
    assert client.post(f"/meetings/{meeting}/items/suggest").status_code == 409
    draft = ok(client.post("/generate/agenda/prefill", json={"meeting_id": meeting}))
    assert draft["sources"]["meeting_item_ids"] and not any("suggested" in m for m in draft["missing"])
    pdf = client.post("/generate/agenda?format=pdf", json={"meeting_id": meeting})
    assert pdf.content.startswith(b"%PDF")

    general = ok(client.post("/generate/agenda/prefill", json={
        "association_id": world["aid"], "meeting_type": "general", "meeting_date": "2027-04-22"}))
    assert general["data"]["invited"] == ["Alle ejere"] and len(general["data"]["items"]) == 8
    assert "place" in general["missing"]


def test_minutes(client, world):
    meeting = world["meeting"]["id"]
    people = world["people"]
    items = ok(client.get(f"/meeting-items?meeting_id={meeting}"))
    wo_item = next(i for i in items if i["work_order_id"] == world["wo"]["id"])
    finance = next(i for i in items if i["title"] == "Økonomi")
    ok(client.patch(f"/meeting-items/{wo_item['id']}", json={
        "decision": "Godkendt på standardvilkår.", "votes_for": 2, "votes_against": 1}))
    ok(client.patch(f"/meeting-items/{finance['id']}", json={"notes": "Kassereren gennemgik status."}))
    ok(client.post("/action-items", json={"meeting_item_id": wo_item["id"], "title": "Send godkendelsesbrev",
                                          "owner_party": people["anna"], "due_date": "2026-05-27"}), 201)
    for who, role, att in [("anna", "chair", "present"), ("carl", "member", "present"),
                           ("erik", "minute_taker", "present"), ("dina", "member", "absent")]:
        ok(client.post("/meeting-attendance", json={"meeting_id": meeting, "party_id": people[who],
                                                    "role": role, "attendance": att}), 201)
    ok(client.post("/meeting-attendance", json={"meeting_id": meeting, "counterparty_id": world["admin"]["id"],
                                                "role": "administrator", "attendance": "present"}), 201)
    assert client.post("/meeting-attendance", json={"meeting_id": meeting, "party_id": people["bo"],
                                                    "attendance": "proxy"}).status_code == 422

    draft = ok(client.post("/generate/minutes/prefill", json={"meeting_id": meeting}))
    d = draft["data"]
    assert d["present"] == ["Anna Holm", "Carl Berg (kasserer)", "Erik Juul"]
    assert d["absent"] == ["Dina Lund"] and d["also_present"] == ["Admin ApS (administrator)"]
    assert d["chair"] == "Anna Holm" and d["minute_taker"] == "Erik Juul"
    assert d["actions"] == [{"action": "Send godkendelsesbrev", "owner": "Anna Holm", "due": "2026-05-27"}]
    assert d["next_meeting"] == "2026-06-17"
    assert d["signatures"] == ["Anna Holm, formand", "Carl Berg, kasserer", "Erik Juul, bestyrelsesmedlem"]
    # The first item is a decision item without a decision yet.
    assert d["items"][0]["decision"] == "[[decision?]]"
    md = client.post("/generate/minutes?format=md", json={"meeting_id": meeting}).text
    assert "*Afstemning: 2 for, 1 imod*" in md and "| 1 | Send godkendelsesbrev | Anna Holm | 27. maj 2026 |" in md


def test_letters(client, world):
    ok(client.patch(f"/work-orders/{world['wo']['id']}", json={
        "status": "approved_with_conditions", "approval_ref": "Bestyrelsesmøde 20. maj 2026, pkt. 4",
        "next_action": "Send dokumentation for vådrumsmembran ved afslutning."}))
    draft = ok(client.post("/generate/work-order-letter/prefill",
                           json={"work_order_id": world["wo"]["id"], "letter_date": "2026-05-22"}))
    d = draft["data"]
    assert d["title"] == "Godkendelse med vilkår: Nyt badeværelse"
    assert d["recipient"]["name"] == "Dina Lund" and d["recipient"]["unit"] == "2A"
    assert d["facts"]["Bestyrelsens beslutning"].startswith("Bestyrelsesmøde 20. maj")
    assert "[[vilkår]]" in d["body"] and any("vilkår" in x for x in draft["missing"])

    common = ok(client.post("/generate/deficit-notice/prefill", json={"deficit_id": world["roof"]["id"]}))
    assert "recipient" not in common["data"]
    assert common["data"]["facts"]["Udbedres senest"] == "1. september 2026"
    pdf = client.post("/generate/deficit-notice?format=pdf", json={"deficit_id": world["roof"]["id"]})
    assert pdf.content.startswith(b"%PDF")


def test_render_edited_data_and_errors(client, world):
    md = client.post("/generate/render?format=md", json={
        "kind": "notice", "association_id": world["aid"],
        "data": {"title": "Vandet lukkes", "body": "Tirsdag kl. 8-12."}}).text
    assert "E/F Solgården" in md and "# Vandet lukkes" in md
    assert client.post("/generate/render?format=md", json={
        "kind": "notice", "data": {"title": "x", "colour": "red"}}).status_code == 422
    assert client.post("/generate/minutes/prefill", json={"meeting_id": 999999}).status_code == 404
