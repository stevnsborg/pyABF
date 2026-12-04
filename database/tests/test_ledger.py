"""Double-entry general ledger: posting documents, statements, immutability, VAT and year end."""

from decimal import Decimal

import pytest
from sqlalchemy import text

from test_api import ok

D = Decimal


@pytest.fixture(scope="module")
def books(client):
    a = ok(client.post("/associations", json={"name": "E/F Ledger"}), 201)
    t = ok(client.post("/unit-types", json={"association_id": a["id"], "code": "2V", "name": "2-room"}), 201)
    units = [ok(client.post("/units", json={"association_id": a["id"], "unit_type_id": t["id"], "unit_no": no,
                                            "area_m2": "60", "allocation_numerator": "1"}), 201)
             for no in ("1", "2")]
    fy = ok(client.post("/fiscal-years", json={"association_id": a["id"], "label": "2026",
                                                "start_date": "2026-01-01", "end_date": "2026-12-31"}), 201)
    fy2 = ok(client.post("/fiscal-years", json={"association_id": a["id"], "label": "2027",
                                                 "start_date": "2027-01-01", "end_date": "2027-12-31"}), 201)
    acc = {}
    for number, name, kind in [("1010", "Fællesudgifter", "income"), ("1050", "Gebyrer", "income"),
                               ("1090", "Renteindtægter", "income"), ("2400", "Vedligeholdelse", "expense")]:
        acc[number] = ok(client.post("/accounts", json={"association_id": a["id"], "number": number,
                                                         "name": name, "kind": kind}), 201)
    settings = ok(client.post(f"/ledger/settings/{a['id']}/defaults"))
    sup = ok(client.post("/counterparties", json={"association_id": a["id"], "name": "VVS ApS"}), 201)
    ok(client.put(f"/fiscal-years/{fy['id']}/budget", json={"lines": [
        {"account_id": acc["1010"]["id"], "amount": "12000"},
        {"account_id": acc["2400"]["id"], "amount": "2000"}]}))
    return {"a": a, "units": units, "fy": fy, "fy2": fy2, "acc": acc, "settings": settings, "sup": sup}


def test_settings(client, books):
    s = books["settings"]
    assert all(s[k] for k in ("bank_account_id", "receivable_account_id", "payable_account_id",
                              "vat_input_account_id", "vat_output_account_id", "retained_earnings_account_id"))
    # Kinds are checked: income account as bank is refused.
    r = client.put("/ledger/settings", json={"association_id": books["a"]["id"],
                                             "bank_account_id": books["acc"]["1010"]["id"]})
    assert r.status_code == 422
    # Running defaults again changes nothing.
    assert ok(client.post(f"/ledger/settings/{books['a']['id']}/defaults")) == s


