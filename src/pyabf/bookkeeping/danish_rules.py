"""Danish rules that matter for an andelsboligforening's books.

This is a reference and a set of checks, not legal advice. Each rule has
its source. The tax estimate is a first indication for the board and the
auditor; the auditor's and SKAT's assessment decides.

Sources (checked December 2026):

* Andelsboligforeningsloven (ABL), LBK nr. 1281 af 28/08/2020, § 5 (share
  value) and § 6 (information duty).
* BEK nr. 1333 af 11/06/2021 (oplysningspligt og nøgleoplysninger), which
  amended BEK nr. 300 af 26/03/2019: § 3 lists the key figures that must
  be notes to the annual accounts, § 4 and bilag 4 those the board presents
  to the general meeting.
* Bogføringsloven, LOV nr. 700 af 24/05/2022, and BEK nr. 297 af 2025:
  digital bookkeeping for andelsboligforeninger from the first fiscal year
  starting on or after 1 January 2026, unless net turnover (boligafgift
  included) is under DKK 300,000 in two consecutive years; records kept 5
  years from the end of the fiscal year; a description of the bookkeeping
  procedure.
* Selskabsskatteloven (SEL) § 1, stk. 1, nr. 6: an association is taxed
  only on income from business activity. Letting flats or commercial
  premises to non-members is business activity; member activity is not.
  SEL § 5, stk. 6 taxes the association when such letting stops. Den
  juridiske vejledning C.H.2.1.6.15; SKM2006.331.SR; SKM2008.790.ØLR (split
  by area). Corporate tax rate 22 % (SEL § 17).
* Momsloven § 13, stk. 1, nr. 8: letting of real property is VAT-exempt;
  § 51: voluntary registration for commercial lettings.
* Ejendomsskatteloven: grundskyld (see :mod:`pyabf.tax`); dækningsafgift
  on commercial premises where the municipality levies it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

CORPORATE_TAX_RATE = 0.22
DIGITAL_BOOKKEEPING_FROM = date(2026, 1, 1)
DIGITAL_BOOKKEEPING_TURNOVER_LIMIT = 300_000
RETENTION_YEARS = 5


@dataclass(frozen=True)
class Rule:
    """A rule with its source."""

    code: str
    title: str
    source: str
    summary_da: str
    summary_en: str
    url: str = ""


RULES: list[Rule] = [
    Rule("abl-5", "Andelsværdi", "ABL § 5, stk. 2",
         "Andelsværdien opgøres ud fra ejendommens værdi efter et af lovens principper (anskaffelsespris, "
         "valuarvurdering eller offentlig vurdering) plus foreningens øvrige aktiver minus gæld og de "
         "reserver, generalforsamlingen har besluttet. Generalforsamlingen vedtager den hvert år med "
         "årsregnskabet.",
         "The share value is the property's value by one of the statutory principles (cost, valuer's "
         "valuation or public valuation) plus other assets, minus debt and the reserves set by the general "
         "meeting. The general meeting adopts it each year with the accounts.",
         "https://www.retsinformation.dk/eli/lta/2020/1281"),
    Rule("nogle-noter", "Nøgleoplysninger i årsregnskabet", "BEK 1333/2021 (BEK 300/2019 § 3, § 4, bilag 1 og 4)",
         "Nøgleoplysningerne B1-B6, C1-C3, D1-D2, E1-E2, F1-F4, G1-G3, H1-H3, J, K1-K3, M1-M3, P og R skal "
         "stå som noter i årsregnskabet. Bestyrelsen skal forelægge F1-F3, H1, K1-K3, L1 og P for "
         "generalforsamlingen i et særskilt skema (bilag 4). Ved salg skal skemaet udleveres senest 10 "
         "arbejdsdage efter anmodning.",
         "Key figures B1-B6, C1-C3, D1-D2, E1-E2, F1-F4, G1-G3, H1-H3, J, K1-K3, M1-M3, P and R must be notes "
         "to the annual accounts. The board presents F1-F3, H1, K1-K3, L1 and P to the general meeting in a "
         "separate form (annex 4). On a sale the form is due within 10 working days of the request.",
         "https://www.retsinformation.dk/eli/lta/2021/1333"),
    Rule("bogf-digital", "Digital bogføring", "Bogføringsloven (LOV 700/2022), BEK 297/2025",
         "Andelsboligforeninger skal bogføre i et registreret digitalt bogføringssystem fra det første "
         "regnskabsår, der begynder 1. januar 2026 eller senere. Undtaget er foreninger med en omsætning "
         "(inkl. boligafgift) under 300.000 kr. to år i træk.",
         "Housing cooperatives must keep their books in a registered digital bookkeeping system from the "
         "first fiscal year starting on or after 1 January 2026, unless turnover (charges included) is "
         "under DKK 300,000 in two consecutive years.",
         "https://www.abf-rep.dk/radgivning/lov-og-fakta/okonomi/bogforing/"),
    Rule("bogf-opbevaring", "Opbevaring og bilag", "Bogføringsloven; Erhvervsstyrelsens vejledning",
         "Hver transaktion skal registreres snarest muligt med et bilag. Registreringer og bilag opbevares "
         "i 5 år fra udgangen af det regnskabsår, de vedrører. Fejl rettes ved en ny postering, ikke ved "
         "sletning.",
         "Each transaction is registered promptly with a voucher. Records and vouchers are kept for 5 years "
         "from the end of the fiscal year. Errors are corrected with a new entry, never by deletion.",
         "https://erhvervsstyrelsen.dk/vejledning-bogfoeringsloven"),
    Rule("bogf-beskrivelse", "Beskrivelse af bogføringsproceduren", "Bogføringsloven; ABF's vejledning",
         "Foreningen skal have en beskrivelse af, hvordan transaktioner registreres, hvordan materialet "
         "opbevares i 5 år, og hvem der har ansvaret.",
         "The association needs a description of how transactions are registered, how records are kept "
         "for 5 years and who is responsible.",
         "https://www.abf-rep.dk/radgivning/lov-og-fakta/okonomi/bogforing/"),
    Rule("sel-1-6", "Skattepligt ved udlejning", "SEL § 1, stk. 1, nr. 6; § 5, stk. 6; JV C.H.2.1.6.15",
         "Foreningen beskattes kun af erhvervsmæssig indkomst. Boligafgift fra andelshavere er ikke "
         "skattepligtig. Udlejning af boliger eller erhvervslokaler til ikke-medlemmer er erhvervsmæssig: "
         "lejeindtægten minus den forholdsmæssige del af udgifterne (normalt efter areal) beskattes med "
         "22 %, og der skal indgives selvangivelse. Ophører udlejningen, sker der ophørsbeskatning.",
         "Only business income is taxed. Members' charges are not taxable. Letting flats or commercial "
         "premises to non-members is business activity: the rent minus the proportional share of costs "
         "(usually by area) is taxed at 22 % and a tax return is due. When letting stops, the association "
         "is taxed on the exit.",
         "https://www.tax.dk/jv/ch/C_H_2_1_6_15.htm"),
    Rule("moms", "Moms", "Momsloven § 13, stk. 1, nr. 8; § 51",
         "Udlejning af fast ejendom er momsfri, så foreningen kan normalt ikke trække moms fra og bogfører "
         "udgifter inkl. moms. Ved erhvervsudlejning kan foreningen frivilligt lade sig momsregistrere og "
         "få fradrag for den del af momsen, der vedrører erhvervslejemålene.",
         "Letting real property is VAT-exempt, so the association normally cannot deduct VAT and books "
         "costs incl. VAT. For commercial lettings it may register voluntarily and deduct the VAT on "
         "costs for those premises.",
         "https://skat.dk"),
    Rule("ejendomsskat", "Ejendomsskatter", "Ejendomsskatteloven",
         "Foreningen betaler grundskyld af grundværdien (fra 2024 efter de nye regler med skatterabat) og "
         "evt. dækningsafgift af erhvervslokaler. Andelshaverne betaler ikke ejendomsværdiskat.",
         "The association pays land tax (grundskyld, new rules with a tax rebate from 2024) and, where "
         "levied, commercial property duty. Members pay no property value tax.",
         "https://skat.dk"),
]


def rule(code: str) -> Rule:
    """The rule with ``code``.

    Raises:
        KeyError: Unknown code.
    """
    for r in RULES:
        if r.code == code:
            return r
    raise KeyError(f"No rule {code!r}; codes: {', '.join(r.code for r in RULES)}.")


# --- corporate tax on lettings ---------------------------------------------------------------

@dataclass
class TaxAssessment:
    """A first estimate of the association's corporate tax.

    Attributes:
        letting_income: Rent from non-members (residential and commercial).
        letting_share: The part of the costs that belongs to the lettings.
        deductible_costs: Costs × share, plus costs that only concern lettings.
        taxable_income: ``letting_income - deductible_costs`` (may be negative:
            a loss can be carried forward, SEL § 12).
        estimated_tax: 22 % of a positive taxable income.
        likely_taxable: Whether the association has business income at all.
        notes_da, notes_en: Explanations and actions.
    """

    letting_income: float
    letting_share: float
    deductible_costs: float
    taxable_income: float
    estimated_tax: float
    likely_taxable: bool
    notes_da: list[str] = field(default_factory=list)
    notes_en: list[str] = field(default_factory=list)

    def notes(self, lang: str = "da") -> list[str]:
        return self.notes_da if lang == "da" else self.notes_en


def _da(value: float, decimals: int = 0) -> str:
    return f"{value:,.{decimals}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def assess_corporate_tax(*, letting_income: float, common_costs: float, letting_only_costs: float = 0.0,
                         letting_area_m2: float | None = None, total_area_m2: float | None = None,
                         total_income: float | None = None, commercial_income: float = 0.0,
                         vat_registered: bool = False) -> TaxAssessment:
    """Estimate the tax on letting to non-members (SEL § 1, stk. 1, nr. 6).

    Args:
        letting_income: Rent from non-members for the year.
        common_costs: Operating and financial expenses shared by the whole
            property (positive).
        letting_only_costs: Costs that concern only the lettings, e.g.
            dækningsafgift or GI contributions (positive).
        letting_area_m2, total_area_m2: Areas used to split common costs.
            Without them the split is by income (``total_income``), which is
            cruder: say so to the auditor.
        commercial_income: Rent from commercial premises (part of
            ``letting_income``), used for the VAT note.
    """
    if letting_income <= 0:
        return TaxAssessment(0.0, 0.0, 0.0, 0.0, 0.0, False,
                             ["Ingen lejeindtægter fra ikke-medlemmer: foreningen har normalt ingen skattepligtig "
                              "indkomst (SEL § 1, stk. 1, nr. 6). Boligafgift er ikke skattepligtig."],
                             ["No rent from non-members: the association normally has no taxable income "
                              "(SEL § 1(1)(6)). Members' charges are not taxable."])
    notes_da, notes_en = [], []
    if letting_area_m2 and total_area_m2:
        share = min(1.0, letting_area_m2 / total_area_m2)
        notes_da.append(f"Fælles udgifter fordelt efter areal: {_da(letting_area_m2)} af {_da(total_area_m2)} m² "
                        f"({_da(share * 100, 1)} %).")
        notes_en.append(f"Common costs split by area: {letting_area_m2:,.0f} of {total_area_m2:,.0f} m² ({share:.1%}).")
    else:
        share = min(1.0, letting_income / total_income) if total_income else 1.0
        notes_da.append(f"Arealer mangler: fælles udgifter er fordelt efter indtægt ({_da(share * 100, 1)} %). "
                        "Praksis er fordeling efter areal; angiv arealerne for et bedre skøn.")
        notes_en.append(f"Areas missing: common costs split by income ({share:.1%}). Practice is to split by "
                        "area; give the areas for a better estimate.")
    deductible = common_costs * share + letting_only_costs
    taxable = letting_income - deductible
    tax = max(0.0, taxable) * CORPORATE_TAX_RATE
    notes_da.append("Foreningen har erhvervsmæssig udlejning og skal indgive selvangivelse for selskaber "
                    "(SEL § 1, stk. 1, nr. 6). Lad revisor opgøre den endelige skattepligtige indkomst.")
    notes_en.append("The association has business lettings and must file a corporate tax return "
                    "(SEL § 1(1)(6)). Have the auditor compute the final taxable income.")
    if taxable < 0:
        notes_da.append("Skattemæssigt underskud: det kan fremføres til modregning i senere år (SEL § 12).")
        notes_en.append("Tax loss: it can be carried forward against later years (SEL § 12).")
    notes_da.append("Ophører udlejningen (fx når den sidste lejlighed overgår til andel), sker der "
                    "ophørsbeskatning (SEL § 5, stk. 6). Tal med revisor før beslutningen.")
    notes_en.append("If letting stops (e.g. the last let flat becomes a share), the association is taxed on "
                    "the exit (SEL § 5(6)). Talk to the auditor before deciding.")
    if commercial_income > 0 and not vat_registered:
        notes_da.append("Erhvervslejemål: overvej frivillig momsregistrering (momsloven § 51) for fradrag for "
                        "moms på udgifter til erhvervsdelen.")
        notes_en.append("Commercial lettings: consider voluntary VAT registration (VAT act § 51) to deduct VAT "
                        "on costs for the commercial part.")
    return TaxAssessment(letting_income, share, deductible, taxable, tax, True, notes_da, notes_en)


# --- compliance checks -------------------------------------------------------------------------

@dataclass(frozen=True)
class ComplianceItem:
    """A requirement and whether the books meet it (``ok``, ``todo`` or ``info``)."""

    code: str
    status: str
    text_da: str
    text_en: str

    def text(self, lang: str = "da") -> str:
        return self.text_da if lang == "da" else self.text_en


def digital_bookkeeping_required(fiscal_year_start: date, turnover_last_two_years: tuple[float, float] | None
                                 ) -> bool:
    """Whether a fiscal year must be kept in a registered digital system."""
    if fiscal_year_start < DIGITAL_BOOKKEEPING_FROM:
        return False
    if turnover_last_two_years is None:
        return True
    return not all(t < DIGITAL_BOOKKEEPING_TURNOVER_LIMIT for t in turnover_last_two_years)


def retention_until(fiscal_year_end: date) -> date:
    """The last day the year's records must be kept (5 years after the year ends)."""
    try:
        return fiscal_year_end.replace(year=fiscal_year_end.year + RETENTION_YEARS)
    except ValueError:  # 29 February
        return fiscal_year_end.replace(year=fiscal_year_end.year + RETENTION_YEARS, day=28)


