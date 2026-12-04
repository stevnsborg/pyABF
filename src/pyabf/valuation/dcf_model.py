"""The DCF valuation: market value (handelsværdi) of the property.

    Value = Σ NOI_t / (1 + d)^t   for t = 1..n
          + TV / (1 + d)^n

with ``d`` = inflation + required real return. The terminal value is a
Gordon growth value of the stabilised NOI in year-n prices (the terminal
year's NOI deflated one year), growing with inflation:

    TV = NOI_terminal / (d − inflation) = NOI_terminal / required real return

A required real return at or below zero gives a terminal value of 0.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .assumptions import ValuationAssumptions
from .cash_flow import CashFlowProjection


@dataclass(frozen=True)
class ValuationResult:
    """The result of a DCF valuation (DKK).

    Attributes:
        pv_budget_period: Present value of the NOI of years 1..n.
        terminal_value: Terminal value at year n (undiscounted).
        pv_terminal_value: Present value of the terminal value.
        total_value: The property value: the two present values summed.
        total_value_per_sqm: Per m² of total building area (0 without area).
        discount_factors: 1 / (1 + d)^t for t = 1..n.
        pv_cash_flows: Discounted NOI of years 1..n.
        terminal_noi: Stabilised NOI in year-n prices.
        stabilised_yield: Cap rate of the terminal value.
        projection: The cash-flow projection.
    """

    pv_budget_period: float
    terminal_value: float
    pv_terminal_value: float
    total_value: float
    total_value_per_sqm: float
    discount_factors: np.ndarray
    pv_cash_flows: np.ndarray
    terminal_noi: float
    stabilised_yield: float
    projection: CashFlowProjection

    @property
    def total_value_rounded(self) -> float:
        """Total value to the nearest 1,000 DKK, as a valuarvurdering reports it."""
        return round(self.total_value / 1_000) * 1_000

    def summary_dict(self) -> dict[str, float | int]:
        """The key results as a flat ``{label: value}`` dict."""
        return {
            "PV budget period (DKK)": round(self.pv_budget_period),
            "Terminal value (DKK)": round(self.terminal_value),
            "PV terminal value (DKK)": round(self.pv_terminal_value),
            "Total value (DKK)": round(self.total_value),
            "Total value (DKK/m²)": round(self.total_value_per_sqm),
            "Terminal NOI (DKK)": round(self.terminal_noi),
            "Stabilised yield": self.stabilised_yield,
            "Budget period (years)": len(self.pv_cash_flows),
        }


@dataclass
class DCFModel:
    """The valuation engine: ``DCFModel(assumptions).compute()``."""

    assumptions: ValuationAssumptions

    def compute(self) -> ValuationResult:
        """Project the cash flow, discount it and add the terminal value.

        Raises:
            ValueError: If the evaluation period is shorter than one year.
        """
        a = self.assumptions
        e = a.economic
        n = e.evaluation_period
        if n < 1:
            raise ValueError("evaluation_period must be at least 1 year.")
        projection = CashFlowProjection(a)
        discount_factors = (1 + e.discount_rate) ** -np.arange(1, n + 1, dtype=float)
        pv_cash_flows = projection.noi_array * discount_factors
        terminal_noi = projection.terminal_year_flow.net_operating_income / (1 + e.inflation_rate)
        yield_ = e.stabilised_yield
        terminal_value = terminal_noi / yield_ if yield_ > 0 else 0.0
        pv_terminal = terminal_value * discount_factors[-1]
        total = float(pv_cash_flows.sum()) + pv_terminal
        area = a.property_desc.total_building_area
        return ValuationResult(
            pv_budget_period=float(pv_cash_flows.sum()),
            terminal_value=terminal_value,
            pv_terminal_value=pv_terminal,
            total_value=total,
            total_value_per_sqm=total / area if area > 0 else 0.0,
            discount_factors=discount_factors,
            pv_cash_flows=pv_cash_flows,
            terminal_noi=terminal_noi,
            stabilised_yield=yield_,
            projection=projection,
        )
