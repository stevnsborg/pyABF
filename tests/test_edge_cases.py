"""Error paths and branches not exercised by the module-level tests."""

import io
import urllib.error
import urllib.request

import pandas as pd
import pytest

from pyabf import (
    AccountEntry,
    AnnualReport,
    Budget,
    BudgetCategory,
    BudgetLineItem,
    BudgetTracker,
    CategoryType,
    CooperativeUnit,
    HousingCooperative,
    Loan,
    ShareCalculation,
)
from pyabf._validation import check_choice, check_range, unique
from pyabf.budget import AccountMapping, BalanceSheetRow, _increment_fiscal_year
from pyabf.ois import OISClient, OISError
from pyabf.valuation import (
    DCFModel,
    ModernizationPlan,
    MonteCarloResult,
    ParameterDistribution,
)
from pyabf.valuation.monte_carlo import draw_samples, make_rng
from tests.test_monte_carlo import _assumptions, _coop


class TestValidation:
    def test_check_choice(self):
        check_choice("x", "a", ("a", "b"))
        with pytest.raises(ValueError, match="x must be one of"):
            check_choice("x", "c", ("a", "b"))

    def test_check_range(self):
        check_range("x", 5, 0, 10)
        check_range("x", 5)
        with pytest.raises(ValueError, match=">= 0"):
            check_range("x", -1, 0)
        with pytest.raises(ValueError, match="<= 10"):
            check_range("x", 11, high=10)

    def test_unique(self):
        unique("x", ["a", "b"])
        with pytest.raises(ValueError, match="a"):
            unique("x", ["a", "b", "a"])


class TestShares:
    def test_negative_buffer(self):
        with pytest.raises(ValueError, match="buffer"):
            ShareCalculation(1, 0, 0, 0, 0, 100, buffer=-1)

    def test_no_owned_area(self):
        calc = ShareCalculation(1_000_000, 0, 0, 0, 0, 0)
        assert calc.price_per_sqm == 0.0
        assert calc.share_value(50) == 0.0

    def test_share_value(self):
        calc = ShareCalculation(1_000_000, 0, 0, 0, 0, 100)
        assert calc.share_value(50) == pytest.approx(500_000)


class TestLoan:
    @pytest.mark.parametrize("kw", [{"payments_per_year": 0}, {"term_years": -1},
                                    {"interest_only_years": -1}])
    def test_invalid(self, kw):
        with pytest.raises(ValueError):
            Loan("L", principal=1, **kw)

    def test_first_year_of_empty_schedule_is_zero(self):
        row = Loan("L", principal=0, term_years=0).first_year()
        assert (row == 0).all() and "principal_payment" in row.index

    def test_balance_after_years(self):
        loan = Loan("L", principal=1_200_000, term_years=10)
        assert loan.balance_after_years(0) == 1_200_000
        assert loan.balance_after_years(10) == pytest.approx(0, abs=1e-6)
        with pytest.raises(ValueError):
            loan.balance_after_years(-1)
        with pytest.raises(ValueError, match="outside"):
            loan.balance_after_years(11)

    def test_totals(self):
        loan = Loan("L", principal=1_000_000, interest_rate=0.04, term_years=10)
        assert loan.total_payments() == pytest.approx(1_000_000 + loan.total_interest())
        assert loan.total_interest() > 0


