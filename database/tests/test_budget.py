"""Expenses organised against the budget: phasing, commitments, forecast, roll-up, breakdowns."""

from decimal import Decimal

import pytest

from test_api import ok

D = Decimal


@pytest.fixture(scope="module")
def books(client):
    a = ok(client.post("/associations", json={"name": "E/F Budget"}), 201)
    fy = ok(client.post("/fiscal-years", json={"association_id": a["id"], "label": "2026",
                                                "start_date": "2026-01-01", "end_date": "2026-12-31"}), 201)
    fy2 = ok(client.post("/fiscal-years", json={"association_id": a["id"], "label": "2027",
                                                 "start_date": "2027-01-01", "end_date": "2027-12-31"}), 201)
    acc = {}
    for number, name, kind, parent in [("1010", "Fællesudgifter", "income", None),
                                       ("2000", "Driftsudgifter", "expense", None),
                                       ("2110", "Forsikring", "expense", "2000"),
                                       ("2400", "Vedligeholdelse", "expense", "2000"),
                                       ("2500", "Snerydning", "expense", "2000")]:
        acc[number] = ok(client.post("/accounts", json={
            "association_id": a["id"], "number": number, "name": name, "kind": kind,
            "parent_id": acc[parent]["id"] if parent else None}), 201)
    sup = ok(client.post("/counterparties", json={"association_id": a["id"], "name": "Byg ApS"}), 201)
    ins = ok(client.post("/counterparties", json={"association_id": a["id"], "name": "Forsikring A/S",
                                                   "kind": "insurer"}), 201)
    cc = ok(client.post("/cost-centers", json={"association_id": a["id"], "code": "TAG",
                                                "name": "Tagprojekt"}), 201)
    return {"a": a, "fy": fy, "fy2": fy2, "acc": acc, "sup": sup, "ins": ins, "cc": cc}


def test_budget_with_phasing(client, books):
    fy, acc = books["fy"], books["acc"]
    # Snow clearing: only in winter months.
    winter = ["3000", "3000", "1000", "0", "0", "0", "0", "0", "0", "0", "1000", "2000"]
    body = {"lines": [
        {"account_id": acc["1010"]["id"], "amount": "120000"},
        {"account_id": acc["2110"]["id"], "amount": "36500", "notes": "Police 2026"},
        {"account_id": acc["2400"]["id"], "amount": "50000"},
        {"account_id": acc["2500"]["id"], "amount": "10000", "periods": winter}]}
    bad = {"lines": [{"account_id": acc["2500"]["id"], "amount": "10001", "periods": winter}]}
    assert client.put(f"/fiscal-years/{fy['id']}/budget", json=bad).status_code == 422
    out = ok(client.put(f"/fiscal-years/{fy['id']}/budget", json=body))
    assert out["months"] == 12
    assert (D(out["total_income"]), D(out["total_expense"]), D(out["result"])) == (120000, 96500, 23500)
    snow = next(l for l in out["lines"] if l["account_id"] == acc["2500"]["id"])
    assert [D(p) for p in snow["periods"]] == [D(p) for p in winter]

    # replace=true drops lines not given
    tmp = ok(client.put(f"/fiscal-years/{fy['id']}/budget", json={
        "lines": [{"account_id": acc["1010"]["id"], "amount": "1"}], "replace": False}))
    assert len(tmp["lines"]) == 4
    ok(client.put(f"/fiscal-years/{fy['id']}/budget", json=body))


