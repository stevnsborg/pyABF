"""Reports, key figures, health signals, Danish rules, guidance and the CLI."""

import io
import json
import urllib.error
from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from pyabf import CommercialUnit, CooperativeUnit, HousingCooperative, Loan
from pyabf.bookkeeping import (
    DEFAULT_CHART,
    RULES,
    KeyFigureInputs,
    Ledger,
    annual_report,
    assess,
    assess_corporate_tax,
    cli,
    compliance_checks,
    compute_key_figures,
    guide,
    monthly_report,
    normalize_postings,
)
from pyabf.bookkeeping.danish_rules import digital_bookkeeping_required, retention_until, rule
from pyabf.bookkeeping.guidance import TOPICS
from pyabf.bookkeeping.health import level_of
from pyabf.bookkeeping.reports import fiscal_year_start, fmt_amount

openpyxl = pytest.importorskip("openpyxl")


# --- a small two-year ledger ------------------------------------------------------------------------

def make_ledger() -> Ledger:
    led = Ledger(DEFAULT_CHART)
    led.open_balances(date(2025, 1, 1), {"5000": 10_000_000, "5300": 400_000, "6000": -6_000_000,
                                         "7100": -200_000, "7000": -100_000})
    for year in (2025, 2026):
        for m in range(1, 13):
            if year == 2026 and m > 3:
                break
            d = date(year, m, 5)
            led.post(d, "Boligafgift", [("5300", 45_000), ("1000", -45_000)])
            led.post(d, "Leje erhverv", [("5300", 8_000), ("1110", -8_000)])
            led.post(date(year, m, 10), "El", [("2200", 1_500), ("5300", -1_500)])
            if m % 3 == 0:
                led.post(date(year, m, 28), "Termin", [("4100", 40_000), ("6000", 20_000), ("5300", -60_000)])
        led.post(date(year, 1, 15), "Forsikring", [("2100", 60_000), ("5300", -60_000)])
        led.post(date(year, 2, 20), "Tagreparation", [("2500", 90_000), ("5300", -90_000)])
        if year == 2025:
            led.post(date(2025, 12, 31), "Afskrivning", [("2800", 20_000), ("5100", -20_000)])
            led.post(date(2025, 6, 1), "Genopretning", [("2600", 50_000), ("5300", -50_000)])
    return led


BUDGET = {"1000": -540_000, "1110": -96_000, "2100": 60_000, "2200": 18_000, "2500": 40_000, "4100": 160_000,
          "6000": 80_000}


@pytest.fixture(scope="module")
def postings():
    return make_ledger().postings()


# --- formatting and helpers -----------------------------------------------------------------------------

def test_fmt_and_fiscal_year():
    assert fmt_amount(1234567.8) == "1.234.568" and fmt_amount(1234567.8, "en") == "1,234,568"
    assert fmt_amount(-0.2) == "0" and fmt_amount(None) == "" and fmt_amount(float("nan")) == ""
    assert fmt_amount(2.5, decimals=2) == "2,50"
    assert fiscal_year_start(2026, 3, 7) == date(2025, 7, 1) and fiscal_year_start(2026, 8, 7) == date(2026, 7, 1)
    with pytest.raises(ValueError, match="amount"):
        normalize_postings(pd.DataFrame({"date": [], "account": []}))
    empty = normalize_postings(pd.DataFrame({"date": [], "account": [], "amount": []}))
    assert list(empty.columns) == ["date", "account", "amount", "voucher", "text", "source"]


# --- monthly -------------------------------------------------------------------------------------------