def test_post_documents(client, books):
    a, fy, acc, units, sup = books["a"], books["fy"], books["acc"], books["units"], books["sup"]
    charges = ok(client.post("/charges/generate", json={
        "association_id": a["id"], "fiscal_year_id": fy["id"], "account_id": acc["1010"]["id"],
        "kind": "common_charge", "annual_amount": "12000", "instalments": 4, "vat_rate": "0"}), 201)
    fee = ok(client.post("/charges", json={
        "unit_id": units[0]["id"], "fiscal_year_id": fy["id"], "account_id": acc["1050"]["id"], "kind": "fee",
        "period_start": "2026-03-01", "period_end": "2026-03-01", "due_date": "2026-03-10",
        "amount": "100", "vat_rate": "0.25"}), 201)
    inv = ok(client.post("/invoices", json={
        "association_id": a["id"], "counterparty_id": sup["id"], "invoice_no": "1", "issue_date": "2026-02-10",
        "amount_excl_vat": "1000", "lines": [{"account_id": acc["2400"]["id"], "amount_excl_vat": "1000",
                                              "unit_id": None}]}), 201)
    no_lines = ok(client.post("/invoices", json={
        "association_id": a["id"], "counterparty_id": sup["id"], "invoice_no": "2", "issue_date": "2026-02-11",
        "amount_excl_vat": "10"}), 201)
    first = next(c for c in charges if c["unit_id"] == units[0]["id"])
    ok(client.post("/payments", json={
        "association_id": a["id"], "direction": "in", "amount": first["amount_total"], "paid_date": "2026-01-03",
        "allocations": [{"charge_id": first["id"], "amount": first["amount_total"]}]}), 201)
    ok(client.post("/payments", json={
        "association_id": a["id"], "direction": "out", "amount": "1250", "paid_date": "2026-02-20",
        "counterparty_id": sup["id"], "allocations": [{"invoice_id": inv["id"], "amount": "1250"}]}), 201)
    ok(client.post("/payments", json={      # no unit, no allocation: has to be posted by hand
        "association_id": a["id"], "direction": "in", "amount": "12.50", "paid_date": "2026-03-31",
        "notes": "Rente"}), 201)

    dry = ok(client.post("/ledger/post-documents", json={"association_id": a["id"], "dry_run": True}))
    assert len(dry["posted"]) == 8 + 1 + 1 + 2 and dry["posted"][0]["entry_no"] is None
    assert ok(client.get(f"/journal-entries?association_id={a['id']}")) == []

    res = ok(client.post("/ledger/post-documents", json={"association_id": a["id"], "fiscal_year_id": fy["id"]}))
    assert len(res["posted"]) == 12
    reasons = {(x["source_type"], x["source_id"]): x["reason"] for x in res["skipped"]}
    assert "no lines" in reasons[("invoice", no_lines["id"])]
    assert any(k[0] == "payment" and "manual entry" in v for k, v in reasons.items())
    numbers = [e["entry_no"] for e in ok(client.get(f"/journal-entries?association_id={a['id']}"))]
    assert numbers == sorted(numbers) and numbers[0] == "2026-001" and len(set(numbers)) == 12

    # Invoice: not VAT-registered, so the VAT is part of the cost; payables get the total.
    e = ok(client.get(f"/journal-entries?association_id={a['id']}&source_type=invoice"))[0]
    lines = {l["account_id"]: l for l in e["lines"]}
    assert D(lines[acc["2400"]["id"]]["debit"]) == D("1250.00")
    assert D(lines[books["settings"]["payable_account_id"]]["credit"]) == D("1250.00")
    # Fee with VAT: receivable 125 = income 100 + output VAT 25.
    fe = ok(client.get(f"/journal-entries?association_id={a['id']}&account_id={acc['1050']['id']}"))[0]
    assert sorted((D(l["debit"]), D(l["credit"])) for l in fe["lines"]) == [(0, 25), (0, 100), (125, 0)]

    # Posting again does nothing.
    again = ok(client.post("/ledger/post-documents", json={"association_id": a["id"]}))
    assert again["posted"] == [] and again["reversed"] == [] and again["unchanged"] == 12
    books["fee"], books["inv"] = fee, inv


def test_manual_entry_and_statements(client, books):
    a, fy, acc, st = books["a"], books["fy"], books["acc"], books["settings"]
    bad = client.post("/journal-entries", json={"association_id": a["id"], "entry_date": "2026-03-31",
                                                "description": "Rente", "lines": [
        {"account_id": st["bank_account_id"], "debit": "12.50"},
        {"account_id": acc["1090"]["id"], "credit": "12.00"}]})
    assert bad.status_code == 422
    ok(client.post("/journal-entries", json={"association_id": a["id"], "entry_date": "2026-03-31",
                                             "description": "Rente", "lines": [
        {"account_id": st["bank_account_id"], "debit": "12.50"},
        {"account_id": acc["1090"]["id"], "credit": "12.50"}]}), 201)

    tb = ok(client.get(f"/ledger/trial-balance?fiscal_year_id={fy['id']}"))
    assert tb["balanced"] and D(tb["total_debit"]) == D(tb["total_credit"])

    pl = ok(client.get(f"/ledger/income-statement?fiscal_year_id={fy['id']}"))
    assert D(pl["income"]["total"]) == D("12112.50")                  # 12000 + 100 + 12.50
    assert D(pl["expense"]["total"]) == D("1250.00")
    assert D(pl["result"]) == D("10862.50") and D(pl["budget_result"]) == 10000
    maint = pl["expense"]["lines"][0]
    assert (D(maint["budget"]), D(maint["variance"])) == (2000, 750)
    assert pl["prior_year_result"] is None

    bs = ok(client.get(f"/ledger/balance-sheet?association_id={a['id']}&as_of=2026-12-31"))
    assert bs["balanced"]
    assets = {l["name"]: D(l["amount"]) for l in bs["assets"]["lines"]}
    paid_in = D(next(c for c in ok(client.get(f"/charges?fiscal_year_id={fy['id']}")) if c["kind"] == "common_charge")
                ["amount_total"])
    assert assets["Bank"] == paid_in - 1250 + D("12.50")
    assert assets["Tilgodehavender hos ejere"] == D(12000) + D(125) - paid_in
    equity = {l["name"]: D(l["amount"]) for l in bs["equity"]["lines"]}
    assert equity["Resultat, ikke afsluttet"] == D("10862.50")

    kk = ok(client.get(f"/ledger/accounts/{st['bank_account_id']}?date_from=2026-02-01&date_to=2026-12-31"))
    assert D(kk["opening"]) == paid_in and D(kk["closing"]) == assets["Bank"]
    assert [D(l["balance"]) for l in kk["lines"]] == [paid_in - 1250, assets["Bank"]]

    vat = ok(client.get(f"/ledger/vat?association_id={a['id']}&date_from=2026-01-01&date_to=2026-03-31"))
    assert (D(vat["output_vat"]), D(vat["input_vat"]), D(vat["payable"])) == (25, 0, 25)

    # Budget report on the ledger basis agrees with the income statement.
    br = {r["number"]: r for r in ok(client.get(
        f"/fiscal-years/{fy['id']}/budget-report?basis=ledger&as_of=2026-12-31"))["rows"]}
    assert D(br["2400"]["actual"]) == D("1250.00") and br["2400"]["status"] == "ok"


