"""Land tax (grundskyld) under the 2024+ transition rules.

From 2024 the tax moves from its old level towards a target based on the
new public assessment, rising by at most a fixed amount per year:

    tax(first_year) = old_tax × (1 + first_year_increase_rate)
    target_tax      = new_property_value × tax_rate × (1 − target_discount)
    annual_increase = target_tax × max_annual_increase_rate
    tax(year)       = min(target_tax, tax(first_year) + annual_increase × (year − first_year))

If the first-year tax is already above the target it is held flat. The
rule parameters are keyword arguments, so a municipality's own transition
scheme can be modelled.

Source: https://www.vurderingsportalen.dk/erhverv/andelsbolig/beskatning/eksempler-grundskyld
"""

from __future__ import annotations

from typing import Any

import pandas as pd

FIRST_TAX_YEAR = 2024
FIRST_YEAR_INCREASE_RATE = 0.028
MAX_ANNUAL_INCREASE_RATE = 0.0475
TARGET_DISCOUNT = 0.20


def compute_property_tax(
    new_property_value: float,
    old_property_value: float,
    tax_rate: float,
    tax_year: int,
    *,
    first_tax_year: int = FIRST_TAX_YEAR,
    first_year_increase_rate: float = FIRST_YEAR_INCREASE_RATE,
    max_annual_increase_rate: float = MAX_ANNUAL_INCREASE_RATE,
    target_discount: float = TARGET_DISCOUNT,
) -> tuple[float, float]:
    """Land tax for one year.

    Args:
        new_property_value: The new official land assessment (DKK).
        old_property_value: The pre-reform annual tax *amount* the
            transition starts from (DKK).
        tax_rate: The municipal rate as a fraction (0.026 = 26 ‰).
        tax_year: The year (>= ``first_tax_year``).
        first_tax_year, first_year_increase_rate, max_annual_increase_rate,
            target_discount: The transition rules (see the module).

    Returns:
        ``(tax, increase)``: the year's tax and its increase on the year
        before (DKK).

    Raises:
        ValueError: If ``tax_year`` is before ``first_tax_year``.
    """
    if tax_year < first_tax_year:
        raise ValueError(f"This model only applies from {first_tax_year} onwards.")
    first_increase = old_property_value * first_year_increase_rate
    first_tax = old_property_value + first_increase
    target_tax = new_property_value * tax_rate * (1 - target_discount)
    annual_increase = target_tax * max_annual_increase_rate

    def tax_after(years: int) -> float:
        return max(first_tax, min(target_tax, first_tax + annual_increase * years))

    years = tax_year - first_tax_year
    if years == 0:
        return first_tax, first_increase
    tax = tax_after(years)
    return tax, tax - tax_after(years - 1)


def project_property_tax(
    new_property_value: float,
    old_property_value: float,
    tax_rate: float,
    start_year: int = FIRST_TAX_YEAR,
    end_year: int = 2040,
    **rules: Any,
) -> pd.DataFrame:
    """Land tax for every year from ``start_year`` to ``end_year`` (inclusive).

    Takes the arguments of :func:`compute_property_tax`; ``rules`` are its
    keyword-only rule parameters.

    Returns:
        DataFrame indexed by ``year`` with the columns ``tax`` and ``increase``.
    """
    rows = {
        year: compute_property_tax(new_property_value, old_property_value,
                                   tax_rate, year, **rules)
        for year in range(start_year, end_year + 1)
    }
    return pd.DataFrame.from_dict(rows, orient="index", columns=["tax", "increase"]
                                  ).rename_axis("year")
