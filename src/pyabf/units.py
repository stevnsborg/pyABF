"""The physical units of a housing cooperative and the improvements made to them."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from ._validation import check_choice

DepreciationModel = Literal["linear", "none"]


@dataclass
class Unit:
    """A residential or commercial unit.

    The annual charge is the cooperative's rate per m² (owned or rental,
    pushed to the unit by :class:`~pyabf.cooperative.HousingCooperative`)
    times the area. A rental unit with a ``fixed_rent`` is charged that
    instead.

    Attributes:
        address: Street address.
        area: Floor area (m²).
        rooms: Number of rooms.
        bathrooms: Number of bathrooms.
        is_rental: Rented out (True) or owner-occupied (False).
        fixed_rent: Fixed annual rent of a rental unit (DKK); 0 = use the rate.
        bfe: BFE number of the property, if known.
        bbr_id: The unit's BBR id, if known (set by :mod:`pyabf.ois`).
    """

    address: str
    area: float
    rooms: int
    bathrooms: int = 1
    is_rental: bool = False
    fixed_rent: float = 0.0
    bfe: int | None = None
    bbr_id: str | None = None
    _rate_per_sqm: float = field(default=0.0, init=False, repr=False)

    @property
    def rate_per_sqm(self) -> float:
        """Annual rate (DKK/m²) set by the cooperative; 0 outside one."""
        return self._rate_per_sqm

    @property
    def annual_charge(self) -> float:
        """Annual charge (DKK): the fixed rent, or rate × area."""
        if self.is_rental and self.fixed_rent > 0:
            return self.fixed_rent
        return self._rate_per_sqm * self.area


@dataclass
class CooperativeUnit(Unit):
    """An andel: a residential unit that carries a cooperative share.

    Attributes:
        improvements: Improvements (forbedringer) added on top of the share
            value in the maximum sale price.
        share_value: Share value (DKK), ``price_per_sqm × area``; ``None``
            until computed.
        price_per_sqm: The share price (DKK/m²) behind ``share_value``.
    """

    improvements: list[Improvement] = field(default_factory=list)
    share_value: float | None = None
    price_per_sqm: float | None = None

    def compute_share_value(self, price_per_sqm: float) -> float:
        """Set ``price_per_sqm`` and ``share_value``; return the share value."""
        self.price_per_sqm = price_per_sqm
        self.share_value = price_per_sqm * self.area
        return self.share_value

    def improvements_value(self, current_year: int) -> float:
        """Remaining (depreciated) value of all improvements (DKK)."""
        return sum(imp.remaining_value(current_year) for imp in self.improvements)

    def max_sale_price(self, current_year: int) -> float:
        """Share value plus the remaining value of the improvements (DKK).

        Raises:
            ValueError: If the share value has not been computed yet.
        """
        if self.share_value is None:
            raise ValueError("share_value is not set; call compute_share_value() first.")
        return self.share_value + self.improvements_value(current_year)


@dataclass
class CommercialUnit(Unit):
    """A commercial unit, rented out or used by the cooperative itself."""


@dataclass
class Improvement:
    """An improvement made to a unit.

    With ``depreciation="linear"`` the value falls linearly to zero over
    ``lifespan`` years: ``cost × max(0, 1 − age / lifespan)``. With
    ``"none"`` it keeps its cost.

    Attributes:
        id: Identifier.
        year: Year the improvement was made.
        cost: Original cost (DKK).
        depreciation: ``"linear"`` or ``"none"``.
        lifespan: Depreciation period in years (> 0 for linear).
    """

    id: str
    year: int
    cost: float
    depreciation: DepreciationModel = "linear"
    lifespan: int = 10

    def __post_init__(self) -> None:
        check_choice("depreciation", self.depreciation, DepreciationModel)
        if self.depreciation == "linear" and self.lifespan <= 0:
            raise ValueError("lifespan must be positive for linear depreciation.")

    def remaining_value(self, current_year: int) -> float:
        """Value at ``current_year`` (DKK); full cost if dated in the future."""
        age = current_year - self.year
        if self.depreciation == "none" or age < 0:
            return self.cost
        return self.cost * max(0.0, 1.0 - age / self.lifespan)