def test_posted_entries_are_immutable(client, books):
    from app.db import engine

    a = books["a"]
    e = ok(client.get(f"/journal-entries?association_id={a['id']}"))[0]
    assert client.delete(f"/journal-entries/{e['id']}").status_code == 409
    for sql in ("UPDATE oa.journal_line SET debit = debit + 1 WHERE entry_id = :id AND debit > 0",
                "DELETE FROM oa.journal_line WHERE entry_id = :id",
                "UPDATE oa.journal_entry SET description = 'x' WHERE id = :id",
                "DELETE FROM oa.journal_entry WHERE id = :id"):
        with engine.connect() as conn, pytest.raises(Exception, match="posted"):
            conn.execute(text(sql), {"id": e["id"]})

    # A draft can be changed and deleted; an unbalanced draft can't be posted.
    st = books["settings"]
    draft = ok(client.post("/journal-entries", json={
        "association_id": a["id"], "entry_date": "2026-05-01", "description": "Kladde", "post": False,
        "lines": [{"account_id": st["bank_account_id"], "debit": "1"},
                  {"account_id": st["retained_earnings_account_id"], "credit": "1"}]}), 201)
    assert draft["status"] == "draft" and draft["entry_no"] is None
    with engine.begin() as conn:
        conn.execute(text("UPDATE oa.journal_line SET credit = 2 WHERE entry_id = :id AND credit > 0"),
                     {"id": draft["id"]})
    r = client.post(f"/journal-entries/{draft['id']}/post")
    assert r.status_code == 400 and "does not balance" in r.json()["message"]
    assert client.delete(f"/journal-entries/{draft['id']}").status_code == 204

    # Accounts of another association are refused.
    other = ok(client.post("/associations", json={"name": "Other books"}), 201)
    foreign = ok(client.post("/accounts", json={"association_id": other["id"], "number": "1",
                                                "name": "X", "kind": "asset"}), 201)
    r = client.post("/journal-entries", json={"association_id": a["id"], "entry_date": "2026-05-01",
                                              "description": "x", "lines": [
        {"account_id": foreign["id"], "debit": "1"}, {"account_id": st["bank_account_id"], "credit": "1"}]})
    assert r.status_code == 400 and "does not belong" in r.json()["message"]
    # Outside any fiscal year.
    r = client.post("/journal-entries", json={"association_id": a["id"], "entry_date": "2030-01-01",
                                              "description": "x", "lines": [
        {"account_id": st["bank_account_id"], "debit": "1"},
        {"account_id": st["retained_earnings_account_id"], "credit": "1"}]})
    assert r.status_code == 400 and "no fiscal year" in r.json()["message"]