def test_budget_report(client, books):
    a, fy, acc, cc = books["a"], books["fy"], books["acc"], books["cc"]
    # Insurance paid in full in January (no VAT); maintenance invoices with 25 % VAT, which is a
    # cost because the association is not VAT-registered.
    ok(client.post("/invoices", json={
        "association_id": a["id"], "counterparty_id": books["ins"]["id"], "invoice_no": "P-1",
        "issue_date": "2026-01-10", "amount_excl_vat": "38000", "vat_amount": "0",
        "lines": [{"account_id": acc["2110"]["id"], "amount_excl_vat": "38000", "vat_amount": "0"}]}), 201)
    wo = ok(client.post("/work-orders", json={
        "association_id": a["id"], "ref": "WO-2026-001", "type": "maintenance", "title": "Tagrender",
        "status": "approved", "est_cost": "30000", "account_id": acc["2400"]["id"], "payer": "association",
        "received_date": "2026-03-01"}), 201)
    ok(client.post("/invoices", json={
        "association_id": a["id"], "counterparty_id": books["sup"]["id"], "invoice_no": "B-1",
        "issue_date": "2026-04-15", "amount_excl_vat": "8000", "work_order_id": wo["id"],
        "lines": [{"account_id": acc["2400"]["id"], "amount_excl_vat": "8000", "cost_center_id": cc["id"]}]}), 201)
    ok(client.post("/invoices", json={
        "association_id": a["id"], "counterparty_id": books["sup"]["id"], "invoice_no": "B-2",
        "issue_date": "2026-02-01", "amount_excl_vat": "4000",
        "lines": [{"account_id": acc["2400"]["id"], "amount_excl_vat": "4000"}]}), 201)
    cancelled = ok(client.post("/invoices", json={
        "association_id": a["id"], "counterparty_id": books["sup"]["id"], "invoice_no": "B-3",
        "issue_date": "2026-02-01", "amount_excl_vat": "999", "status": "cancelled",
        "lines": [{"account_id": acc["2400"]["id"], "amount_excl_vat": "999"}]}), 201)
    assert cancelled["status"] == "cancelled"

    r = ok(client.get(f"/fiscal-years/{fy['id']}/budget-report?as_of=2026-06-30"))
    rows = {x["number"]: x for x in r["rows"]}
    assert r["as_of"] == "2026-06-30" and D(r["elapsed"]) == D("0.4959")      # 181 / 365

    ins = rows["2110"]
    assert D(ins["budget_to_date"]) == D("18100.00")                          # 36500 * 181/365
    assert D(ins["actual"]) == 38000 and ins["status"] == "over"
    assert D(ins["forecast"]) == 38000 and D(ins["forecast_variance"]) == -1500

    maint = rows["2400"]
    assert D(maint["actual"]) == D("15000.00")                                # (8000 + 4000) * 1.25
    assert D(maint["committed"]) == D("20000.00")                             # 30000 - 10000 invoiced
    assert maint["commitments"][0]["ref"] == "WO-2026-001"
    assert D(maint["available"]) == D("15000.00")
    assert maint["status"] == "ok"                                            # 35000 < 0.9 * 50000
    # forecast = actual + max(committed, budget - max(actual, budget to date))
    assert D(maint["budget_to_date"]) == D("24794.54")  # sum of the rounded monthly amounts
    assert D(maint["forecast"]) == D("40205.46")                              # 15000 + 25205.46

    snow = rows["2500"]
    assert D(snow["budget_to_date"]) == 7000 and D(snow["actual"]) == 0

    group = rows["2000"]
    assert group["is_group"] and group["level"] == 0 and rows["2110"]["level"] == 1
    assert D(group["budget"]) == 96500
    assert D(group["actual"]) == D(ins["actual"]) + D(maint["actual"])
    assert D(group["forecast"]) == D("81205.46")                              # 38000 + 40205.46 + 3000
    assert group["status"] == "ok"

    inc = rows["1010"]
    assert D(inc["actual"]) == 0 and inc["status"] == "short"

    flagged = ok(client.get(f"/fiscal-years/{fy['id']}/budget-report?as_of=2026-06-30&only_flagged=true"))
    assert {x["number"] for x in flagged["rows"]} == {"1010", "2110"}

    # Warning threshold
    w = ok(client.get(f"/fiscal-years/{fy['id']}/budget-report?as_of=2026-06-30&warn_at=0.5"))
    assert {x["number"]: x for x in w["rows"]}["2400"]["status"] == "warning"


def test_monthly_and_expense_breakdown(client, books):
    fy, acc = books["fy"], books["acc"]
    monthly = {r["number"]: r for r in ok(client.get(f"/fiscal-years/{fy['id']}/budget-report/monthly"))}
    snow = monthly["2500"]["months"]
    assert [m["month"] for m in snow][:2] == ["2026-01", "2026-02"]
    assert D(snow[0]["budget"]) == 3000 and D(snow[-1]["cumulative_budget"]) == 10000
    ins = monthly["2110"]["months"]
    assert sum(D(m["budget"]) for m in ins) == D("36500")                    # even phasing sums exactly
    assert D(ins[0]["actual"]) == 38000 and D(ins[-1]["cumulative_actual"]) == 38000

    by_acc = ok(client.get(f"/fiscal-years/{fy['id']}/expenses?group_by=account"))
    assert [g["key"] for g in by_acc] == ["2110", "2400"]
    assert D(by_acc[1]["cost"]) == D("15000.00") and D(by_acc[1]["vat_amount"]) == D("3000.00")
    assert by_acc[1]["invoices"] == 2
    assert sum(D(g["share"]) for g in by_acc) == 1

    by_cc = {g["key"]: g for g in ok(client.get(f"/fiscal-years/{fy['id']}/expenses?group_by=cost_center"))}
    assert D(by_cc["TAG"]["cost"]) == D("10000.00") and by_cc[None]["label"] == "Uden omkostningssted"
    by_wo = ok(client.get(f"/fiscal-years/{fy['id']}/expenses?group_by=work_order"
                          f"&account_id={acc['2400']['id']}"))
    assert {g["key"] for g in by_wo} == {"WO-2026-001", None}
    by_month = ok(client.get(f"/fiscal-years/{fy['id']}/expenses?group_by=month&date_to=2026-03-31"))
    assert {g["key"] for g in by_month} == {"2026-01", "2026-02"}


def test_roll_forward(client, books):
    fy, fy2, acc = books["fy"], books["fy2"], books["acc"]
    body = {"source_fiscal_year_id": fy["id"], "inflation_rate": "0.03", "round_to": "100",
            "account_rates": {str(acc["2110"]["id"]): "0.10"}}
    out = ok(client.post(f"/fiscal-years/{fy2['id']}/budget/roll-forward", json=body), 201)
    lines = {l["number"]: D(l["amount"]) for l in out["lines"]}
    assert lines == {"1010": 123600, "2110": 40200, "2400": 51500, "2500": 10300}
    assert client.post(f"/fiscal-years/{fy2['id']}/budget/roll-forward", json=body).status_code == 409

    from_actual = ok(client.post(f"/fiscal-years/{fy2['id']}/budget/roll-forward", json={
        "source_fiscal_year_id": fy["id"], "basis": "actual", "replace": True}), 201)
    # Accounts budgeted but without actuals are kept, at zero.
    assert {l["number"]: D(l["amount"]) for l in from_actual["lines"]} == {
        "1010": 0, "2110": 38000, "2400": 15000, "2500": 0}
