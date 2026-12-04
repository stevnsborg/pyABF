"""Two-way sensitivity of the DCF value: required return × rent level.

The default grid (7 × 5) is the table of a typical valuarvurdering: the
required real return ±0.75 percentage points in steps of 0.25, and the
rent level ±2 % in steps of 1 %. A rent offset scales both
``modernized_rent_per_sqm`` and ``total_base_residential_rent``;
``base_rent_per_sqm`` is unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .assumptions import ValuationAssumptions
from .dcf_model import DCFModel
from .monte_carlo import with_parameters


@dataclass(frozen=True)
class SensitivityGrid:
    """Property values (DKK) over a grid of offsets.

    Attributes:
        yield_offsets: Offsets to the required real return (rows).
        rent_offsets: Relative offsets to the rent level (columns).
        values: Property values, shape ``(len(yield_offsets), len(rent_offsets))``.
        base_yield: The base required real return.
        base_rent: The base modernized rent per m².
    """

    yield_offsets: np.ndarray
    rent_offsets: np.ndarray
    values: np.ndarray
    base_yield: float
    base_rent: float

    def to_dataframe(self) -> pd.DataFrame:
        """The grid with absolute labels (``"3.25%"``, ``"1,400 DKK/m²"``), values rounded."""
        return pd.DataFrame(
            np.round(self.values).astype(int),
            index=pd.Index([f"{(self.base_yield + o) * 100:.2f}%" for o in self.yield_offsets],
                           name="Required real return"),
            columns=pd.Index([f"{self.base_rent * (1 + o):,.0f} DKK/m²" for o in self.rent_offsets],
                             name="Modernized rent (DKK/m²)"),
        )


def run_sensitivity(
    assumptions: ValuationAssumptions,
    yield_steps: int = 3,
    yield_step_size: float = 0.0025,
    rent_steps: int = 2,
    rent_step_size: float = 0.01,
) -> SensitivityGrid:
    """Value the property for every combination of offsets.

    Args:
        assumptions: The base case (not changed).
        yield_steps: Steps above and below the base return (3 → 7 rows).
        yield_step_size: Step of the return (0.0025 = 0.25 pp).
        rent_steps: Steps above and below the base rent (2 → 5 columns).
        rent_step_size: Relative step of the rent (0.01 = 1 %).
    """
    base_yield = assumptions.economic.required_real_return
    base_rent = assumptions.rent.modernized_rent_per_sqm
    base_roll = assumptions.rent.total_base_residential_rent
    yield_offsets = np.round(np.arange(-yield_steps, yield_steps + 1) * yield_step_size, 6)
    rent_offsets = np.round(np.arange(-rent_steps, rent_steps + 1) * rent_step_size, 6)
    values = np.array([[
        DCFModel(with_parameters(assumptions, {
            "economic.required_real_return": base_yield + dy,
            "rent.modernized_rent_per_sqm": base_rent * (1 + dr),
            "rent.total_base_residential_rent": base_roll * (1 + dr),
        })).compute().total_value
        for dr in rent_offsets] for dy in yield_offsets])
    return SensitivityGrid(yield_offsets, rent_offsets, values, base_yield, base_rent)
