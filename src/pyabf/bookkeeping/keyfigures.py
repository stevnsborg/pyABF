"""Key figures (nøgleoplysninger) for the annual accounts.

The figures the board must put in the notes and present to the general
meeting (BEK 1333/2021, bilag 1 and 4) that can be computed from the
books: H1-H3, J, K1-K3, M1-M3, P, R and F2-F4. The rest (A-G, I, L, N,
O, Q) are facts about the association that the board fills in; they are
listed in :data:`MANUAL_CODES`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

import pandas as pd

from .._validation import check_choice

if TYPE_CHECKING:
    from ..cooperative import HousingCooperative

Principle = Literal["anskaffelsespris", "valuarvurdering", "offentlig_vurdering"]

#: Key figures that cannot be computed from the books.
MANUAL_CODES = ("A1-A3", "B1-B6", "C1-C3", "D1-D2", "E1-E2", "F1", "G1-G3", "I", "L1-L5", "N", "O", "Q")


@dataclass
class KeyFigureInputs:
    """Facts the books do not hold.

    Attributes:
        share_area_m2: Area of the andelsboliger (andels-m², B1). Required.
        total_area_m2: Total BBR area (B6); default ``share_area_m2`` plus
            the let areas.
        residential_let_area_m2: Area of flats let to non-members (B3).
        commercial_let_area_m2: Area of commercial lettings (B4).
        principle: Valuation principle for the share value (F1).
        property_value: The property's value by that principle (F2);
            default its book value.
        gf_reserves: Reserves set by the general meeting (F3); default the
            balance of the ``reserver`` accounts.
        debt_market_value: Mortgage debt at market value (kursværdi), used
            in the share value when the bylaws say so; default book value.
        adopted_share_value_per_m2: The share value per m² the general meeting
            adopted, if it differs from the computed one (K1).
        maintenance_plan: Whether a maintenance plan exists (L1).
    """

    share_area_m2: float
    total_area_m2: float | None = None
    residential_let_area_m2: float = 0.0
    commercial_let_area_m2: float = 0.0
    principle: Principle = "valuarvurdering"
    property_value: float | None = None
    gf_reserves: float | None = None
    debt_market_value: float | None = None
    adopted_share_value_per_m2: float | None = None
    maintenance_plan: bool | None = None

    def __post_init__(self) -> None:
        if self.share_area_m2 <= 0:
            raise ValueError("share_area_m2 must be positive.")
        check_choice("principle", self.principle, Principle)

    @property
    def area_total(self) -> float:
        return self.total_area_m2 or (self.share_area_m2 + self.residential_let_area_m2
                                      + self.commercial_let_area_m2)

    @property
    def letting_area_m2(self) -> float:
        return self.residential_let_area_m2 + self.commercial_let_area_m2

    @classmethod
    def from_cooperative(cls, coop: HousingCooperative, **overrides) -> KeyFigureInputs:
        """Areas from the cooperative's units, debt at market value from its loans."""
        from ..units import CommercialUnit

        share = sum(u.area for u in coop.units if not isinstance(u, CommercialUnit) and not u.is_rental)
        res_let = sum(u.area for u in coop.units if not isinstance(u, CommercialUnit) and u.is_rental)
        com_let = sum(u.area for u in coop.units if isinstance(u, CommercialUnit) and u.is_rental)
        values = {"share_area_m2": share, "total_area_m2": sum(u.area for u in coop.units),
                  "residential_let_area_m2": res_let, "commercial_let_area_m2": com_let,
                  "debt_market_value": coop.total_debt_market_value if coop.loans else None}
        return cls(**{**values, **overrides})


@dataclass(frozen=True)
class KeyFigure:
    code: str
    label_da: str
    label_en: str
    value: float | None
    unit: str
    note: str = ""

    def label(self, lang: str = "da") -> str:
        return self.label_da if lang == "da" else self.label_en


@dataclass
class KeyFigures:
    """The computed key figures, in schema order."""

    figures: list[KeyFigure] = field(default_factory=list)

    def get(self, code: str) -> KeyFigure | None:
        return next((f for f in self.figures if f.code == code), None)

    def value(self, code: str) -> float | None:
        f = self.get(code)
        return f.value if f else None

    def to_frame(self, lang: str = "da") -> pd.DataFrame:
        return pd.DataFrame([{"code": f.code, "label": f.label(lang), "value": f.value, "unit": f.unit,
                              "note": f.note} for f in self.figures],
                            columns=["code", "label", "value", "unit", "note"])

    @property
    def missing(self) -> list[str]:
        """Codes the board must fill in, including computed ones without a value."""
        return [*MANUAL_CODES, *(f.code for f in self.figures if f.value is None)]