def test_monthly_report(postings, tmp_path):
    r = monthly_report(DEFAULT_CHART, postings, 2026, 2, budget=BUDGET, association="AB Test",
                       budget_profile={"2100": [1] + [0] * 11}, uncategorized=3, unposted=0)
    assert r.period == "2026-02" and r.fiscal_start == date(2026, 1, 1) and r.has_budget
    line = r.lines.set_index("account")
    assert line.loc["1000", "month"] == 45_000 and line.loc["1000", "ytd"] == 90_000
    assert line.loc["2100", "budget_ytd"] == 60_000 and line.loc["2100", "flag"] == ""
    assert line.loc["2500", "flag"] == "over" and pytest.approx(line.loc["2500", "variance"]) == 90_000 - 40_000 / 6
    assert "6000" not in line.index                                  # balance accounts are not P&L lines
    assert list(r.flagged["account"]) == ["2500"]
    assert r.totals["income_month"] == 53_000
    assert r.totals["result_ytd"] == r.totals["income_ytd"] - r.totals["expense_ytd"]
    assert r.largest.iloc[0]["account"] == "2500"
    assert {s.code for s in r.signals} >= {"liquidity_months", "expense_variance_pct", "uncategorized"}
    groups = r.groups.set_index("group")
    assert groups.loc["vedligehold_loebende", "variance"] > 0
    md = r.to_markdown()
    assert "AB Test" in md and "Tagreparation" in md and "Forsikringer" in md
    assert "Insurance" in r.to_markdown("en")
    d = r.to_dict()
    json.dumps(d)
    assert d["period"] == "2026-02"
    data = r.to_excel(tmp_path / "m.xlsx")
    assert data[:2] == b"PK" and (tmp_path / "m.xlsx").exists()
    wb = openpyxl.load_workbook(io.BytesIO(r.to_excel(lang="en")))
    assert len(wb.sheetnames) >= 3


def test_monthly_without_budget_and_errors(postings):
    r = monthly_report(DEFAULT_CHART, postings, 2026, 3)
    assert not r.has_budget and r.lines["flag"].eq("").all()
    assert r.lines.set_index("account").loc["1000", "forecast"] == 45_000 * 12
    assert "budget" in r.to_markdown().lower()
    with pytest.raises(ValueError, match="month"):
        monthly_report(DEFAULT_CHART, postings, 2026, 13)
    with pytest.raises(ValueError, match="12 weights"):
        monthly_report(DEFAULT_CHART, postings, 2026, 2, budget=BUDGET, budget_profile={"2100": [1, 2]})
    with pytest.raises(ValueError, match="9999"):
        monthly_report(DEFAULT_CHART, postings, 2026, 2, budget={"9999": 1})
    empty = monthly_report(DEFAULT_CHART, pd.DataFrame({"date": [], "account": [], "amount": []}), 2026, 1)
    assert len(empty.lines) == 0 and empty.to_markdown()


def test_monthly_fiscal_year_not_calendar(postings):
    r = monthly_report(DEFAULT_CHART, postings, 2026, 2, budget=BUDGET, fiscal_start_month=7)
    assert r.fiscal_start == date(2025, 7, 1)
    assert r.lines.set_index("account").loc["1000", "ytd"] == 45_000 * 8


def test_monthly_under_budget_income(postings):
    budget = {**BUDGET, "1000": -900_000, "2500": 1_000_000}
    r = monthly_report(DEFAULT_CHART, postings, 2026, 3, budget=budget)
    flags = r.lines.set_index("account")["flag"]
    assert flags["1000"] == "under" and flags["2500"] == ""
    codes = {s.code: s for s in r.signals}
    assert codes["expense_variance_pct"].level == "ok" and "under" in codes["expense_variance_pct"].message("en")


# --- annual --------------------------------------------------------------------------------------------

