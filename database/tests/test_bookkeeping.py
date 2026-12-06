"""Bookkeeping end to end: import an Excel bank export twice, categorise, post, report, close."""

import io
from datetime import date

import pytest
from conftest import actor

openpyxl = pytest.importorskip("openpyxl")


def ok(resp, status=200):
    assert resp.status_code == status, resp.text
    return resp.json() if resp.headers.get("content-type", "").startswith("application/json") else resp.content


def xlsx(rows, header=("Dato", "Tekst", "Beløb", "Saldo"), preamble=(("Kontoudtog",), ())):
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in preamble:
        ws.append(list(r))
    ws.append(list(header))
    for r in rows:
        ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


JAN_FEB = [
    (date(2026, 1, 2), "Boligafgift 1A", 4500, 104500),
    (date(2026, 1, 2), "Boligafgift 1B", 6000, 110500),
    (date(2026, 1, 2), "Boligafgift 1B", 6000, 116500),       # same day, same text, same amount: both kept
    (date(2026, 1, 5), "Tryg forsikring", -24000, 92500),
    (date(2026, 1, 20), "Ukendt", -100, 92400),
    (date(2026, 2, 2), "Boligafgift 1A", 4500, 96900),
    (date(2026, 2, 27), "Totalkredit termin", -30000, 66900),
]


@pytest.fixture(scope="module")
def books(client):
    a = ok(client.post("/associations", json={"name": "A/B Bog", "cvr": "87654321"}), 201)
    aid = a["id"]
    t = ok(client.post("/unit-types", json={"association_id": aid, "code": "3V", "name": "3-room"}), 201)
    tc = ok(client.post("/unit-types", json={"association_id": aid, "code": "BUT", "name": "Shop",
                                              "category": "commercial"}), 201)
    for no, typ, area in [("1A", t, 70), ("1B", t, 90), ("Butik", tc, 40)]:
        ok(client.post("/units", json={"association_id": aid, "unit_type_id": typ["id"], "unit_no": no,
                                       "area_m2": str(area), "allocation_numerator": str(area)}), 201)
    fy = ok(client.post("/fiscal-years", json={"association_id": aid, "label": "2026",
                                                "start_date": "2026-01-01", "end_date": "2026-12-31"}), 201)
    accounts = ok(client.post(f"/accounts/default-chart?association_id={aid}"), 201)
    acc = {x["number"]: x["id"] for x in accounts}
    ok(client.post(f"/categorization-rules/default?association_id={aid}"), 201)
    bank = ok(client.post("/bank-accounts", json={"association_id": aid, "name": "Drift", "reg_no": "1234",
                                                  "account_no": "5678901", "ledger_account_id": acc["5300"]}), 201)
    return {"aid": aid, "fy": fy, "acc": acc, "bank": bank}


def upload(client, books, data, name="kontoudtog.xlsx", **form):
    fields = {"association_id": str(books["aid"]), "bank_account_id": str(books["bank"]["id"]),
              **{k: str(v).lower() if isinstance(v, bool) else str(v) for k, v in form.items()}}
    return client.post("/bank-imports", data=fields, files={"file": (name, data, "application/octet-stream")})


def test_default_chart_is_idempotent(client, books):
    again = ok(client.post(f"/accounts/default-chart?association_id={books['aid']}"), 201)
    assert len(again) == len(books["acc"])
    assert {a["report_group"] for a in again if a["number"] == "1000"} == {"boligafgift"}


def test_bank_account_must_be_own_asset(client, books):
    r = client.post("/bank-accounts", json={"association_id": books["aid"], "name": "X",
                                            "ledger_account_id": books["acc"]["1000"]})
    assert r.status_code == 422


def test_invalid_rule_rejected(client, books):
    r = client.post("/categorization-rules", json={"association_id": books["aid"], "pattern": "(",
                                                   "account_id": books["acc"]["2100"]})
    assert r.status_code == 422


def test_owner_cannot_import(client, books):
    r = client.post("/bank-imports", data={"association_id": str(books["aid"]),
                                           "bank_account_id": str(books["bank"]["id"])},
                    files={"file": ("x.csv", b"Dato;Tekst;Bel\xc3\xb8b\n", "text/csv")},
                    headers=actor("owner", party="00000000-0000-0000-0000-000000000001"))
    assert r.status_code == 403


