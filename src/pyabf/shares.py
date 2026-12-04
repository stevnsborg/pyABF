"""From property value to share price (andelsværdiberegning).

    Equity       = property value + liquid assets + other assets
                   − mortgage debt − other liabilities
    Share equity = equity − buffer
    Share price  = share equity / owner-occupied residential area   (DKK/m²)
    Share value  = share price × unit area                          (DKK)

The mortgage debt is taken at market value (kursværdi, principal × bond
price) or at principal; see ``HousingCooperative.debt_basis``. The buffer
is equity the cooperative withholds as a safety margin: it stays in the
cooperative but is not distributed to the andele.

The amounts may also be numpy arrays (one value per Monte Carlo draw).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import pandas as pd

DebtBasis = Literal["market", "principal"]


@dataclass(frozen=True)
class ShareCalculation:
    """The balance behind a share price. All amounts in DKK.

    Attributes:
        property_value: Value of the property (e.g. the valuarvurdering).
        liquid_assets: Cash and bank holdings (likvide beholdninger).
        other_assets: Receivables, prepayments, ...
        mortgage_debt: The loans, valued per ``debt_basis``.
        other_liabilities: Creditors, deposits, ...
        owned_residential_area: Area of the andele (m²).
        debt_basis: How ``mortgage_debt`` was valued.
        buffer: Equity withheld from the share price (>= 0).
    """

    property_value: float
    liquid_assets: float
    other_assets: float
    mortgage_debt: float
    other_liabilities: float
    owned_residential_area: float
    debt_basis: DebtBasis = "market"
    buffer: float = 0.0

    def __post_init__(self) -> None:
        if self.buffer < 0:
            raise ValueError("buffer must be >= 0.")

    @property
    def total_assets(self) -> float:
        return self.property_value + self.liquid_assets + self.other_assets

    @property
    def total_liabilities(self) -> float:
        return self.mortgage_debt + self.other_liabilities

    @property
    def equity(self) -> float:
        """Total assets − total liabilities (egenkapital)."""
        return self.total_assets - self.total_liabilities

    @property
    def share_equity(self) -> float:
        """Equity distributed to the andele: equity − buffer."""
        return self.equity - self.buffer

    @property
    def price_per_sqm(self) -> float:
        """Share price (DKK/m²); 0.0 when there is no owned area."""
        if not self.owned_residential_area:
            return 0.0
        return self.share_equity / self.owned_residential_area

    def share_value(self, area: float) -> float:
        """Share value of a unit of ``area`` m²."""
        return self.price_per_sqm * area

    def to_series(self) -> pd.Series:
        """The calculation as a labelled Series, top to bottom."""
        return pd.Series({
            "Property value": self.property_value,
            "Liquid assets": self.liquid_assets,
            "Other assets": self.other_assets,
            "Total assets": self.total_assets,
            f"Mortgage debt ({self.debt_basis})": self.mortgage_debt,
            "Other liabilities": self.other_liabilities,
            "Total liabilities": self.total_liabilities,
            "Equity": self.equity,
            "Buffer (withheld)": self.buffer,
            "Equity for share price": self.share_equity,
            "Owned residential area (m²)": self.owned_residential_area,
            "Share price (DKK/m²)": self.price_per_sqm,
        })