class TestBudgetBranches:
    @pytest.fixture
    def tracker(self):
        income = BudgetCategory("inc", "Income", CategoryType.INCOME)
        income.add_item(BudgetLineItem("rent", "Boligafgift", budgeted=-1_000_000))
        expense = BudgetCategory("exp", "Expenses", CategoryType.EXPENSE)
        expense.add_item(BudgetLineItem("heat", "Varme", budgeted=400_000))
        expense.add_item(BudgetLineItem("repairs", "Vedligehold", budgeted=500_000))
        budget = Budget("2025", rent_amount=1_000_000, mortgage_principal=300_000)
        budget.add_category(income)
        budget.add_category(expense)
        mapping = AccountMapping({"11310": "rent", "22100": "heat", "22200": "repairs"},
                                 unmapped_category="exp")
        return BudgetTracker(budget, mapping)

    def test_actual_totals(self, tracker):
        tracker.update_actuals([BalanceSheetRow("11310", "", ytd_balance=-990_000),
                                BalanceSheetRow("22100", "", ytd_balance=450_000)])
        b = tracker.budget
        assert b.total_income_actual == -990_000
        assert b.total_expense_actual == 450_000
        assert b.operating_result_actual == 540_000

    def test_unmapped_rows(self, tracker):
        unmapped = tracker.update_actuals([
            BalanceSheetRow("99999", "Ukendt", ytd_balance=100),
            BalanceSheetRow("99999", "Ukendt", ytd_balance=50),
            BalanceSheetRow("88888", "Nul", ytd_balance=0),
        ])
        assert unmapped == {"99999": 150}
        assert tracker.budget.find_item("account:99999").actual == 150
        assert tracker.budget.find_item("account:88888") is None

    def test_unmapped_without_catch_all(self, tracker):
        tracker.mapping.unmapped_category = None
        assert tracker.update_actuals([BalanceSheetRow("99999", "", ytd_balance=10)]) == {"99999": 10}
        assert tracker.budget.find_item("account:99999") is None

    def test_update_actuals_from_file(self, tracker, tmp_path):
        path = tmp_path / "balance.csv"
        path.write_text("Fin.;Konto;Tekst;D/S;Bem.;Bev. per.;Saldo pr.;Budget\n"
                        "1;22100;Varme;Dr;;1.000,00;200.000,00;400.000,00\n", encoding="utf-8")
        assert tracker.update_actuals_from_file(path) == {}
        assert tracker.budget.find_item("heat").actual == 200_000

    def test_override_and_rent_increase(self, tracker):
        tracker.update_actuals([BalanceSheetRow("22100", "", ytd_balance=700_000)])
        new = tracker.suggest_next_year_budget(overrides={"repairs": 100_000}, rounding=1)
        assert new.fiscal_year == "2026"
        assert new.find_item("repairs").budgeted == 100_000
        assert new.find_item("heat").budgeted == 700_000
        # Deficit: 1,000,000 income vs 800,000 expenses + 300,000 principal → 10 % needed, capped at 5 %.
        assert new.rent_amount == 1_050_000

    def test_small_increase_is_skipped(self, tracker):
        tracker.budget.find_item("rent").budgeted = -1_298_000
        new = tracker.suggest_next_year_budget(rounding=1)
        assert new.rent_amount == 1_000_000

    @pytest.mark.parametrize(("label", "expected"), [("2025", "2026"), ("2025/2026", "2026/2027")])
    def test_increment_fiscal_year(self, label, expected):
        assert _increment_fiscal_year(label) == expected

    def test_increment_bad_label(self):
        with pytest.raises(ValueError, match="next fiscal year"):
            _increment_fiscal_year("FY25")


