"""A plain-text valuation report laid out like a valuarvurdering."""

from __future__ import annotations

import pandas as pd

from .assumptions import ValuationAssumptions
from .dcf_model import ValuationResult
from .sensitivity import SensitivityGrid, run_sensitivity

RULE = "─" * 63
REPORT_COLUMNS = [
    "Base residential rent", "Modernized residential rent", "Commercial rent",
    "Total rental income", "Operating expenses", "Modernization cost",
    "Net operating income",
]


def _section(title: str, *lines: str) -> str:
    return "\n".join([title, RULE, "", *lines, ""])


class ValuationReport:
    """Text report of a valuation: result, inputs, NPV breakdown, cash flow, sensitivity.

    Example::

        result = DCFModel(assumptions).compute()
        print(ValuationReport(result, assumptions).to_text())

    Attributes:
        result: The valuation.
        assumptions: Its inputs.
        sensitivity: A sensitivity grid; computed by :meth:`to_text` if missing.
    """

    def __init__(self, result: ValuationResult, assumptions: ValuationAssumptions,
                 sensitivity: SensitivityGrid | None = None) -> None:
        self.result = result
        self.assumptions = assumptions
        self.sensitivity = sensitivity

    def _header(self) -> str:
        r = self.result
        return "\n".join([
            "═" * 64, " DCF PROPERTY VALUATION (Valuarvurdering)", "═" * 64, "",
            f" Estimated market value:   {r.total_value_rounded:>15,.0f} DKK",
            f" Per m² building area:     {r.total_value_per_sqm:>15,.0f} DKK/m²",
            "─" * 64, "",
        ])

    def _assumptions(self) -> str:
        a = self.assumptions
        p, rent, mod, e = a.property_desc, a.rent, a.modernization, a.economic

        def row(label: str, value: float, unit: str, fmt: str = ",.0f") -> str:
            return f"  {label + ':':<26} {value:>10{fmt}} {unit}"

        improvements = [f"  {imp.name:<40s} {imp.annual_allowance:>10,.0f} DKK/yr"
                        for imp in a.improvements]
        return _section(
            "ASSUMPTIONS",
            "Property",
            row("Total building area", p.total_building_area, "m²"),
            row("Residential area", p.residential_area, "m²"),
            row("Commercial area", p.commercial_area, "m²"),
            row("Land area", p.land_area, "m²"),
            "", "Rent levels",
            row("Base residential rent", rent.base_rent_per_sqm, "DKK/m²/yr"),
            row("Modernized rent", rent.modernized_rent_per_sqm, "DKK/m²/yr"),
            row("Commercial rent", rent.commercial_rent_per_sqm, "DKK/m²/yr"),
            row("Total base residential", rent.total_base_residential_rent, "DKK/yr"),
            row("Total commercial", rent.total_commercial_rent, "DKK/yr"),
            "", "Modernization",
            row("Area to modernize", mod.total_area_sqm, "m²"),
            row("Cost per m²", mod.cost_per_sqm, "DKK/m²"),
            row("Duration", mod.duration_years, "years", "d"),
            row("Area per year", mod.area_per_year, "m²/yr", ",.1f"),
            row("Annual cost (base year)", mod.annual_cost_base, "DKK/yr"),
            "", "Operating costs (base year)",
            row("Total", a.total_operating_cost, "DKK/yr"),
            "", "Improvement allowances (informational, included in base rent)",
            *improvements,
            f"  {'TOTAL':<40s} {a.total_improvement_allowance:>10,.0f} DKK/yr",
            "", "Economic parameters",
            row("Inflation rate", e.inflation_rate * 100, "%", ".2f"),
            row("Required real return", e.required_real_return * 100, "%", ".2f"),
            row("Discount rate (nominal)", e.discount_rate * 100, "%", ".2f"),
            row("Evaluation period", e.evaluation_period, "years", "d"),
        )

    def _valuation(self) -> str:
        r = self.result
        return _section(
            "VALUATION BREAKDOWN",
            f"  PV of budget-period cash flows:  {r.pv_budget_period:>15,.0f} DKK",
            f"  Stabilised NOI (year {len(r.pv_cash_flows)} prices):  {r.terminal_noi:>15,.0f} DKK",
            f"  Terminal value (undiscounted):    {r.terminal_value:>15,.0f} DKK",
            f"  PV of terminal value:            {r.pv_terminal_value:>15,.0f} DKK",
            "", "  " + "─" * 49,
            f"  TOTAL PROPERTY VALUE:            {r.total_value:>15,.0f} DKK",
            f"  Rounded:                         {r.total_value_rounded:>15,.0f} DKK",
        )

    def _cash_flow(self) -> str:
        table = self.to_dataframe()[REPORT_COLUMNS].map(lambda x: f"{x:,.0f}")
        return _section("CASH FLOW PROJECTION", table.to_string())

    def _sensitivity(self) -> str:
        table = self.sensitivity.to_dataframe().map(lambda x: f"{x:,.0f}")
        return "\n".join(["SENSITIVITY ANALYSIS", RULE,
                          "  Rows: Required real return (afkastkrav)",
                          "  Cols: Modernized rent level (boliglejeniveau)", "",
                          table.to_string(), ""])

    def to_text(self, include_sensitivity: bool = True) -> str:
        """The whole report. With ``include_sensitivity`` a missing grid is computed."""
        if include_sensitivity and self.sensitivity is None:
            self.sensitivity = run_sensitivity(self.assumptions)
        sections = [self._header(), self._assumptions(), self._valuation(), self._cash_flow()]
        if self.sensitivity is not None:
            sections.append(self._sensitivity())
        return "\n".join(sections)

    def to_dataframe(self) -> pd.DataFrame:
        """The cash-flow projection as a DataFrame."""
        return self.result.projection.to_dataframe()