def test_import_without_duplicates(client, books):
    data = xlsx(JAN_FEB)
    preview = ok(upload(client, books, data, dry_run=True))
    assert preview["dry_run"] and preview["inserted"] == 0 and preview["new"] == 7
    assert preview["header_row"] == 3 and preview["columns"]["amount"] == 2
    assert ok(client.get(f"/bank-transactions?association_id={books['aid']}")) == []

    first = ok(upload(client, books, data))
    assert (first["inserted"], first["duplicates"], first["rejected"]) == (7, 0, 0)
    assert first["categorized"] == 6                               # all but "Ukendt"
    assert first["same_file_imported_before_in_batch"] is None

    again = ok(upload(client, books, data))
    assert (again["inserted"], again["duplicates"]) == (0, 7)
    assert again["same_file_imported_before_in_batch"] == first["import_batch_id"]

    # Overlapping export in another format (CSV, Danish numbers): only the new March line is added,
    # a look-alike (same amount, new text within 3 days) is flagged, and a bad row is rejected.
    csv_data = ("Bogført;Tekst;Beløb;Saldo\n"
                "27-02-2026;Totalkredit termin;-30.000,00;66.900,00\n"
                "28-02-2026;TOTALKREDIT TERMINSYDELSE;-30.000,00;36.900,00\n"
                "02-03-2026;Boligafgift 1A;4.500,00;41.400,00\n"
                "xx;Bad;1,00;\n").encode()
    third = ok(upload(client, books, csv_data, name="marts.csv"))
    assert (third["inserted"], third["duplicates"], third["rejected"]) == (2, 1, 1)
    assert third["problems"][0]["row"] == 5
    assert len(third["look_alikes"]) == 1 and third["look_alikes"][0]["existing_text"] == "Totalkredit termin"
    batches = ok(client.get(f"/bank-imports?association_id={books['aid']}"))
    assert [b["rows_inserted"] for b in batches] == [2, 0, 7]


def test_unreadable_file(client, books):
    r = upload(client, books, b"just,some\ntext,here\n", name="x.csv")
    assert r.status_code == 422 and "header" in r.json()["detail"]


def test_categorize_post_and_reports(client, books):
    aid, acc = books["aid"], books["acc"]
    txs = ok(client.get(f"/bank-transactions?association_id={aid}&status=new"))
    assert [t["text"] for t in txs] == ["Ukendt"]
    look_alike = ok(client.get(f"/bank-transactions?association_id={aid}&date_from=2026-02-28&date_to=2026-02-28"))[0]
    ok(client.patch(f"/bank-transactions/{look_alike['id']}", json={"status": "ignored",
                                                                    "notes": "duplicate of the 27th"}))
    unknown = ok(client.patch(f"/bank-transactions/{txs[0]['id']}", json={"account_id": acc["2330"]}))
    assert unknown["status"] == "categorized"
    assert client.patch(f"/bank-transactions/{txs[0]['id']}", json={"status": "categorized",
                                                                    "account_id": None}).status_code == 422

    # The mortgage payment is split: interest, fee, repayment.
    termin = next(t for t in ok(client.get(f"/bank-transactions?association_id={aid}&status=categorized"))
                  if t["text"] == "Totalkredit termin")
    bad = client.post(f"/bank-transactions/{termin['id']}/post", json={"lines": [
        {"account_id": acc["4100"], "amount": "10000"}]})
    assert bad.status_code == 422
    entry = ok(client.post(f"/bank-transactions/{termin['id']}/post", json={"lines": [
        {"account_id": acc["4100"], "amount": "20000"}, {"account_id": acc["4110"], "amount": "2000"},
        {"account_id": acc["6000"], "amount": "8000"}]}), 201)
    assert entry["source"] == "bank" and len(entry["lines"]) == 4
    assert client.post(f"/bank-transactions/{termin['id']}/post").status_code == 409

    opening = ok(client.post("/journal-entries", json={
        "association_id": aid, "entry_date": "2026-01-01", "description": "Primo", "source": "opening",
        "lines": [{"account_id": acc["5000"], "amount": "5000000"}, {"account_id": acc["5300"], "amount": "100000"},
                  {"account_id": acc["6000"], "amount": "-3000000"}, {"account_id": acc["7000"], "amount": "-100000"},
                  {"account_id": acc["7900"], "amount": "-2000000"}]}), 201)
    assert opening["voucher_no"].startswith("2026-")
    unbalanced = client.post("/journal-entries", json={
        "association_id": aid, "entry_date": "2026-01-01", "description": "x",
        "lines": [{"account_id": acc["5000"], "amount": "1"}, {"account_id": acc["5300"], "amount": "-2"}]})
    assert unbalanced.status_code == 422

    posted = ok(client.post(f"/bank-transactions/post?association_id={aid}"))
    assert posted["posted"] == 7 and posted["skipped"] == []
    assert ok(client.get(f"/bank-transactions?association_id={aid}&status=categorized")) == []

    tb = ok(client.get(f"/reports/trial-balance?association_id={aid}"))
    assert float(tb["total"]) == 0
    bank_line = next(r for r in tb["lines"] if r["account"] == "5300")
    assert float(bank_line["balance"]) == 100000 + 4500 + 6000 + 6000 - 24000 - 100 + 4500 - 30000 + 4500

    rec = ok(client.get(f"/reports/bank-reconciliation?association_id={aid}"))[0]
    assert rec["unposted"] == 0 and float(rec["statement_balance"]) == 41400
    assert float(rec["difference"]) == 41400 - float(rec["book_balance"])

    ok(client.put("/budget-lines", json={"fiscal_year_id": books["fy"]["id"], "account_id": acc["1000"],
                                        "amount": "-300000"}))
    ok(client.put("/budget-lines", json={"fiscal_year_id": books["fy"]["id"], "account_id": acc["2100"],
                                        "amount": "24000"}))
    month = ok(client.get(f"/reports/monthly?association_id={aid}&year=2026&month=2"))
    assert month["period"] == "2026-02" and month["has_budget"]
    assert month["totals"]["income_ytd"] == 4500 + 6000 + 6000 + 4500
    md = ok(client.get(f"/reports/monthly?association_id={aid}&year=2026&month=2&format=md&lang=en"))
    assert b"# Monthly report 2026-02" in md
    xl = client.get(f"/reports/monthly?association_id={aid}&year=2026&month=2&format=xlsx")
    assert xl.status_code == 200 and xl.content[:2] == b"PK"

    annual = ok(client.get(f"/reports/annual?fiscal_year_id={books['fy']['id']}&property_value=6000000"))
    assert annual["balance_difference"] == 0
    codes = {k["code"]: k["value"] for k in annual["key_figures"]}
    assert codes["H1"] == round(25500 / 160, 2)                        # residential area 70 + 90
    assert annual["tax"]["likely_taxable"] is False
    assert annual["totals"]["repayments"] == 8000
    assert any(c["code"] == "bogf-digital" for c in annual["compliance"])
    md = ok(client.get(f"/reports/annual?fiscal_year_id={books['fy']['id']}&format=md"))
    assert md.startswith("# Årsrapport".encode())


