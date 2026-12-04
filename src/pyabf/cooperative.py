"""The housing cooperative (andelsboligforening): the main entry point.

A :class:`HousingCooperative` holds the units, loans, budgets, annual
reports, valuation inputs and balance-sheet items, and computes the share
price from them.

The cooperative sets two annual rates (DKK/m²/year): ``owned_rate_per_sqm``
(boligafgift) for owner-occupied units and ``rental_rate_per_sqm`` for
rented-out units. They are pushed to every unit and scaled by its area; a
rental unit's ``fixed_rent`` overrides the rate.

    >>> from pyabf import HousingCooperative, CooperativeUnit
    >>> coop = HousingCooperative("A/B Example",
    ...     units=[CooperativeUnit("Street 1, st.", area=70, rooms=3)],
    ...     owned_rate_per_sqm=650)
    >>> coop.total_annual_income
    45500.0
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np
import pandas as pd

from ._validation import check_choice, check_range
from .accounting import AnnualReport
from .budget import AccountMapping, Budget, BudgetTracker
from .loan import Loan
from .ois import OISClient, fetch_units
from .shares import DebtBasis, ShareCalculation
from .units import CommercialUnit, CooperativeUnit, Unit
from .valuation import (
    BudgetValuationMapping,
    DCFModel,
    PropertyDescription,
    ValuationAssumptions,
    ValuationResult,
)
from .valuation.monte_carlo import (
    DEFAULT_N_SAMPLES,
    DEFAULT_RATE_ABS_STD,
    DEFAULT_REL_STD,
    VALUATION_OUTPUTS,
    MonteCarloResult,
    ParameterDistribution,
    ParameterSpec,
    draw_samples,
    make_rng,
    normalize_parameters,
    resolve_parameters,
    simulate_valuations,
)

#: Loan attributes :meth:`HousingCooperative.run_monte_carlo` can vary.
MONTE_CARLO_LOAN_PARAMETERS = ("principal", "bond_price")


def _units(doc: str, residential: bool | None = None, rental: bool | None = None) -> property:
    def select(self: HousingCooperative) -> list[Unit]:
        return [u for u in self.units
                if (residential is None or isinstance(u, CommercialUnit) != residential)
                and (rental is None or u.is_rental == rental)]
    return property(select, doc=doc)


def _sum(units: property, attr: str, doc: str) -> property:
    return property(lambda self: sum(getattr(u, attr) for u in units.fget(self)), doc=doc)


@dataclass
class HousingCooperative:
    """A Danish housing cooperative (andelsboligforening).

    Rates are pushed to the units when the cooperative is created and by
    :meth:`set_rates` and :meth:`add_unit`. After changing ``units`` or a
    unit's ``is_rental`` directly, call :meth:`refresh_rates`.

    Attributes:
        name: Name of the cooperative.
        units: All units: residential and commercial, owned and rented.
        owned_rate_per_sqm: Annual charge per m² of owned units.
        rental_rate_per_sqm: Annual charge per m² of rented units.
        loans: Mortgage loans.
        annual_reports: ``{year: AnnualReport}``.
        budgets: ``{fiscal year label: Budget}``.
        account_mapping: Account number → budget line, shared by all budgets.
        bfe_numbers: BFE numbers of the properties (for OIS.dk).
        valuation_assumptions: The DCF valuation inputs (valuarvurdering),
            used when a valuation method gets none.
        liquid_assets: Cash and bank holdings (DKK).
        other_assets: Assets besides the property and cash (DKK).
        other_liabilities: Liabilities besides mortgage debt (DKK).
        debt_basis: Loans in the share price at ``"market"`` value
            (kursværdi, default) or at ``"principal"``.
        share_price_buffer: Equity withheld from the share price (DKK).
    """

    name: str
    units: list[Unit] = field(default_factory=list)
    owned_rate_per_sqm: float = 0.0
    rental_rate_per_sqm: float = 0.0
    loans: list[Loan] = field(default_factory=list)
    annual_reports: dict[int, AnnualReport] = field(default_factory=dict)
    budgets: dict[str, Budget] = field(default_factory=dict)
    account_mapping: AccountMapping = field(default_factory=AccountMapping)
    bfe_numbers: list[int] = field(default_factory=list)
    valuation_assumptions: ValuationAssumptions | None = None
    liquid_assets: float = 0.0
    other_assets: float = 0.0
    other_liabilities: float = 0.0
    debt_basis: DebtBasis = "market"
    share_price_buffer: float = 0.0

    def __post_init__(self) -> None:
        check_choice("debt_basis", self.debt_basis, DebtBasis)
        check_range("share_price_buffer", self.share_price_buffer, 0)
        self.refresh_rates()

    # ── Units and rates ──────────────────────────────────────────────

    @classmethod
    def from_ois(cls, name: str, bfe_numbers: list[int], client: OISClient | None = None,
                 **kwargs: Any) -> HousingCooperative:
        """A cooperative with its units loaded from OIS.dk (see :meth:`add_units_from_ois`).

        ``kwargs`` are the other fields (rates, loans, ...).
        """
        coop = cls(name=name, bfe_numbers=list(bfe_numbers), **kwargs)
        coop.add_units_from_ois(client=client)
        return coop

    def add_units_from_ois(self, bfe_numbers: list[int] | None = None,
                           client: OISClient | None = None,
                           include_inactive: bool = False) -> list[Unit]:
        """Fetch units from OIS.dk and add the ones not already present.

        Housing units become :class:`CooperativeUnit`, the rest
        :class:`CommercialUnit`, all owner-occupied. Units whose BBR id is
        already in ``units`` are skipped. New BFE numbers are added to
        ``bfe_numbers``.

        Args:
            bfe_numbers: Defaults to ``self.bfe_numbers``.
            client: OIS client; a default one if omitted.
            include_inactive: Also add units BBR marks as closed or historic.

        Returns:
            The units added.

        Raises:
            OISError: If a BFE number cannot be fetched.
        """
        if bfe_numbers is None:
            bfe_numbers = self.bfe_numbers
        else:
            self.bfe_numbers.extend(b for b in bfe_numbers if b not in self.bfe_numbers)
        existing = {u.bbr_id for u in self.units if u.bbr_id is not None}
        added = [u.to_unit() for u in fetch_units(bfe_numbers, client, include_inactive)
                 if u.bbr_id not in existing]
        self.units.extend(added)
        self.refresh_rates()
        return added

    def add_unit(self, unit: Unit) -> None:
        """Add a unit and give it the cooperative's rate."""
        self.units.append(unit)
        self.refresh_rates()

    def set_rates(self, owned: float | None = None, rental: float | None = None) -> None:
        """Change the owned and/or rental rate (DKK/m²/year) and push it to the units."""
        if owned is not None:
            self.owned_rate_per_sqm = owned
        if rental is not None:
            self.rental_rate_per_sqm = rental
        self.refresh_rates()

    def refresh_rates(self) -> None:
        """Push the rates to every unit by its ownership."""
        for unit in self.units:
            unit._rate_per_sqm = self.rental_rate_per_sqm if unit.is_rental else self.owned_rate_per_sqm

    residential_units = _units("Units that are not CommercialUnit.", residential=True)
    commercial_units = _units("CommercialUnit units.", residential=False)
    owned_units = _units("Owner-occupied units.", rental=False)
    rental_units = _units("Rented-out units.", rental=True)
    owned_residential = _units("The andele: owner-occupied residential units.", True, False)
    rental_residential = _units("Rented-out residential units.", True, True)
    owned_commercial = _units("Commercial units used by the cooperative.", False, False)
    rental_commercial = _units("Rented-out commercial units.", False, True)

    total_area = property(lambda self: sum(u.area for u in self.units),
                          doc="Area of all units (m²).")
    residential_area = _sum(residential_units, "area", "Residential area (m²).")
    commercial_area = _sum(commercial_units, "area", "Commercial area (m²).")
    owned_area = _sum(owned_units, "area", "Owner-occupied area (m²).")
    rental_area = _sum(rental_units, "area", "Rented-out area (m²).")
    owned_residential_area = _sum(owned_residential, "area", "Area of the andele (m²).")
    rental_residential_area = _sum(rental_residential, "area", "Rented residential area (m²).")
    owned_commercial_area = _sum(owned_commercial, "area", "Owned commercial area (m²).")
    rental_commercial_area = _sum(rental_commercial, "area", "Rented commercial area (m²).")

    total_annual_income = property(lambda self: sum(u.annual_charge for u in self.units),
                                   doc="Annual charges of all units (DKK).")
    owned_annual_income = _sum(owned_units, "annual_charge", "Charges of owned units (DKK).")
    rental_annual_income = _sum(rental_units, "annual_charge", "Charges of rented units (DKK).")

    # ── Debt ─────────────────────────────────────────────────────────

    @property
    def total_debt(self) -> float:
        """Outstanding principal of all loans (DKK)."""
        return sum(loan.principal for loan in self.loans)

    @property
    def total_debt_market_value(self) -> float:
        """Market value (kursværdi) of all loans (DKK)."""
        return sum(loan.market_value for loan in self.loans)

    @property
    def mortgage_debt(self) -> float:
        """The loans valued per ``debt_basis`` (DKK)."""
        return self.total_debt if self.debt_basis == "principal" else self.total_debt_market_value

    def debt_after_years(self, years: int) -> float:
        """Outstanding principal of all loans after ``years`` years (DKK)."""
        return sum(loan.balance_after_years(years) for loan in self.loans)

    @property
    def total_annual_debt_service(self) -> float:
        """First year's payments (ydelse: interest, contribution, repayment) (DKK)."""
        return float(sum(loan.first_year()["total_payment"] for loan in self.loans))

    @property
    def total_annual_principal(self) -> float:
        """First year's repayments (afdrag) (DKK); affects liquidity, not the result."""
        return float(sum(loan.first_year()["principal_payment"] for loan in self.loans))

    # ── Annual reports and budgets ───────────────────────────────────

    def create_annual_report(self, year: int, from_defaults: bool = True,
                             notes: dict[str, tuple[str, bool]] | None = None) -> AnnualReport:
        """Create and store (replacing) the report for ``year``.

        With ``from_defaults`` it gets one empty note per entry of ``notes``
        (default :data:`~pyabf.accounting.DEFAULT_NOTES`).
        """
        report = AnnualReport.from_defaults(year, notes) if from_defaults else AnnualReport(year)
        self.annual_reports[year] = report
        return report

    def add_budget(self, budget: Budget) -> None:
        """Store a budget under its ``fiscal_year``."""
        self.budgets[budget.fiscal_year] = budget

    def _budget(self, fiscal_year: str) -> Budget:
        try:
            return self.budgets[fiscal_year]
        except KeyError:
            raise KeyError(f"{self.name} has no budget for {fiscal_year!r}.") from None

    def create_budget_tracker(self, fiscal_year: str) -> BudgetTracker:
        """A :class:`~pyabf.budget.BudgetTracker` for a stored budget and ``account_mapping``.

        Raises:
            KeyError: If there is no budget for ``fiscal_year``.
        """
        return BudgetTracker(self._budget(fiscal_year), self.account_mapping)

    # ── Valuation ────────────────────────────────────────────────────

    def property_description(self, **overrides: float) -> PropertyDescription:
        """A ``PropertyDescription`` with the areas summed from ``units``.

        Areas that are not units (basement, roof, land) and overrides of
        the summed areas are keyword arguments.
        """
        return PropertyDescription(**{
            "total_building_area": self.total_area,
            "residential_area": self.residential_area,
            "commercial_area": self.commercial_area,
            **overrides,
        })

    def _assumptions(self, assumptions: ValuationAssumptions | None) -> ValuationAssumptions:
        if assumptions is not None:
            return assumptions
        if self.valuation_assumptions is None:
            raise ValueError(f"{self.name} has no valuation_assumptions; pass assumptions "
                             "or set coop.valuation_assumptions.")
        return self.valuation_assumptions

    def valuation_assumptions_from_budget(
        self, fiscal_year: str, mapping: BudgetValuationMapping,
        assumptions: ValuationAssumptions | None = None,
        **operating_overrides: float | dict[str, float] | None,
    ) -> ValuationAssumptions:
        """New valuation inputs with the parameters ``mapping`` covers taken from a budget.

        Everything else is copied from ``assumptions`` (default:
        ``valuation_assumptions``); neither is changed. See
        :meth:`BudgetValuationMapping.apply`.

        Raises:
            KeyError: If there is no budget for ``fiscal_year``.
        """
        return mapping.apply(self._assumptions(assumptions), self._budget(fiscal_year),
                             **operating_overrides)

    def run_valuation(self, assumptions: ValuationAssumptions | None = None) -> ValuationResult:
        """DCF valuation (default inputs: ``valuation_assumptions``)."""
        return DCFModel(self._assumptions(assumptions)).compute()

    def run_monte_carlo(
        self,
        assumptions: ValuationAssumptions | None = None,
        parameters: ParameterSpec | None = None,
        n_samples: int = DEFAULT_N_SAMPLES,
        seed: int | np.random.Generator | None = None,
        loan_parameters: Iterable[str] | Mapping[str, float | None] | None = None,
        rel_std: float = DEFAULT_REL_STD,
        rate_abs_std: float = DEFAULT_RATE_ABS_STD,
        **balance: float | None,
    ) -> MonteCarloResult:
        """Monte Carlo simulation of the valuation and the share price.

        The valuation ``parameters`` and, for every loan, the
        ``loan_parameters`` are drawn independently from normal
        distributions (see :func:`pyabf.valuation.run_monte_carlo`). Every
        draw's property value goes through the same balance as
        :meth:`share_calculation`.

        Args:
            assumptions: Base case; defaults to ``valuation_assumptions``.
            parameters: Valuation parameters to vary (``None``: defaults).
            n_samples: Number of draws.
            seed: Seed or ``numpy.random.Generator``.
            loan_parameters: ``"bond_price"`` and/or ``"principal"``, or a
                ``{attribute: std}`` mapping, varied for every loan.
                ``None`` varies the bond price when ``debt_basis`` is
                ``"market"``; ``[]`` keeps the loans fixed. Columns are named
                ``"loans.<loan name>.<attribute>"``.
            rel_std, rate_abs_std: Default spreads for amounts and rates.
            **balance: ``liquid_assets``, ``other_assets``,
                ``other_liabilities`` or ``buffer`` overrides.

        Returns:
            A :class:`~pyabf.valuation.MonteCarloResult`; ``samples`` also
            hold ``mortgage_debt``, ``equity``, ``share_equity`` and
            ``share_price`` (DKK/m²).
        """
        assumptions = self._assumptions(assumptions)
        base = self.run_valuation(assumptions)
        base_calc = self.share_calculation(base, **balance)
        if loan_parameters is None:
            loan_parameters = ("bond_price",) if self.debt_basis == "market" else ()

        valuation_dists = resolve_parameters(assumptions, parameters, rel_std, rate_abs_std)
        loan_dists = self._loan_distributions(loan_parameters, rel_std, rate_abs_std)
        dists = valuation_dists + [d for _, _, d in loan_dists]
        if len({d.path for d in dists}) != len(dists):
            raise ValueError("Duplicate parameter; loan names must be unique.")

        samples = draw_samples(dists, n_samples, make_rng(seed))
        outputs = simulate_valuations(assumptions, samples[[d.path for d in valuation_dists]])
        debt = np.zeros(n_samples)
        for loan in self.loans:
            drawn = {attr: samples[d.path].to_numpy() for lo, attr, d in loan_dists if lo is loan}
            principal = drawn.get("principal", loan.principal)
            price = drawn.get("bond_price", loan.bond_price) if self.debt_basis == "market" else 100
            debt += principal * price / 100

        calcs = {"base": base_calc,
                 "draws": replace(base_calc, property_value=outputs["total_value"].to_numpy(),
                                  mortgage_debt=debt)}
        values = {key: {"mortgage_debt": c.mortgage_debt, "equity": c.equity,
                        "share_equity": c.share_equity, "share_price": c.price_per_sqm}
                  for key, c in calcs.items()}
        for name, column in values["draws"].items():
            outputs[name] = column
        base_values = {name: float(getattr(base, name)) for name in VALUATION_OUTPUTS}
        base_values.update({k: float(v) for k, v in values["base"].items()})
        return MonteCarloResult(
            parameters=tuple(dists),
            samples=pd.concat([samples, outputs], axis=1),
            base_values=base_values,
            n_samples=n_samples,
            seed=seed if isinstance(seed, int) else None,
        )

    def _loan_distributions(self, loan_parameters: Iterable[str] | Mapping[str, float | None],
                            rel_std: float, rate_abs_std: float
                            ) -> list[tuple[Loan, str, ParameterDistribution]]:
        """``(loan, attribute, distribution)`` for every loan and attribute."""
        if not loan_parameters:
            return []
        attrs = normalize_parameters(loan_parameters)
        allowed = MONTE_CARLO_LOAN_PARAMETERS if self.debt_basis == "market" else ("principal",)
        for d in attrs:
            if d.path not in allowed:
                raise ValueError(f"Loan parameter '{d.path}' does not affect the mortgage debt "
                                 f"with debt_basis='{self.debt_basis}'; use one of {allowed}.")
        return [
            (loan, d.path, replace(d.resolve(float(getattr(loan, d.path)), rel_std, rate_abs_std),
                                   path=f"loans.{loan.name}.{d.path}"))
            for loan in self.loans for d in attrs
        ]

    # ── Share value ──────────────────────────────────────────────────

    def share_calculation(
        self,
        property_value: float | ValuationResult,
        *,
        liquid_assets: float | None = None,
        other_assets: float | None = None,
        other_liabilities: float | None = None,
        buffer: float | None = None,
    ) -> ShareCalculation:
        """The balance from property value to share price (andelsværdi).

        Args:
            property_value: DKK, or a ``ValuationResult`` (its ``total_value``).
            liquid_assets, other_assets, other_liabilities: Default to the
                cooperative's own.
            buffer: Defaults to ``share_price_buffer``.

        Returns:
            A :class:`~pyabf.shares.ShareCalculation`: ``.price_per_sqm`` is
            the share price, ``.to_series()`` the whole balance.
        """
        if isinstance(property_value, ValuationResult):
            property_value = property_value.total_value

        def pick(value: float | None, default: float) -> float:
            return default if value is None else value

        return ShareCalculation(
            property_value=float(property_value),
            liquid_assets=pick(liquid_assets, self.liquid_assets),
            other_assets=pick(other_assets, self.other_assets),
            mortgage_debt=self.mortgage_debt,
            other_liabilities=pick(other_liabilities, self.other_liabilities),
            owned_residential_area=self.owned_residential_area,
            debt_basis=self.debt_basis,
            buffer=pick(buffer, self.share_price_buffer),
        )

    def compute_share_price(self, property_value: float | ValuationResult,
                            **balance: float | None) -> float:
        """Share price (DKK/m²): ``share_calculation(...).price_per_sqm``."""
        return self.share_calculation(property_value, **balance).price_per_sqm

    def compute_and_update_shares(self, property_value: float | ValuationResult,
                                  **balance: float | None) -> float:
        """Compute the share price and set ``share_value`` on every owned
        :class:`CooperativeUnit`. Returns the share price (DKK/m²)."""
        price = self.compute_share_price(property_value, **balance)
        for unit in self.owned_residential:
            if isinstance(unit, CooperativeUnit):
                unit.compute_share_value(price)
        return price

    def share_values(self, property_value: float | ValuationResult | None = None,
                     **balance: float | None) -> pd.DataFrame:
        """Share value of every andel.

        Args:
            property_value: Defaults to a valuation with ``valuation_assumptions``.
            **balance: Overrides for :meth:`share_calculation`.

        Returns:
            DataFrame indexed by ``address`` with ``area``,
            ``price_per_sqm`` and ``share_value``.
        """
        if property_value is None:
            property_value = self.run_valuation()
        price = self.compute_share_price(property_value, **balance)
        return pd.DataFrame(
            [(u.address, u.area, price, price * u.area) for u in self.owned_residential],
            columns=["address", "area", "price_per_sqm", "share_value"],
        ).set_index("address")

    def share_value_distribution(self, mc: MonteCarloResult,
                                 percentiles: Iterable[float] = (0.05, 0.5, 0.95)
                                 ) -> pd.DataFrame:
        """Share value per andel from :meth:`run_monte_carlo`.

        Returns:
            DataFrame indexed by ``address`` with ``area``, ``base``,
            ``mean``, ``std`` and one column per percentile (``p5``, ...), in DKK.
        """
        price = mc.samples["share_price"]
        stats = {"base": mc.base_values["share_price"], "mean": price.mean(), "std": price.std(),
                 **{f"p{p * 100:g}": price.quantile(p) for p in percentiles}}
        return pd.DataFrame(
            [{"address": u.address, "area": u.area, **{k: v * u.area for k, v in stats.items()}}
             for u in self.owned_residential],
        ).set_index("address")

    def summary(self) -> dict[str, Any]:
        """Key figures: unit counts, areas, rates, income, debt, balance items."""
        return {
            "name": self.name,
            "total_units": len(self.units),
            "residential_units": len(self.residential_units),
            "commercial_units": len(self.commercial_units),
            "owned_units": len(self.owned_units),
            "rental_units": len(self.rental_units),
            "total_area_sqm": self.total_area,
            "residential_area_sqm": self.residential_area,
            "commercial_area_sqm": self.commercial_area,
            "owned_rate_per_sqm": self.owned_rate_per_sqm,
            "rental_rate_per_sqm": self.rental_rate_per_sqm,
            "total_annual_income": self.total_annual_income,
            "total_debt": self.total_debt,
            "total_debt_market_value": self.total_debt_market_value,
            "debt_basis": self.debt_basis,
            "liquid_assets": self.liquid_assets,
            "share_price_buffer": self.share_price_buffer,
            "num_loans": len(self.loans),
            "num_annual_reports": len(self.annual_reports),
            "num_budgets": len(self.budgets),
        }