def test_changed_documents_are_reversed_and_reposted(client, books):
    a, inv = books["a"], books["inv"]
    # The fee is changed after posting; the invoice is cancelled (its payment stays posted).
    ok(client.patch(f"/charges/{books['fee']['id']}", json={"amount": "200"}))
    ok(client.patch(f"/invoices/{inv['id']}", json={"status": "cancelled"}))
    res = ok(client.post("/ledger/post-documents", json={"association_id": a["id"]}))
    assert len(res["reversed"]) == 2
    assert [(p["source_type"], p["source_id"]) for p in res["posted"]] == [("charge", books["fee"]["id"])]
    reposted = ok(client.get(f"/journal-entries/{res['posted'][0]['entry_id']}"))
    assert sum(D(l["debit"]) for l in reposted["lines"]) == D("250.00")
    pl = ok(client.get(f"/ledger/income-statement?fiscal_year_id={books['fy']['id']}"))
    assert D(pl["expense"]["total"]) == 0
    assert ok(client.get(f"/ledger/trial-balance?fiscal_year_id={books['fy']['id']}"))["balanced"]

    # Manual reversal of a reversal is refused (already reversed is checked on the original).
    rev_id = res["reversed"][0]["entry_id"]
    assert client.post(f"/journal-entries/{rev_id}/reverse", json={}).status_code == 409


def test_lock_date(client, books):
    a, st = books["a"], books["settings"]
    ok(client.put("/ledger/settings", json={"association_id": a["id"], "lock_date": "2026-03-31"}))
    r = client.post("/journal-entries", json={"association_id": a["id"], "entry_date": "2026-03-15",
                                              "description": "x", "lines": [
        {"account_id": st["bank_account_id"], "debit": "1"},
        {"account_id": st["retained_earnings_account_id"], "credit": "1"}]})
    assert r.status_code == 400 and "locked" in r.json()["message"]
    ok(client.put("/ledger/settings", json={"association_id": a["id"], "lock_date": None}))


def test_close_and_reopen_year(client, books):
    a, fy, fy2, st = books["a"], books["fy"], books["fy2"], books["settings"]
    result = D(ok(client.get(f"/ledger/income-statement?fiscal_year_id={fy['id']}"))["result"])

    closed = ok(client.post(f"/fiscal-years/{fy['id']}/close", json={}))
    assert closed["closed"] is True
    closing = ok(client.get(f"/journal-entries?association_id={a['id']}&source_type=closing"))
    assert len(closing) == 1 and closing[0]["entry_date"] == "2026-12-31"
    assert client.post(f"/fiscal-years/{fy['id']}/close", json={}).status_code == 409

    # The income statement still shows the year; the balance sheet now has it in equity.
    assert D(ok(client.get(f"/ledger/income-statement?fiscal_year_id={fy['id']}"))["result"]) == result
    bs = ok(client.get(f"/ledger/balance-sheet?association_id={a['id']}&as_of=2026-12-31"))
    eq = {l["name"]: D(l["amount"]) for l in bs["equity"]["lines"]}
    assert eq == {"Overført resultat": result} and bs["balanced"]
    tb = ok(client.get(f"/ledger/trial-balance?fiscal_year_id={fy['id']}"))
    assert all(r["kind"] in ("asset", "liability", "equity") for r in tb["rows"] if D(r["closing"]))

    # No more postings in the closed year; new year opens with the balances carried.
    r = client.post("/journal-entries", json={"association_id": a["id"], "entry_date": "2026-12-01",
                                              "description": "x", "lines": [
        {"account_id": st["bank_account_id"], "debit": "1"},
        {"account_id": st["retained_earnings_account_id"], "credit": "1"}]})
    assert r.status_code == 400 and "closed" in r.json()["message"]
    tb2 = ok(client.get(f"/ledger/trial-balance?fiscal_year_id={fy2['id']}"))
    assert tb2["balanced"]
    opening = {r["number"]: D(r["opening"]) for r in tb2["rows"]}
    assert opening["7000"] == -result                                   # credit balance
    pl2 = ok(client.get(f"/ledger/income-statement?fiscal_year_id={fy2['id']}"))
    assert D(pl2["prior_year_result"]) == result

    reopened = ok(client.post(f"/fiscal-years/{fy['id']}/reopen"))
    assert reopened["closed"] is False
    bs = ok(client.get(f"/ledger/balance-sheet?association_id={a['id']}&as_of=2026-12-31"))
    eq = {l["name"]: D(l["amount"]) for l in bs["equity"]["lines"]}
    assert eq == {"Resultat, ikke afsluttet": result}
    # Close again: a fresh closing entry.
    ok(client.post(f"/fiscal-years/{fy['id']}/close", json={}))
    assert len(ok(client.get(f"/journal-entries?association_id={a['id']}&source_type=closing"))) == 2