def test_annual_report_full(postings, tmp_path):
    inputs = KeyFigureInputs(2000, residential_let_area_m2=100, commercial_let_area_m2=150,
                             property_value=12_000_000, maintenance_plan=False)
    r = annual_report(DEFAULT_CHART, postings, date(2025, 1, 1), date(2025, 12, 31), budget=BUDGET,
                      next_budget={**BUDGET, "2500": 100_000}, key_inputs=inputs, association="AB Test",
                      arrears=5_000, bank_statement_balance=1.0)
    t = r.totals
    assert t["income"] == 12 * 53_000
    assert t["expenses"] == 60_000 + 90_000 + 50_000 + 12 * 1_500 + 160_000 + 20_000
    assert t["repayments"] == 80_000 and t["depreciation"] == 20_000
    assert t["cash_result"] == t["result"] + 20_000 - 80_000
    assert t["result_budget"] == t["income_budget"] - t["expenses_budget"] and "income_prior" not in t
    assert abs(r.balance_difference) < 0.01
    bs = r.balance_sheet
    assert bs[bs["row"] == "total"]["amount"].round(2).nunique() == 1        # assets = equity + liabilities
    assert r.label == "2025" and r.key_figures is not None
    kf = r.key_figures
    assert kf.value("H1") == round(540_000 / 2000, 2) and kf.value("H2") == round(96_000 / 150, 2)
    assert kf.value("J (i år)") is not None and kf.value("J (sidste år)") is None
    assert kf.value("F2") == 12_000_000
    codes = {c.code: c for c in r.compliance}
    assert codes["bankafstemning"].status == "todo" and codes["vedligeholdelsesplan"].status == "todo"
    assert codes["nogle-noter"].status == "todo" and codes["bogf-loebende"].status == "ok"
    assert "bogf-digital" not in codes
    assert r.tax.likely_taxable and 0 < r.tax.letting_share < 1
    assert set(r.budget["group"]) >= {"boligafgift", "vedligehold_loebende"}
    assert r.budget.set_index("group").loc["vedligehold_loebende", "change"] == 60_000
    signals = {s.code: s for s in r.signals}
    assert signals["arrears_pct"].value == pytest.approx(5_000 / 540_000 * 100)
    md = r.to_markdown()
    for text in ("AB Test", "Resultatopgørelse", "Balance", "Nøgleoplysninger", "SEL"):
        assert text in md, text
    assert "Balance sheet" in r.to_markdown("en")
    json.dumps(r.to_dict())
    assert r.to_excel(tmp_path / "a.xlsx")[:2] == b"PK"


def test_annual_report_second_year_and_minimal(postings):
    r = annual_report(DEFAULT_CHART, postings, date(2026, 1, 1), date(2026, 12, 31), uncategorized=2, unposted=1)
    assert r.totals["income_prior"] == 12 * 53_000 and r.key_figures is None
    assert r.accounts["prior"].notna().all()
    codes = {c.code: c for c in r.compliance}
    assert codes["bogf-digital"].status == "info" and codes["bogf-loebende"].status == "todo"
    assert "KeyFigureInputs" in codes["nogle-noter"].text_da
    assert r.budget.empty
    assert r.to_markdown()
    r2 = annual_report(DEFAULT_CHART, postings, date(2025, 7, 1), date(2026, 6, 30), label="25/26")
    assert r2.label == "25/26"
    r3 = annual_report(DEFAULT_CHART, postings, date(2025, 7, 1), date(2026, 6, 30))
    assert r3.label == "2025/2026"


def test_annual_report_unbalanced_and_no_letting():
    p = pd.DataFrame({"date": [date(2026, 1, 1)] * 2, "account": ["5300", "1000"], "amount": [100.0, -50.0]})
    r = annual_report(DEFAULT_CHART, p, date(2026, 1, 1), date(2026, 12, 31))
    assert r.compliance[0].code == "balance" and abs(r.balance_difference) == 50
    assert not r.tax.likely_taxable


# --- key figures ----------------------------------------------------------------------------------------

def test_key_figure_inputs():
    with pytest.raises(ValueError, match="share_area"):
        KeyFigureInputs(0)
    with pytest.raises(ValueError):
        KeyFigureInputs(10, principle="guess")  # type: ignore[arg-type]
    k = KeyFigureInputs(100, residential_let_area_m2=10, commercial_let_area_m2=5)
    assert k.area_total == 115 and k.letting_area_m2 == 15
    assert KeyFigureInputs(100, total_area_m2=200).area_total == 200


def test_key_figure_inputs_from_cooperative():
    coop = HousingCooperative(name="T", units=[CooperativeUnit("A", area=60, rooms=2),
                                               CooperativeUnit("B", area=40, rooms=1, is_rental=True),
                                               CommercialUnit("C", area=100, rooms=1, is_rental=True)])
    k = KeyFigureInputs.from_cooperative(coop, principle="anskaffelsespris")
    assert (k.share_area_m2, k.residential_let_area_m2, k.commercial_let_area_m2, k.area_total) == (60, 40, 100, 200)
    assert k.principle == "anskaffelsespris" and k.debt_market_value is None
    coop.loans = [Loan("L", principal=1_000_000, interest_rate=0.02, bond_price=90)]
    assert KeyFigureInputs.from_cooperative(coop).debt_market_value == coop.total_debt_market_value