def compliance_checks(*, fiscal_year_start: date, fiscal_year_end: date, turnover: float,
                      prior_turnover: float | None = None, unposted: int = 0, uncategorized: int = 0,
                      unbalanced_bank: bool = False, key_figures_missing: list[str] | None = None,
                      has_maintenance_plan: bool | None = None) -> list[ComplianceItem]:
    """What the year's books need before the accounts go to the auditor."""
    items = []
    turnovers = (prior_turnover, turnover) if prior_turnover is not None else None
    if digital_bookkeeping_required(fiscal_year_start, turnovers):
        items.append(ComplianceItem(
            "bogf-digital", "info",
            "Regnskabsåret skal bogføres i et registreret digitalt bogføringssystem (bogføringsloven). "
            "Brug denne database som arbejdsværktøj og overfør til eller afstem med det registrerede system.",
            "This fiscal year must be kept in a registered digital bookkeeping system (bookkeeping act). "
            "Use this database as a working tool and transfer to, or reconcile with, the registered system."))
    keep = retention_until(fiscal_year_end)
    items.append(ComplianceItem("bogf-opbevaring", "info",
                                f"Registreringer og bilag for året opbevares til og med {keep:%d-%m-%Y}.",
                                f"Keep the year's records and vouchers until {keep:%Y-%m-%d}."))
    if uncategorized or unposted:
        items.append(ComplianceItem(
            "bogf-loebende", "todo",
            f"{uncategorized} banklinjer uden konto og {unposted} ikke bogførte. Alle transaktioner skal "
            "registreres med bilag.",
            f"{uncategorized} bank lines without an account and {unposted} not posted. Every transaction "
            "must be registered with a voucher."))
    else:
        items.append(ComplianceItem("bogf-loebende", "ok", "Alle importerede banklinjer er bogført.",
                                    "All imported bank lines are posted."))
    if unbalanced_bank:
        items.append(ComplianceItem(
            "bankafstemning", "todo",
            "Bankkontoens saldo i bogføringen stemmer ikke med kontoudtoget. Afstem før regnskabet afsluttes.",
            "The bank account's book balance does not match the statement. Reconcile before closing."))
    missing = key_figures_missing or []
    if missing:
        items.append(ComplianceItem(
            "nogle-noter", "todo",
            "Nøgleoplysninger, der skal udfyldes manuelt i noterne: " + ", ".join(missing) + ".",
            "Key figures to fill in by hand in the notes: " + ", ".join(missing) + "."))
    if has_maintenance_plan is False:
        items.append(ComplianceItem(
            "vedligeholdelsesplan", "todo",
            "Der er ingen vedligeholdelsesplan (nøgleoplysning L1). Den skal udleveres ved salg, hvis den findes, "
            "og er grundlaget for henlæggelser.",
            "There is no maintenance plan (key figure L1). It must be handed over on a sale if one exists, and "
            "it is the basis for reserves."))
    return items
