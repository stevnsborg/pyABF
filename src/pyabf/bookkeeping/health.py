"""Financial health signals with plain-language advice.

:func:`assess` turns a handful of metrics into traffic-light signals
(``ok``, ``watch``, ``act``), each with a Danish and English message and
what the board can do about it. The thresholds in :data:`THRESHOLDS` are
rules of thumb, not law; pass your own to :func:`assess` to change them.
Metrics that are not given are skipped.
"""

from __future__ import annotations

from dataclasses import dataclass

LEVELS = ("ok", "watch", "act")

#: ``metric: (watch, act)``. For "higher is better" metrics a value below
#: ``watch`` gives *watch* and below ``act`` gives *act*; for "lower is
#: better" metrics (marked in :data:`LOWER_IS_BETTER`) the other way round.
THRESHOLDS: dict[str, tuple[float, float]] = {
    "liquidity_months": (6.0, 3.0),          # cash ÷ monthly outgoings
    "result_before_repayments": (0.0, 0.0),  # overskud før afdrag, DKK
    "result_after_repayments": (0.0, -1.0),  # cash result after afdrag, DKK
    "expense_variance_pct": (5.0, 10.0),     # expenses year-to-date over budget, %
    "income_variance_pct": (2.0, 5.0),       # income year-to-date under budget, %
    "maintenance_per_m2": (100.0, 50.0),     # maintenance, DKK per m² per year
    "reserve_pct": (2.0, 0.5),               # GF reserves ÷ property value, %
    "equity_ratio_pct": (30.0, 15.0),        # friværdi ÷ property value, %
    "arrears_pct": (1.0, 3.0),               # arrears ÷ annual boligafgift, %
    "uncategorized": (1.0, 20.0),            # bank lines without an account
    "unposted": (1.0, 50.0),                 # categorised bank lines not yet posted
}
LOWER_IS_BETTER = {"expense_variance_pct", "income_variance_pct", "arrears_pct", "uncategorized", "unposted"}


@dataclass(frozen=True)
class HealthSignal:
    """One health signal.

    Attributes:
        code: The metric (a key of :data:`THRESHOLDS`).
        level: ``ok``, ``watch`` or ``act``.
        value: The metric's value.
        message_da, message_en: What the value means.
        advice_da, advice_en: What to do (empty when ``ok``).
    """

    code: str
    level: str
    value: float
    message_da: str
    message_en: str
    advice_da: str = ""
    advice_en: str = ""

    def message(self, lang: str = "da") -> str:
        return self.message_da if lang == "da" else self.message_en

    def advice(self, lang: str = "da") -> str:
        return self.advice_da if lang == "da" else self.advice_en


def _num(v: float, decimals: int = 0) -> str:
    return f"{v:,.{decimals}f}".replace(",", "X").replace(".", ",").replace("X", ".")