def compute_key_figures(inputs: KeyFigureInputs, *, boligafgift: float, residential_rent: float,
                        commercial_rent: float, results_before_repayments: list[float | None],
                        maintenance_ongoing: list[float | None], maintenance_restoration: list[float | None],
                        repayments: list[float | None], property_book_value: float, current_assets: float,
                        mortgage_debt: float, other_liabilities: float, reserves: float) -> KeyFigures:
    """Compute the key figures.

    Lists are for the last three years, oldest first (``None`` = no data);
    the last item is this year. Amounts are positive.
    """
    a = inputs.share_area_m2
    total = inputs.area_total
    prop = inputs.property_value if inputs.property_value is not None else property_book_value
    reserves_gf = inputs.gf_reserves if inputs.gf_reserves is not None else reserves
    debt = inputs.debt_market_value if inputs.debt_market_value is not None else mortgage_debt
    liabilities = debt + other_liabilities

    def per(v: float | None, area: float) -> float | None:
        return None if v is None or not area else round(v / area, 2)

    technical = (prop + current_assets - liabilities) / a
    share_value = inputs.adopted_share_value_per_m2 if inputs.adopted_share_value_per_m2 is not None else (
        technical - reserves_gf / a)
    years = ("forrige år", "sidste år", "i år")
    years_en = ("two years ago", "last year", "this year")

    figs = [
        KeyFigure("F2", "Ejendommens værdi ved det anvendte vurderingsprincip",
                  "Property value by the principle used", round(prop, 2), "kr.", inputs.principle),
        KeyFigure("F2/m²", "Ejendommens værdi pr. m²", "Property value per m²", per(prop, total), "kr./m²"),
        KeyFigure("F3", "Generalforsamlingsbestemte reserver", "Reserves set by the general meeting",
                  round(reserves_gf, 2), "kr."),
        KeyFigure("F4", "Reserver i procent af ejendomsværdi", "Reserves as % of property value",
                  round(reserves_gf / prop * 100, 2) if prop else None, "%"),
        KeyFigure("H1", "Boligafgift", "Member charges", per(boligafgift, a), "kr./andels-m²/år"),
        KeyFigure("H2", "Erhvervslejeindtægter", "Commercial rent", per(commercial_rent, inputs.commercial_let_area_m2),
                  "kr./m² erhverv/år", "" if inputs.commercial_let_area_m2 else "intet erhvervsareal angivet"),
        KeyFigure("H3", "Boliglejeindtægter", "Residential rent",
                  per(residential_rent, inputs.residential_let_area_m2), "kr./m² udlejet/år",
                  "" if inputs.residential_let_area_m2 else "intet udlejet boligareal angivet"),
    ]
    for i, v in enumerate(results_before_repayments[-3:]):
        figs.append(KeyFigure(f"J ({years[i]})", "Årets overskud før afdrag", f"Surplus before repayments "
                              f"({years_en[i]})", per(v, a), "kr./andels-m²"))
    figs += [
        KeyFigure("K1", "Andelsværdi", "Share value", round(share_value, 2), "kr./andels-m²",
                  "vedtaget" if inputs.adopted_share_value_per_m2 is not None else "beregnet, ABL § 5"),
        KeyFigure("K2", "Gæld ÷ omsætningsaktiver", "Debt less current assets",
                  round((liabilities - current_assets) / a, 2), "kr./andels-m²"),
        KeyFigure("K3", "Teknisk andelsværdi", "Technical share value", round(technical, 2), "kr./andels-m²",
                  "før generalforsamlingsbestemte reserver"),
    ]
    for code, label, label_en, values in (
            ("M1", "Vedligeholdelse, løbende", "Maintenance, ongoing", maintenance_ongoing),
            ("M2", "Vedligeholdelse, genopretning og renovering", "Maintenance, restoration", maintenance_restoration)):
        for i, v in enumerate(values[-3:]):
            figs.append(KeyFigure(f"{code} ({years[i]})", label, f"{label_en} ({years_en[i]})", per(v, total),
                                  "kr./m²"))
    for i, (v1, v2) in enumerate(zip(maintenance_ongoing[-3:], maintenance_restoration[-3:], strict=True)):
        both = None if v1 is None and v2 is None else (v1 or 0) + (v2 or 0)
        figs.append(KeyFigure(f"M3 ({years[i]})", "Vedligehold i alt", f"Maintenance total ({years_en[i]})",
                              per(both, total), "kr./m²"))
    equity = property_book_value - liabilities
    pct = f"{equity / property_book_value * 100:.1f}".replace(".", ",") if property_book_value else ""
    figs.append(KeyFigure("P", "Friværdi", "Equity in the property", round(equity, 2), "kr.",
                          f"{pct} % af regnskabsmæssig værdi" if pct else ""))
    for i, v in enumerate(repayments[-3:]):
        figs.append(KeyFigure(f"R ({years[i]})", "Årets afdrag", f"Repayments ({years_en[i]})", per(v, a),
                              "kr./andels-m²"))
    return KeyFigures(figs)