def test_ledger_is_final_and_reversal(client, books):
    aid, acc = books["aid"], books["acc"]
    entries = ok(client.get(f"/journal-entries?association_id={aid}&date_from=2026-01-05&date_to=2026-01-05"))
    insurance = entries[0]
    assert ok(client.get(f"/journal-entries/{insurance['id']}"))["voucher_no"] == insurance["voucher_no"]
    tx = next(t for t in ok(client.get(f"/bank-transactions?association_id={aid}&status=posted"))
              if t["journal_entry_id"] == insurance["id"])
    assert client.patch(f"/bank-transactions/{tx['id']}", json={"account_id": acc["2110"]}).status_code == 409

    rev = ok(client.post(f"/journal-entries/{insurance['id']}/reverse", json={"entry_date": "2026-01-31"}), 201)
    assert rev["reverses_id"] == insurance["id"] and rev["source"] == "reversal"
    assert client.post(f"/journal-entries/{insurance['id']}/reverse",
                       json={"entry_date": "2026-01-31"}).status_code == 409
    assert client.post(f"/journal-entries/{rev['id']}/reverse", json={"entry_date": "2026-01-31"}).status_code == 409
    fixed = ok(client.patch(f"/bank-transactions/{tx['id']}", json={"account_id": acc["2110"]}))
    assert fixed["status"] == "categorized"
    ok(client.post(f"/bank-transactions/{tx['id']}/post"), 201)

    # The database itself refuses changes to posted entries.
    from sqlalchemy import text

    from app.db import SessionLocal
    with SessionLocal() as db, pytest.raises(Exception, match="cannot be changed"):
        db.execute(text("UPDATE oa.journal_line SET amount = amount WHERE journal_entry_id = :e"),
                   {"e": insurance["id"]})


def test_close_year(client, books):
    aid, acc = books["aid"], books["acc"]
    fy = books["fy"]["id"]
    ok(upload(client, books, "Dato;Tekst;Beløb\n15-03-2026;Mystery;-50,00\n".encode(), name="m.csv"))
    blocked = client.post(f"/fiscal-years/{fy}/close")
    assert blocked.status_code == 409 and "1 bank lines" in blocked.text
    mystery = ok(client.get(f"/bank-transactions?association_id={aid}&status=new"))[0]
    ok(client.patch(f"/bank-transactions/{mystery['id']}", json={"status": "ignored"}))
    closed = ok(client.post(f"/fiscal-years/{fy}/close"))
    assert closed["closed"]
    assert client.post(f"/fiscal-years/{fy}/close").status_code == 409
    late = client.post("/journal-entries", json={
        "association_id": aid, "entry_date": "2026-06-01", "description": "late",
        "lines": [{"account_id": acc["2500"], "amount": "10"}, {"account_id": acc["5300"], "amount": "-10"}]})
    assert late.status_code == 409
    tb = ok(client.get(f"/reports/trial-balance?association_id={aid}&date_from=2026-01-01&date_to=2026-12-31"))
    pl = [r for r in tb["lines"] if r["kind"] in ("income", "expense")]
    assert pl and all(float(r["balance"]) == 0 for r in pl)
    annual = ok(client.get(f"/reports/annual?fiscal_year_id={fy}"))
    assert annual["balance_difference"] == 0 and annual["totals"]["result"] != 0   # closing entry not in P&L