def test_compute_key_figures():
    inputs = KeyFigureInputs(1000, adopted_share_value_per_m2=5_000, debt_market_value=3_900_000)
    kf = compute_key_figures(inputs, boligafgift=500_000, residential_rent=0, commercial_rent=0,
                             results_before_repayments=[None, 10_000, 20_000],
                             maintenance_ongoing=[None, None, 30_000], maintenance_restoration=[None, 5_000, None],
                             repayments=[1, 2, 3], property_book_value=0, current_assets=100_000,
                             mortgage_debt=4_000_000, other_liabilities=0, reserves=0)
    assert kf.value("K1") == 5_000 and kf.get("K1").note == "vedtaget"
    assert kf.value("F4") is None and kf.value("F2/m²") == 0
    assert kf.value("H2") is None and "erhvervsareal" in kf.get("H2").note
    assert kf.value("M3 (forrige år)") is None and kf.value("M3 (sidste år)") == 5
    assert kf.get("P").note == "" and kf.get("NOPE") is None and kf.value("NOPE") is None
    assert "F4" in kf.missing and "F1" in kf.missing
    frame = kf.to_frame("en")
    assert list(frame.columns) == ["code", "label", "value", "unit", "note"]
    assert kf.get("K1").label("en") == "Share value"


# --- health ----------------------------------------------------------------------------------------------

def test_health():
    assert level_of("liquidity_months", 7) == "ok" and level_of("liquidity_months", 4) == "watch"
    assert level_of("liquidity_months", 2) == "act" and level_of("arrears_pct", 5) == "act"
    assert level_of("arrears_pct", 2) == "watch" and level_of("arrears_pct", 0) == "ok"
    sig = assess({"liquidity_months": 2.0, "arrears_pct": 0.0, "unposted": None})
    assert [s.code for s in sig] == ["liquidity_months", "arrears_pct"]
    assert sig[0].advice() and sig[0].advice("en") and sig[1].advice() == ""
    assert "2,0" in sig[0].message() and "2.0" in sig[0].message("en").replace(",", ".")
    assert assess({"liquidity_months": 4}, {"liquidity_months": (3, 1)})[0].level == "ok"
    with pytest.raises(KeyError, match="Unknown"):
        assess({"magic": 1})
    below = assess({"income_variance_pct": -4.0})[0]
    assert below.level == "ok" and "over budget" in below.message("en")


# --- Danish rules ------------------------------------------------------------------------------------------

def test_rules_and_tax():
    assert rule("sel-1-6").code == "sel-1-6" and len(RULES) >= 8
    with pytest.raises(KeyError, match="No rule"):
        rule("nope")
    none = assess_corporate_tax(letting_income=0, common_costs=100)
    assert not none.likely_taxable and none.estimated_tax == 0 and none.notes("en")
    by_area = assess_corporate_tax(letting_income=100_000, common_costs=400_000, letting_only_costs=5_000,
                                   letting_area_m2=100, total_area_m2=1000, commercial_income=50_000)
    assert by_area.letting_share == 0.1 and by_area.deductible_costs == 45_000
    assert by_area.taxable_income == 55_000 and by_area.estimated_tax == pytest.approx(55_000 * 0.22)
    assert any("§ 51" in n for n in by_area.notes()) and any("area" in n for n in by_area.notes("en"))
    loss = assess_corporate_tax(letting_income=10_000, common_costs=400_000, total_income=100_000,
                                vat_registered=True)
    assert loss.letting_share == 0.1 and loss.estimated_tax == 0
    assert any("§ 12" in n for n in loss.notes()) and not any("§ 51" in n for n in loss.notes())
    assert assess_corporate_tax(letting_income=10, common_costs=0).letting_share == 1.0


def test_bookkeeping_act():
    assert not digital_bookkeeping_required(date(2025, 1, 1), None)
    assert digital_bookkeeping_required(date(2026, 1, 1), None)
    assert not digital_bookkeeping_required(date(2026, 1, 1), (100_000, 200_000))
    assert digital_bookkeeping_required(date(2026, 1, 1), (100_000, 400_000))
    assert retention_until(date(2026, 12, 31)) == date(2031, 12, 31)
    assert retention_until(date(2024, 2, 29)) == date(2029, 2, 28)
    items = compliance_checks(fiscal_year_start=date(2026, 1, 1), fiscal_year_end=date(2026, 12, 31),
                              turnover=1_000_000, unbalanced_bank=True, key_figures_missing=["F1"],
                              has_maintenance_plan=True)
    codes = [i.code for i in items]
    assert "bankafstemning" in codes and "vedligeholdelsesplan" not in codes
    assert items[0].text("en") != items[0].text()


