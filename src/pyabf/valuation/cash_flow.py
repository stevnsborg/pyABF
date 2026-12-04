"""Year-by-year cash flow of the DCF valuation.

For each year *t* of the budget period (and the terminal year *n + 1*),
in nominal DKK (base-year amount × (1 + inflation)^t):

    Base residential rent           the existing rent roll
  + Modernized residential rent     uplift × area modernized before year t
  + Commercial rent
  − Operating expenses
  − Modernization cost              area modernized in year t × cost/m²
  − Other construction costs        budget period only
  − Energy label cost               year 1 only
  = Net operating income (NOI)

The terminal year is fully modernized and has no one-off costs.
Improvement allowances and capital return are assumed to be in the rent
roll and are not added.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from .assumptions import ValuationAssumptions

#: DataFrame column label of each :class:`AnnualCashFlow` field.
COLUMNS = {
    "year_index": "Year",
    "base_residential_rent": "Base residential rent",
    "modernized_residential_rent": "Modernized residential rent",
    "commercial_rent": "Commercial rent",
    "total_rental_income": "Total rental income",
    "operating_expenses": "Operating expenses",
    "modernization_cost": "Modernization cost",
    "other_construction_costs": "Other construction costs",
    "energy_label_cost": "Energy label cost",
    "net_operating_income": "Net operating income",
    "inflation_factor": "Inflation factor",
    "cumulative_modernized_area": "Cumulative modernized area (m²)",
}


@dataclass
class AnnualCashFlow:
    """One year of the projection (nominal DKK).

    ``inflation_factor`` is (1 + inflation)^year;
    ``cumulative_modernized_area`` is the area earning the modernized rent.
    """

    year_index: int
    base_residential_rent: float = 0.0
    modernized_residential_rent: float = 0.0
    commercial_rent: float = 0.0
    total_rental_income: float = 0.0
    operating_expenses: float = 0.0
    modernization_cost: float = 0.0
    other_construction_costs: float = 0.0
    energy_label_cost: float = 0.0
    net_operating_income: float = 0.0
    inflation_factor: float = 1.0
    cumulative_modernized_area: float = 0.0

    def to_dict(self) -> dict[str, float | int]:
        """``{column label: value}`` (see :data:`COLUMNS`)."""
        return {COLUMNS[k]: v for k, v in asdict(self).items()}


def project_year(a: ValuationAssumptions, year: int) -> AnnualCashFlow:
    """The cash flow of ``year`` (1-based; ``evaluation_period + 1`` is terminal)."""
    in_period = year <= a.economic.evaluation_period
    infl = (1 + a.economic.inflation_rate) ** year
    mod = a.modernization
    per_year = mod.area_per_year
    done_before = min(per_year * (year - 1), mod.total_area_sqm) if in_period else mod.total_area_sqm
    remaining = max(0.0, mod.total_area_sqm - per_year * (year - 1))
    share_this_year = min(1.0, remaining / per_year) if in_period and per_year > 0 else 0.0

    base = a.rent.total_base_residential_rent * infl
    uplift = done_before * a.rent.uplift_per_sqm * infl
    commercial = a.rent.total_commercial_rent * infl
    income = base + uplift + commercial
    costs = {
        "operating_expenses": a.total_operating_cost * infl,
        "modernization_cost": mod.annual_cost_base * share_this_year * infl,
        "other_construction_costs": a.other_construction_costs_per_year * infl if in_period else 0.0,
        "energy_label_cost": a.energy_label_cost * infl if year == 1 else 0.0,
    }
    return AnnualCashFlow(
        year_index=year,
        base_residential_rent=base,
        modernized_residential_rent=uplift,
        commercial_rent=commercial,
        total_rental_income=income,
        net_operating_income=income - sum(costs.values()),
        inflation_factor=infl,
        cumulative_modernized_area=done_before,
        **costs,
    )


@dataclass
class CashFlowProjection:
    """The cash flows of years 1 to ``evaluation_period + 1`` (the terminal year)."""

    assumptions: ValuationAssumptions
    cash_flows: list[AnnualCashFlow] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.cash_flows:
            n = self.assumptions.economic.evaluation_period
            self.cash_flows = [project_year(self.assumptions, y) for y in range(1, n + 2)]

    @property
    def budget_period_flows(self) -> list[AnnualCashFlow]:
        """Years 1..n (without the terminal year)."""
        return self.cash_flows[:-1]

    @property
    def terminal_year_flow(self) -> AnnualCashFlow:
        """Year n + 1: fully modernized, no one-off costs."""
        return self.cash_flows[-1]

    @property
    def noi_array(self) -> np.ndarray:
        """NOI of years 1..n."""
        return np.array([cf.net_operating_income for cf in self.budget_period_flows])

    def to_dataframe(self) -> pd.DataFrame:
        """All years as a DataFrame indexed by ``Year``, columns per :data:`COLUMNS`."""
        return pd.DataFrame([cf.to_dict() for cf in self.cash_flows]).set_index("Year")