class TestCooperativeBranches:
    def test_set_rates(self):
        coop = _coop()
        coop.set_rates(rental=900)
        assert coop.rental_rate_per_sqm == 900 and coop.owned_rate_per_sqm == 0
        assert [u.rate_per_sqm for u in coop.units] == [0, 900]
        coop.set_rates(owned=600)
        assert [u.rate_per_sqm for u in coop.units] == [600, 900]

    def test_annual_principal_is_first_year_repayment(self):
        # Repayments grow each period and the interest-only period of B ends mid-year,
        # so the first period × payments per year (the old formula) is wrong for both.
        loans = [Loan("A", principal=1_200_000, interest_rate=0.04, term_years=10),
                 Loan("B", principal=800_000, interest_rate=0.04, term_years=10, interest_only_years=0.5)]
        coop = HousingCooperative(name="T", loans=loans)
        repaid = sum(loan.principal - loan.balance_after_years(1) for loan in loans)
        assert coop.total_annual_principal == pytest.approx(repaid)
        assert coop.debt_after_years(1) == pytest.approx(2_000_000 - repaid)
        paid = sum(loan.annual_schedule().iloc[0]["total_payment"] for loan in loans)
        assert coop.total_annual_debt_service == pytest.approx(paid)

    def test_create_empty_annual_report(self):
        coop = _coop()
        report = coop.create_annual_report(2025, from_defaults=False)
        assert report.notes == [] and coop.annual_reports[2025] is report

    def test_duplicate_loan_names_rejected_in_monte_carlo(self):
        coop = _coop()
        coop.loans[1].name = coop.loans[0].name
        with pytest.raises(ValueError, match="unique"):
            coop.run_monte_carlo(n_samples=10, seed=0, loan_parameters=["bond_price"])

    def test_share_values_default_valuation(self):
        coop = _coop()
        table = coop.share_values()
        assert list(table.index) == ["A"]
        assert table.loc["A", "share_value"] == pytest.approx(table.loc["A", "price_per_sqm"] * 500)

    def test_summary(self):
        summary = _coop().summary()
        assert summary["name"] == "Test"

    def test_unit_rate_outside_cooperative(self):
        assert CooperativeUnit("X", area=50, rooms=2).rate_per_sqm == 0.0


def test_add_note():
    report = AnnualReport(2025, [AccountEntry("1", "Leje", False)])
    report.add_note(AccountEntry("2", "Varme", True))
    assert report.find_note("2").is_expense
    with pytest.raises(ValueError, match="already exists"):
        report.add_note(AccountEntry("1", "Igen", False))


class TestValuationBranches:
    def test_summary_dict(self):
        result = DCFModel(_assumptions()).compute()
        summary = result.summary_dict()
        assert summary["Total value (DKK)"] == round(result.total_value)
        assert summary["Budget period (years)"] == 10

    def test_evaluation_period_must_be_positive(self):
        a = _assumptions()
        a.economic.evaluation_period = 0
        with pytest.raises(ValueError, match="evaluation_period"):
            DCFModel(a).compute()

    def test_vacancy_rate_sets_pace(self):
        assert ModernizationPlan(total_area_sqm=1_000, vacancy_rate=0.05).area_per_year == 50

    def test_assumptions_summary_dict(self):
        summary = _assumptions().summary_dict()
        assert summary["Area per year (m²)"] == 100
        assert summary["Discount rate (nominal)"] == pytest.approx(0.05)

    def test_negative_std(self):
        with pytest.raises(ValueError, match=">= 0"):
            ParameterDistribution("rent.base_rent_per_sqm", std=-1).resolve(1_000)

    def test_draw_needs_samples(self):
        with pytest.raises(ValueError, match="n_samples"):
            draw_samples([ParameterDistribution("x", 1, 1)], 0, make_rng(0))

    def test_quantile_and_constant_sensitivity(self):
        samples = pd.DataFrame({"x": [1.0, 1.0, 1.0], "total_value": [1.0, 2.0, 3.0]})
        result = MonteCarloResult((ParameterDistribution("x", 1.0, 0.0, False),), samples,
                                  {"total_value": 2.0}, 3)
        assert result.quantile(0.5) == 2.0
        assert result.sensitivity().empty


class TestOISErrors:
    def _fail_with(self, monkeypatch, exc):
        def fake_urlopen(request, timeout):
            raise exc
        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    def test_http_error(self, monkeypatch):
        self._fail_with(monkeypatch, urllib.error.HTTPError("u", 500, "boom", {}, io.BytesIO()))
        with pytest.raises(OISError, match="500"):
            OISClient().get_property(1)

    def test_url_error(self, monkeypatch):
        self._fail_with(monkeypatch, urllib.error.URLError("offline"))
        with pytest.raises(OISError, match="offline"):
            OISClient().get_property(1)