# --- guidance ------------------------------------------------------------------------------------------------

def test_guide():
    listing = guide()
    assert all(t in listing for t in TOPICS)
    for topic in TOPICS:
        assert guide(topic).strip()
    assert "SEL" in guide("rules")
    with pytest.raises(KeyError, match="Unknown topic"):
        guide("nope")


# --- CLI --------------------------------------------------------------------------------------------------------

def write_xlsx(path, rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Dato", "Tekst", "Beløb", "Saldo"])
    for r in rows:
        ws.append(list(r))
    wb.save(path)


def test_cli_books_flow(tmp_path, capsys):
    books = tmp_path / "books"
    assert cli.main(["init", str(books), "--year", "2026"]) == 0
    assert "Books folder ready" in capsys.readouterr().out
    (books / "budget-2026.csv").write_text("account,amount\n1000,-540000\n2100,60000\n", encoding="utf-8")
    f = tmp_path / "jan.xlsx"
    write_xlsx(f, [("02-01-2026", "Boligafgift", 45000, 145000), ("10-01-2026", "Tryg forsikring", -60000, 85000),
                   ("15-01-2026", "Mystery", -100, 84900)])
    assert cli.main(["preview", str(f), "--rows", "1"]) == 0
    out = capsys.readouterr().out
    assert "3 transactions" in out and "header on row 1" in out
    assert cli.main(["import", str(f), "--books", str(books), "--dry-run"]) == 0
    assert cli.main(["import", str(f), "--books", str(books)]) == 0
    assert cli.main(["import", str(f), "--books", str(books)]) == 0
    assert "3 already imported" in capsys.readouterr().out
    assert cli.main(["uncategorized", "--books", str(books)]) == 0
    assert "Mystery" in capsys.readouterr().out
    (books / "rules.csv").write_text("pattern,account\nmystery,2330\n", encoding="utf-8")
    assert cli.main(["categorize", "--books", str(books)]) == 0
    assert "1 lines got an account" in capsys.readouterr().out

    assert cli.main(["monthly", "--books", str(books), "--month", "2026-01", "--name", "AB X"]) == 0
    assert "AB X" in capsys.readouterr().out
    for suffix in ("md", "xlsx", "json"):
        out = tmp_path / f"m.{suffix}"
        assert cli.main(["monthly", "--books", str(books), "--month", "2026-01", "-o", str(out), "--lang", "en"]) == 0
        assert out.exists()
    json.loads((tmp_path / "m.json").read_text())
    budget = tmp_path / "b.csv"
    budget.write_text("account,amount\n2100,1\n", encoding="utf-8")
    assert cli.main(["monthly", "--books", str(books), "--month", "2026-01", "--budget", str(budget)]) == 0
    assert cli.main(["annual", "--books", str(books), "--year", "2026", "--share-area", "2000",
                     "--commercial-let-area", "100", "--maintenance-plan", "--arrears", "0", "--bank-balance",
                     "84900", "--budget", str(budget), "--next-budget", str(budget), "-o",
                     str(tmp_path / "a.md")]) == 0
    assert "Nøgleoplysninger" in (tmp_path / "a.md").read_text()
    assert cli.main(["annual", "--books", str(books), "--year", "2026"]) == 0
    capsys.readouterr()


def test_cli_errors_and_text_commands(tmp_path, capsys):
    bad = tmp_path / "bad.csv"
    bad.write_text("Dato;Beløb\nxx;1\n01-01-2026;2\n", encoding="utf-8")
    assert cli.main(["preview", str(bad)]) == 1
    assert "row 2" in capsys.readouterr().out
    books = tmp_path / "b"
    cli.main(["init", str(books)])
    assert cli.main(["import", str(bad), "--books", str(books)]) == 1
    assert cli.main(["import", str(bad)]) == 2
    assert cli.main(["import", str(bad), "--api", "http://x"]) == 2
    assert cli.main(["preview", str(tmp_path / "none.xlsx")]) == 1
    assert "error:" in capsys.readouterr().err
    assert cli.main(["guide"]) == 0 and "Topics" in capsys.readouterr().out
    assert cli.main(["guide", "tax"]) == 0
    assert cli.main(["guide", "nope"]) == 2
    assert cli.main(["rules"]) == 0 and "SEL" in capsys.readouterr().out


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_cli_api_import(tmp_path, capsys, monkeypatch):
    f = tmp_path / "x.csv"
    f.write_text("Dato;Beløb\n01-01-2026;2\n", encoding="utf-8")
    seen = {}

    def fake_urlopen(req, timeout):
        seen["url"], seen["body"], seen["headers"] = req.full_url, req.data, dict(req.header_items())
        return _Resp(json.dumps({"inserted": 1, "duplicates": 0}).encode())

    monkeypatch.setattr(cli.urllib.request, "urlopen", fake_urlopen)
    args = ["import", str(f), "--api", "http://api/", "--association-id", "1", "--bank-account-id", "2",
            "--sheet", "Ark1", "--dry-run"]
    assert cli.main(args) == 0
    assert seen["url"] == "http://api/bank-imports" and b'name="dry_run"\r\n\r\ntrue' in seen["body"]
    assert b'name="sheet"' in seen["body"] and seen["headers"]["X-actor-role"] == "board"
    assert '"inserted": 1' in capsys.readouterr().out

    def refuse(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(b"no"))

    monkeypatch.setattr(cli.urllib.request, "urlopen", refuse)
    assert cli.main(args) == 1
    assert "403" in capsys.readouterr().err


def test_decimal_money_in_ledger_matches_report():
    led = Ledger(DEFAULT_CHART)
    led.post(date(2026, 1, 1), "x", [("2500", Decimal("0.10")), ("5300", Decimal("-0.10"))])
    r = monthly_report(DEFAULT_CHART, led.postings(), 2026, 1)
    assert r.totals["expense_month"] == pytest.approx(0.10)


def test_edge_cases(tmp_path):
    from pyabf.bookkeeping import ColumnMap, LocalBooks, read_transactions

    with pytest.raises(ValueError, match="Unknown field"):
        ColumnMap.from_names(["Dato"], {"when": "Dato"})
    assert read_transactions(b"Dato;Bel\xc3\xb8b\n", filename="e.csv").date_range is None
    # leap-day fiscal year: prior year ends on 28 February
    p = pd.DataFrame({"date": [date(2024, 2, 29)] * 2, "account": ["5300", "1000"], "amount": [100.0, -100.0]})
    r = annual_report(DEFAULT_CHART, p, date(2024, 2, 29), date(2025, 2, 28))
    assert r.totals["income"] == 100
    # unbalanced books show the difference in the Markdown; key figures go to Excel
    bad = pd.DataFrame({"date": [date(2026, 1, 1)] * 2, "account": ["5300", "1000"], "amount": [100.0, -50.0]})
    r = annual_report(DEFAULT_CHART, bad, date(2026, 1, 1), date(2026, 12, 31), key_inputs=KeyFigureInputs(100))
    assert "50,00" in r.to_markdown()
    assert r.to_excel()[:2] == b"PK"
    items = compliance_checks(fiscal_year_start=date(2025, 1, 1), fiscal_year_end=date(2025, 12, 31), turnover=1)
    assert [i.code for i in items] == ["bogf-opbevaring", "bogf-loebende"]
    # look-alikes and rules that match nothing in a books folder
    books = LocalBooks.init(tmp_path / "b", 2026)
    (tmp_path / "1.csv").write_text("Dato;Tekst;Beløb\n02-01-2026;Termin A;-100\n", encoding="utf-8")
    (tmp_path / "2.csv").write_text("Dato;Tekst;Beløb\n03-01-2026;Termin B;-100\n", encoding="utf-8")
    books.import_file(tmp_path / "1.csv")
    s = books.import_file(tmp_path / "2.csv")
    assert s.look_alikes and "look-alike" in s.format()
    assert books.recategorize() == 0
