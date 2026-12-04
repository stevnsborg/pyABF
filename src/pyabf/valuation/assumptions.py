"""The inputs of the DCF valuation (valuarvurdering).

    ValuationAssumptions          the object passed to DCFModel
    ├── PropertyDescription       areas
    ├── RentAssumptions           rent levels and rent roll
    ├── ModernizationPlan         area, cost and pace of §19.2 modernization
    ├── OperatingCostAssumptions  operating costs (driftsudgifter)
    ├── CapitalReturnAssumptions  kapitalafkast (informational)
    ├── ImprovementAllowance[]    forbedringstillæg (informational)
    └── EconomicAssumptions       inflation, required return, budget period

Everything defaults to zero or empty except the economic parameters, so a
valuation is driven by the values passed in. All amounts are DKK per year
in base-year prices unless noted.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields


@dataclass
class PropertyDescription:
    """Areas of the property (m²).

    Attributes:
        total_building_area: Total building area per BBR; the per-m²
            denominator of the result.
        residential_area: Residential area.
        commercial_area: Commercial area.
        basement_area, roof_area: Basement and roof floor areas.
        land_area: Land area per the title deed.
    """

    total_building_area: float = 0.0
    residential_area: float = 0.0
    commercial_area: float = 0.0
    basement_area: float = 0.0
    roof_area: float = 0.0
    land_area: float = 0.0


@dataclass
class RentAssumptions:
    """Rent levels.

    Income in the projection is the existing rent roll
    (``total_base_residential_rent``), the commercial rent, and the uplift
    ``modernized_rent_per_sqm − base_rent_per_sqm`` per modernized m²
    (Lejeloven §19 stk. 2).

    Attributes:
        base_rent_per_sqm: Current average residential rent (DKK/m²).
        modernized_rent_per_sqm: Total rent of a modernized unit (DKK/m²).
        commercial_rent_per_sqm: Commercial rent (DKK/m², informational).
        total_base_residential_rent: The residential rent roll (DKK).
        total_commercial_rent: Total commercial rent (DKK).
    """

    base_rent_per_sqm: float = 0.0
    modernized_rent_per_sqm: float = 0.0
    commercial_rent_per_sqm: float = 0.0
    total_base_residential_rent: float = 0.0
    total_commercial_rent: float = 0.0

    @property
    def uplift_per_sqm(self) -> float:
        """Extra rent per modernized m² (DKK/m²)."""
        return self.modernized_rent_per_sqm - self.base_rent_per_sqm


@dataclass
class ModernizationPlan:
    """Phased modernization of residential units as tenants move out.

    The same area is modernized every year until ``total_area_sqm`` is
    done. Work done in year *t* earns the higher rent from year *t + 1*.

    Attributes:
        total_area_sqm: Area to modernize (m²).
        cost_per_sqm: One-off cost per m² (DKK/m²).
        duration_years: Years to modernize the whole area (when
            ``vacancy_rate`` is 0).
        vacancy_rate: Share of the area vacated (and modernized) per year;
            overrides ``duration_years`` when > 0.
    """

    total_area_sqm: float = 0.0
    cost_per_sqm: float = 0.0
    duration_years: int = 15
    vacancy_rate: float = 0.0

    @property
    def area_per_year(self) -> float:
        """Area modernized per year (m²)."""
        if self.vacancy_rate > 0:
            return self.total_area_sqm * self.vacancy_rate
        return self.total_area_sqm / self.duration_years if self.duration_years > 0 else 0.0

    @property
    def annual_cost_base(self) -> float:
        """Modernization cost per year, base-year prices (DKK)."""
        return self.area_per_year * self.cost_per_sqm


@dataclass
class OperatingCostAssumptions:
    """Operating costs (driftsudgifter), base-year DKK.

    Either set ``total_operating_cost`` directly, or the lines (plus
    ``other`` for lines without a field), and leave the total ``None``.

    Attributes:
        property_tax: Grundskyld.
        pest_control: Rottebekæmpelse.
        chimney_sweep: Skorstensfejning.
        sidewalk_cleaning: Renholdelse, fortov.
        waste_collection: Dagrenovation og renholdelsesgebyr.
        water: Vand.
        insurance: Forsikringer.
        electricity: Elektricitet.
        caretaker: Vicevært, renholdelse, abonnementer.
        administration: Administration og revision.
        exterior_maintenance_per_sqm: Udvendig vedligeholdelse per m²
            building area.
        interior_maintenance_per_sqm: Indvendig vedligeholdelse per m²
            residential area.
        heating_accounts: Varme- og vandregnskab.
        other: More lines ``{name: amount}``.
        total_operating_cost: The total; overrides the lines when set.
    """

    property_tax: float = 0.0
    pest_control: float = 0.0
    chimney_sweep: float = 0.0
    sidewalk_cleaning: float = 0.0
    waste_collection: float = 0.0
    water: float = 0.0
    insurance: float = 0.0
    electricity: float = 0.0
    caretaker: float = 0.0
    administration: float = 0.0
    exterior_maintenance_per_sqm: float = 0.0
    interior_maintenance_per_sqm: float = 0.0
    heating_accounts: float = 0.0
    other: dict[str, float] = field(default_factory=dict)
    total_operating_cost: float | None = None

    def compute_total(self, property: PropertyDescription) -> float:
        """The total: ``total_operating_cost`` if set, else the lines (DKK)."""
        if self.total_operating_cost is not None:
            return self.total_operating_cost
        return (sum(getattr(self, name) for name in OPERATING_AMOUNT_FIELDS)
                + sum(self.other.values())
                + self.exterior_maintenance_per_sqm * property.total_building_area
                + self.interior_maintenance_per_sqm * property.residential_area)


#: Operating-cost fields that are annual amounts (DKK): not per m², ``other`` or the total.
OPERATING_AMOUNT_FIELDS: tuple[str, ...] = tuple(
    f.name for f in fields(OperatingCostAssumptions)
    if not f.name.endswith("_per_sqm") and f.name not in ("other", "total_operating_cost")
)


@dataclass
class CapitalReturnAssumptions:
    """Capital return (kapitalafkast), for the report only.

    Assumed to be part of the rent roll; not added in the projection.

    Attributes:
        assessment_per_sqm: 15th general assessment per m² (DKK/m²).
        assessment_pct: Share of the assessment used for the return.
        technical_installations: Years' worth of return for technical
            installations.
    """

    assessment_per_sqm: float = 0.0
    assessment_pct: float = 0.07
    technical_installations: float = 0.0


@dataclass
class ImprovementAllowance:
    """An improvement passed on in the rent (forbedringstillæg).

    Annual allowance: ``cost × improvement_fraction × yield_rate``. Like
    the capital return it is assumed to be in the rent roll; it is listed
    in reports but not added in the projection.
    """

    name: str
    year: int
    cost: float
    improvement_fraction: float
    yield_rate: float

    @property
    def annual_allowance(self) -> float:
        return self.cost * self.improvement_fraction * self.yield_rate


@dataclass
class EconomicAssumptions:
    """Discounting.

    Attributes:
        inflation_rate: Annual inflation (default 2 %).
        required_real_return: Required real return (afkastkrav, default
            3.25 %).
        evaluation_period: Years in the budget period (default 15); then
            the cash flow is stable.
    """

    inflation_rate: float = 0.02
    required_real_return: float = 0.0325
    evaluation_period: int = 15

    @property
    def discount_rate(self) -> float:
        """Nominal discount rate: inflation + real return."""
        return self.inflation_rate + self.required_real_return

    @property
    def stabilised_yield(self) -> float:
        """Cap rate of the terminal value (Gordon growth): the real return."""
        return self.required_real_return


@dataclass
class ValuationAssumptions:
    """All inputs of a DCF valuation; pass it to :class:`~pyabf.valuation.DCFModel`.

    Attributes:
        property_desc, rent, modernization, operating, capital_return,
            improvements, economic: See the classes above.
        energy_label_cost: One-off cost (DKK) in year 1 to reach energy
            label C.
        other_construction_costs_per_year: Other building costs per year
            during the budget period (DKK).
    """

    property_desc: PropertyDescription = field(default_factory=PropertyDescription)
    rent: RentAssumptions = field(default_factory=RentAssumptions)
    modernization: ModernizationPlan = field(default_factory=ModernizationPlan)
    operating: OperatingCostAssumptions = field(default_factory=OperatingCostAssumptions)
    capital_return: CapitalReturnAssumptions = field(default_factory=CapitalReturnAssumptions)
    improvements: list[ImprovementAllowance] = field(default_factory=list)
    economic: EconomicAssumptions = field(default_factory=EconomicAssumptions)
    energy_label_cost: float = 0.0
    other_construction_costs_per_year: float = 0.0

    @property
    def total_improvement_allowance(self) -> float:
        """Sum of the annual improvement allowances (DKK)."""
        return sum(imp.annual_allowance for imp in self.improvements)

    @property
    def total_operating_cost(self) -> float:
        """Operating costs, base year (DKK)."""
        return self.operating.compute_total(self.property_desc)

    def summary_dict(self) -> dict[str, float | int]:
        """The key inputs as a flat ``{label: value}`` dict."""
        p, r, m, e = self.property_desc, self.rent, self.modernization, self.economic
        return {
            "Residential area (m²)": p.residential_area,
            "Commercial area (m²)": p.commercial_area,
            "Total building area (m²)": p.total_building_area,
            "Base rent (DKK/m²/yr)": r.base_rent_per_sqm,
            "Modernized rent (DKK/m²/yr)": r.modernized_rent_per_sqm,
            "Commercial rent (DKK/m²/yr)": r.commercial_rent_per_sqm,
            "Total base residential rent (DKK)": r.total_base_residential_rent,
            "Total commercial rent (DKK)": r.total_commercial_rent,
            "Modernization area (m²)": m.total_area_sqm,
            "Modernization cost (DKK/m²)": m.cost_per_sqm,
            "Modernization duration (years)": m.duration_years,
            "Area per year (m²)": m.area_per_year,
            "Total operating cost (DKK)": self.total_operating_cost,
            "Total improvement allowance (DKK)": self.total_improvement_allowance,
            "Inflation rate": e.inflation_rate,
            "Required real return": e.required_real_return,
            "Discount rate (nominal)": e.discount_rate,
            "Evaluation period (years)": e.evaluation_period,
        }