# code: (message_da, message_en, advice_da, advice_en); {v} is the formatted value.
_TEXTS: dict[str, tuple[str, str, str, str]] = {
    "liquidity_months": (
        "Likviditeten svarer til {v} måneders udgifter.",
        "Cash covers {v} months of outgoings.",
        "Hold mindst 3-6 måneders udgifter som buffer. Udskyd ikke-akutte udgifter, eller vedtag en "
        "stigning i boligafgiften eller en kassekredit.",
        "Keep 3-6 months of outgoings as a buffer. Defer non-urgent spending, or adopt a charge "
        "increase or an overdraft facility."),
    "result_before_repayments": (
        "Resultat før afdrag: {v} kr.",
        "Result before repayments: DKK {v}.",
        "Et underskud før afdrag tærer på egenkapitalen. Gennemgå budgettet og overvej at hæve "
        "boligafgiften til næste år.",
        "A deficit before repayments erodes equity. Review the budget and consider raising the "
        "charges for next year."),
    "result_after_repayments": (
        "Likviditetsresultat efter afdrag: {v} kr.",
        "Cash result after repayments: DKK {v}.",
        "Foreningen betaler mere ud, end den får ind, når afdrag regnes med. Det kan gå et år eller to "
        "med en god buffer, men ikke varigt.",
        "The association pays out more than it takes in once repayments are counted. A buffer can "
        "carry that for a year or two, not for good."),
    "expense_variance_pct": (
        "Udgifterne ligger {v} % over budget.",
        "Expenses are {v} % over budget.",
        "Find de konti, der trækker op, i rapportens afvigelsesliste. Skyldes det timing "
        "(fx forsikring betalt forud), eller er det en reel overskridelse?",
        "Find the accounts behind it in the report's variance list. Is it timing (e.g. insurance "
        "paid in advance) or a real overspend?"),
    "income_variance_pct": (
        "Indtægterne ligger {v} % under budget.",
        "Income is {v} % under budget.",
        "Tjek restancer og tomme lejemål. Manglende boligafgift skal rykkes efter vedtægterne.",
        "Check arrears and empty lettings. Unpaid charges must be chased as the bylaws say."),
    "maintenance_per_m2": (
        "Vedligeholdelse: {v} kr. pr. m² om året.",
        "Maintenance: DKK {v} per m² per year.",
        "Lavt vedligehold sparer penge nu, men flytter regningen til fremtiden og kan give fradrag ved "
        "salg. Få en vedligeholdelsesplan og henlæg efter den.",
        "Low maintenance saves money now but moves the bill to the future. Get a maintenance plan "
        "and set money aside according to it."),
    "reserve_pct": (
        "Generalforsamlingsbestemte reserver: {v} % af ejendomsværdien.",
        "Reserves set by the general meeting: {v} % of the property value.",
        "Reserver holder andelsværdien stabil, når ejendomsværdien falder eller større arbejder "
        "kommer. Overvej at foreslå en reserve på generalforsamlingen.",
        "Reserves keep the share value stable when the property value falls or large works come up. "
        "Consider proposing a reserve to the general meeting."),
    "equity_ratio_pct": (
        "Friværdi: {v} % af ejendommens værdi.",
        "Equity: {v} % of the property value.",
        "Lav friværdi gør foreningen sårbar over for fald i ejendomsværdien og stigende renter. "
        "Undgå ny gæld og overvej ekstraordinære afdrag.",
        "Low equity makes the association vulnerable to falling property values and rising rates. "
        "Avoid new debt and consider extra repayments."),
    "arrears_pct": (
        "Restancer: {v} % af den årlige boligafgift.",
        "Arrears: {v} % of the annual charges.",
        "Ryk skyldnere skriftligt og følg vedtægternes regler om eksklusion. Restancer skal med i "
        "nøgleoplysninger ved salg.",
        "Send written reminders and follow the bylaws on exclusion. Arrears must be settled when a "
        "unit is sold."),
    "uncategorized": (
        "{v} banklinjer mangler en konto.",
        "{v} bank lines have no account.",
        "Giv hver linje en konto (eller en regel, så det sker automatisk). Rapporterne er ufuldstændige "
        "indtil da.",
        "Give each line an account (or a rule so it happens automatically). Reports are incomplete "
        "until then."),
    "unposted": (
        "{v} banklinjer er ikke bogført.",
        "{v} bank lines are not posted.",
        "Bogfør dem, så de kommer med i regnskabet. Bogføringsloven kræver løbende registrering.",
        "Post them so they count in the accounts. The bookkeeping act requires timely registration."),
}

# Variance metrics below zero are good news; they get their own wording.
_TEXTS_BELOW_ZERO = {
    "expense_variance_pct": ("Udgifterne ligger {v} % under budget.", "Expenses are {v} % under budget.", "", ""),
    "income_variance_pct": ("Indtægterne ligger {v} % over budget.", "Income is {v} % over budget.", "", ""),
}

_DECIMALS = {"liquidity_months": 1, "expense_variance_pct": 1, "income_variance_pct": 1, "reserve_pct": 1,
             "equity_ratio_pct": 0, "arrears_pct": 1}


def level_of(code: str, value: float, thresholds: dict[str, tuple[float, float]] | None = None) -> str:
    """``ok``, ``watch`` or ``act`` for one metric."""
    watch, act = (thresholds or THRESHOLDS)[code]
    if code in LOWER_IS_BETTER:
        return "act" if value >= act else "watch" if value >= watch else "ok"
    return "act" if value < act else "watch" if value < watch else "ok"


def assess(metrics: dict[str, float | None],
           thresholds: dict[str, tuple[float, float]] | None = None) -> list[HealthSignal]:
    """Signals for the metrics given, worst first.

    Unknown metric names raise ``KeyError``; ``None`` values are skipped.
    """
    limits = {**THRESHOLDS, **(thresholds or {})}
    signals = []
    for code, value in metrics.items():
        if code not in limits:
            raise KeyError(f"Unknown health metric {code!r}; known: {', '.join(THRESHOLDS)}.")
        if value is None:
            continue
        level = level_of(code, value, limits)
        v = _num(value, _DECIMALS.get(code, 0))
        mda, men, ada, aen = _TEXTS_BELOW_ZERO[code] if value < 0 and code in _TEXTS_BELOW_ZERO else _TEXTS[code]
        if code in _TEXTS_BELOW_ZERO and value < 0:
            v = _num(-value, _DECIMALS.get(code, 0))
        signals.append(HealthSignal(code, level, float(value), mda.format(v=v), men.format(v=v),
                                    "" if level == "ok" else ada, "" if level == "ok" else aen))
    return sorted(signals, key=lambda s: -LEVELS.index(s.level))
