"""Monthly and annual reports from the general ledger.

Both reports read a *postings* table, one row per journal line with the
columns ``date``, ``account`` and ``amount`` (debit positive) and
optionally ``voucher``, ``text`` and ``source``. :meth:`Ledger.postings`
and the database (``oa.journal_line``) both produce it. Budgets are
``{account number: annual amount}`` in the same sign convention as
:mod:`pyabf.budget`: expenses positive, income negative.

In the reports themselves every amount has its natural sign: income,
expenses, assets, liabilities and equity are all shown positive.

* :func:`monthly_report`: the month and the year to date per account and
  group, against a pro-rata (or seasonal) budget, a full-year forecast,
  cash per bank account, the month's largest expenses and health signals.
* :func:`annual_report`: income statement against budget and last year,
  balance sheet, cash result after repayments, next year's budget, key
  figures (nøgleoplysninger), a corporate-tax estimate, compliance items
  and health signals.

Each report renders to Markdown (:meth:`to_markdown`), Excel
(:meth:`to_excel`) and plain data (:meth:`to_dict`), in Danish or English.
"""

from __future__ import annotations

import io
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from .chart import GROUPS, ChartOfAccounts
from .danish_rules import ComplianceItem, TaxAssessment, assess_corporate_tax, compliance_checks
from .health import HealthSignal, assess
from .keyfigures import KeyFigureInputs, KeyFigures, compute_key_figures

INCOME_SECTIONS = ("operating_income", "financial_income")
EXPENSE_SECTIONS = ("operating_expense", "financial_expense")
MAINTENANCE_GROUPS = ("vedligehold_loebende", "vedligehold_genopretning")

# --- labels ------------------------------------------------------------------------------------

_L: dict[str, tuple[str, str]] = {
    "monthly_title": ("Månedsrapport", "Monthly report"),
    "annual_title": ("Årsrapport", "Annual report"),
    "summary": ("Overblik", "Summary"),
    "income": ("Indtægter", "Income"),
    "expenses": ("Udgifter", "Expenses"),
    "income_total": ("Indtægter i alt", "Total income"),
    "operating_expenses": ("Driftsudgifter i alt", "Total operating expenses"),
    "operating_result": ("Resultat før finansielle poster", "Result before financial items"),
    "financial_net": ("Finansielle poster, netto", "Financial items, net"),
    "result": ("Årets resultat (overskud før afdrag)", "Result for the year (before repayments)"),
    "result_ytd": ("Resultat år til dato", "Result year to date"),
    "depreciation_back": ("Tilbageført afskrivning", "Depreciation added back"),
    "repayments": ("Afdrag på prioritetsgæld", "Mortgage repayments"),
    "cash_result": ("Likviditetsresultat efter afdrag", "Cash result after repayments"),
    "account": ("Konto", "Account"),
    "name": ("Navn", "Name"),
    "group": ("Gruppe", "Group"),
    "month": ("Måned", "Month"),
    "ytd": ("År til dato", "Year to date"),
    "budget_ytd": ("Budget til dato", "Budget to date"),
    "budget_year": ("Budget året", "Budget, year"),
    "forecast": ("Forventet året", "Forecast, year"),
    "variance": ("Afvigelse", "Variance"),
    "variance_pct": ("Afv. %", "Var. %"),
    "actual": ("Realiseret", "Actual"),
    "budget": ("Budget", "Budget"),
    "prior": ("Sidste år", "Last year"),
    "next_budget": ("Budget næste år", "Budget next year"),
    "change": ("Ændring", "Change"),
    "cash": ("Likvider", "Cash"),
    "opening": ("Primo", "Opening"),
    "movement": ("Bevægelse", "Movement"),
    "closing": ("Ultimo", "Closing"),
    "largest": ("Månedens største udgifter", "Largest expenses this month"),
    "date": ("Dato", "Date"),
    "voucher": ("Bilag", "Voucher"),
    "text": ("Tekst", "Text"),
    "amount": ("Beløb", "Amount"),
    "flags": ("Konti der afviger fra budget", "Accounts off budget"),
    "health": ("Økonomisk sundhed", "Financial health"),
    "advice": ("Råd", "Advice"),
    "income_statement": ("Resultatopgørelse", "Income statement"),
    "balance_sheet": ("Balance", "Balance sheet"),
    "assets": ("Aktiver", "Assets"),
    "assets_total": ("Aktiver i alt", "Total assets"),
    "liabilities_equity": ("Passiver", "Liabilities and equity"),
    "liabilities_total": ("Passiver i alt", "Total liabilities and equity"),
    "unclosed_result": ("Årets resultat, ikke overført", "Result not yet transferred"),
    "check": ("Difference (skal være 0)", "Difference (must be 0)"),
    "budget_section": ("Budget", "Budget"),
    "key_figures": ("Nøgleoplysninger", "Key figures"),
    "code": ("Kode", "Code"),
    "value": ("Værdi", "Value"),
    "unit": ("Enhed", "Unit"),
    "note": ("Note", "Note"),
    "tax": ("Skat og moms", "Tax and VAT"),
    "letting_income": ("Lejeindtægter fra ikke-medlemmer", "Rent from non-members"),
    "deductible": ("Fradragsberettigede udgifter (skøn)", "Deductible costs (estimate)"),
    "taxable": ("Skattepligtig indkomst (skøn)", "Taxable income (estimate)"),
    "est_tax": ("Selskabsskat 22 % (skøn)", "Corporate tax 22 % (estimate)"),
    "compliance": ("Krav og tjekliste", "Requirements and checklist"),
    "status": ("Status", "Status"),
    "accounts": ("Konti", "Accounts"),
    "no_data": ("Ingen data.", "No data."),
    "disclaimer": ("Tallene er bestyrelsens arbejdstal. Det reviderede årsregnskab og revisors opgørelser "
                   "går forud.", "These are the board's working figures. The audited accounts and the "
                   "auditor's figures take precedence."),
}
_LEVEL = {"ok": ("OK", "OK"), "watch": ("Hold øje", "Watch"), "act": ("Handling", "Act")}
_STATUS = {"ok": ("OK", "OK"), "todo": ("Mangler", "To do"), "info": ("Info", "Info")}


def _t(key: str, lang: str) -> str:
    return _L[key][0 if lang == "da" else 1]


def fmt_amount(value: float | None, lang: str = "da", decimals: int = 0) -> str:
    """``1234567.8`` → ``"1.234.568"`` (da) or ``"1,234,568"`` (en); ``None`` → ``""``."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    s = f"{value:,.{decimals}f}"
    if s in ("-0", "-0.0", "-0.00"):
        s = s[1:]
    return s.replace(",", "X").replace(".", ",").replace("X", ".") if lang == "da" else s


def _records(df: pd.DataFrame) -> list[dict[str, Any]]:
    """Rows as dicts with NaN turned into None (valid JSON)."""
    return df.astype(object).where(df.notna(), None).to_dict("records")


def _row_label(row: Mapping[str, Any], lang: str) -> str:
    if row["row"] == "group":
        return GROUPS[row["key"]].name(lang)
    return f"**{_t(row['key'], lang)}**"


def _md_table(headers: list[str], rows: list[list[Any]], align: str = "") -> str:
    align = align or "l" * len(headers)
    sep = ["---:" if a == "r" else "---" for a in align]
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join(sep) + " |"]
    lines += ["| " + " | ".join(str(c).replace("|", "/") for c in r) + " |" for r in rows]
    return "\n".join(lines)


# --- postings helpers ------------------------------------------------------------------------------

def normalize_postings(postings: pd.DataFrame) -> pd.DataFrame:
    """A copy with ``date`` as ``datetime.date``, ``account`` as str, ``amount`` as float and the optional
    columns present.

    Raises:
        ValueError: If ``date``, ``account`` or ``amount`` is missing.
    """
    missing = {"date", "account", "amount"} - set(postings.columns)
    if missing:
        raise ValueError(f"postings is missing column(s): {', '.join(sorted(missing))}.")
    df = postings.copy()
    df["date"] = pd.to_datetime(df["date"]).dt.date if len(df) else pd.Series(dtype=object)
    df["account"] = df["account"].astype(str)
    df["amount"] = df["amount"].astype(float)
    for col in ("voucher", "text", "source"):
        if col not in df.columns:
            df[col] = ""
    return df.fillna({"voucher": "", "text": "", "source": ""})


def _totals(df: pd.DataFrame, start: date | None, end: date | None, include_closing: bool = False) -> dict[str, float]:
    mask = pd.Series(True, index=df.index)
    if start is not None:
        mask &= df["date"] >= start
    if end is not None:
        mask &= df["date"] <= end
    if not include_closing:
        mask &= df["source"] != "closing"
    return df[mask].groupby("account")["amount"].sum().to_dict()


def _natural(chart: ChartOfAccounts, account: str, amount: float) -> float:
    return amount if chart[account].kind in ("asset", "expense") else -amount


def _check_accounts(chart: ChartOfAccounts, accounts) -> None:
    unknown = sorted({a for a in accounts if a not in chart})
    if unknown:
        raise ValueError(f"Account(s) not in the chart of accounts: {', '.join(unknown)}.")


def _shift_year(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # 29 February
        return d.replace(year=d.year + years, day=28)


def _month_end(year: int, month: int) -> date:
    return (date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1))


def fiscal_year_start(year: int, month: int, fiscal_start_month: int = 1) -> date:
    """First day of the fiscal year that contains ``year``-``month``."""
    return date(year if month >= fiscal_start_month else year - 1, fiscal_start_month, 1)


def _excel(sheets: Mapping[str, pd.DataFrame], path: str | Path | None) -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        for name, frame in sheets.items():
            frame.to_excel(xw, sheet_name=name[:31], index=False)
            ws = xw.sheets[name[:31]]
            for col in ws.columns:
                width = max((len(str(c.value)) for c in col if c.value is not None), default=8)
                ws.column_dimensions[col[0].column_letter].width = min(60, max(10, width + 2))
                for c in col[1:]:
                    if isinstance(c.value, float):
                        c.number_format = "#,##0"
            ws.freeze_panes = "A2"
    data = buf.getvalue()
    if path is not None:
        Path(path).write_bytes(data)
    return data


# --- monthly report --------------------------------------------------------------------------------

@dataclass
class MonthlyReport:
    """See :func:`monthly_report`. Amounts in natural sign."""

    association: str
    year: int
    month: int
    fiscal_start: date
    lines: pd.DataFrame
    groups: pd.DataFrame
    totals: dict[str, float]
    cash: pd.DataFrame
    largest: pd.DataFrame
    signals: list[HealthSignal]
    has_budget: bool

    @property
    def period(self) -> str:
        return f"{self.year}-{self.month:02d}"

    @property
    def flagged(self) -> pd.DataFrame:
        return self.lines[self.lines["flag"] != ""]

    def to_dict(self) -> dict[str, Any]:
        return {
            "association": self.association, "period": self.period, "fiscal_start": self.fiscal_start.isoformat(),
            "totals": self.totals, "has_budget": self.has_budget,
            "lines": _records(self.lines), "groups": _records(self.groups),
            "cash": _records(self.cash),
            "largest": [{**r, "date": r["date"].isoformat()} for r in _records(self.largest)],
            "signals": [s.__dict__ for s in self.signals],
        }

    def to_markdown(self, lang: str = "da") -> str:
        t = lambda k: _t(k, lang)  # noqa: E731
        f = lambda v: fmt_amount(v, lang)  # noqa: E731
        out = [f"# {t('monthly_title')} {self.period}" + (f" – {self.association}" if self.association else ""), ""]
        tot = self.totals
        out += [f"## {t('summary')}", "",
                _md_table(["", t("month"), t("ytd"), t("budget_ytd"), t("budget_year"), t("forecast")], [
                    [t("income_total"), f(tot["income_month"]), f(tot["income_ytd"]), f(tot["income_budget_ytd"]),
                     f(tot["income_budget_year"]), f(tot["income_forecast"])],
                    [t("expenses"), f(tot["expense_month"]), f(tot["expense_ytd"]), f(tot["expense_budget_ytd"]),
                     f(tot["expense_budget_year"]), f(tot["expense_forecast"])],
                    [f"**{t('result_ytd')}**", f(tot["result_month"]), f"**{f(tot['result_ytd'])}**",
                     f(tot["result_budget_ytd"]), f(tot["result_budget_year"]), f(tot["result_forecast"])],
                ], "lrrrrr"), ""]
        if self.signals:
            out += [f"## {t('health')}", ""]
            for s in self.signals:
                line = f"- **{_LEVEL[s.level][0 if lang == 'da' else 1]}**: {s.message(lang)}"
                out.append(line + (f" {s.advice(lang)}" if s.advice(lang) else ""))
            out.append("")
        if len(self.flagged):
            out += [f"## {t('flags')}", "",
                    _md_table([t("account"), t("name"), t("ytd"), t("budget_ytd"), t("variance"), t("variance_pct")],
                              [[r.account, r.name, f(r.ytd), f(r.budget_ytd), f(r.variance),
                                fmt_amount(r.variance_pct, lang, 1)] for r in self.flagged.itertuples()], "llrrrr"), ""]
        out += [f"## {t('income')} / {t('expenses')}", "",
                _md_table([t("group"), t("month"), t("ytd"), t("budget_ytd"), t("variance"), t("budget_year"),
                           t("forecast")],
                          [[GROUPS[r.group].name(lang), f(r.month), f(r.ytd), f(r.budget_ytd), f(r.variance),
                            f(r.budget_year), f(r.forecast)] for r in self.groups.itertuples()], "lrrrrrr"), ""]
        if len(self.cash):
            out += [f"## {t('cash')}", "",
                    _md_table([t("account"), t("name"), t("opening"), t("movement"), t("closing")],
                              [[r.account, r.name, f(r.opening), f(r.movement), f(r.closing)]
                               for r in self.cash.itertuples()], "llrrr"), ""]
        if len(self.largest):
            out += [f"## {t('largest')}", "",
                    _md_table([t("date"), t("voucher"), t("account"), t("text"), t("amount")],
                              [[r.date.strftime("%d-%m-%Y" if lang == "da" else "%Y-%m-%d"), r.voucher, r.account,
                                r.text, f(r.amount)] for r in self.largest.itertuples()], "llllr"), ""]
        out += [f"## {t('accounts')}", "",
                _md_table([t("account"), t("name"), t("month"), t("ytd"), t("budget_ytd"), t("variance"),
                           t("budget_year")],
                          [[r.account, r.name, f(r.month), f(r.ytd), f(r.budget_ytd), f(r.variance),
                            f(r.budget_year)] for r in self.lines.itertuples()], "llrrrrr"), "",
                f"_{t('disclaimer')}_", ""]
        return "\n".join(out)

    def to_excel(self, path: str | Path | None = None, lang: str = "da") -> bytes:
        """Write the report as .xlsx (to ``path`` if given) and return the bytes."""
        summary = pd.DataFrame([{"": k, _t("amount", lang): v} for k, v in self.totals.items()])
        signals = pd.DataFrame([{"level": s.level, "message": s.message(lang), "advice": s.advice(lang)}
                                for s in self.signals], columns=["level", "message", "advice"])
        return _excel({_t("summary", lang): summary, _t("group", lang): self.groups,
                       _t("accounts", lang): self.lines, _t("cash", lang): self.cash,
                       _t("largest", lang): self.largest, _t("health", lang): signals}, path)


def monthly_report(chart: ChartOfAccounts, postings: pd.DataFrame, year: int, month: int, *,
                   budget: Mapping[str, float] | None = None, fiscal_start_month: int = 1,
                   budget_profile: Mapping[str, list[float]] | None = None, association: str = "",
                   threshold_pct: float = 10.0, min_variance: float = 1_000.0, uncategorized: int | None = None,
                   unposted: int | None = None, top: int = 10) -> MonthlyReport:
    """The month ``year``-``month`` and the fiscal year to date.

    Args:
        budget: Annual budget per account (expenses +, income −).
        fiscal_start_month: First month of the fiscal year.
        budget_profile: ``{account: 12 weights}`` for accounts that are not
            spread evenly, e.g. insurance paid in the first month
            ``[1, 0, 0, ...]``. Weights are per fiscal month and are
            normalised. Other accounts are pro-rata.
        threshold_pct, min_variance: An account is flagged when its
            year-to-date variance is at least ``threshold_pct`` % of the
            budget to date *and* at least ``min_variance`` DKK.
        uncategorized, unposted: Bank lines still to handle (health signals).
        top: How many of the month's largest expenses to list.

    The full-year forecast is the actual to date plus the rest of the
    year's budget; accounts without a budget are extrapolated linearly.
    """
    if not 1 <= month <= 12:
        raise ValueError(f"month must be 1-12, got {month}.")
    df = normalize_postings(postings)
    budget = dict(budget or {})
    _check_accounts(chart, set(df["account"]) | set(budget))
    fy_start = fiscal_year_start(year, month, fiscal_start_month)
    m_start, m_end = date(year, month, 1), _month_end(year, month)
    elapsed = (year - fy_start.year) * 12 + month - fy_start.month + 1
    month_tot = _totals(df, m_start, m_end)
    ytd_tot = _totals(df, fy_start, m_end)

    def budget_share(account: str) -> float:
        weights = (budget_profile or {}).get(account)
        if weights is None:
            return elapsed / 12
        if len(weights) != 12 or sum(weights) <= 0:
            raise ValueError(f"budget_profile[{account!r}] needs 12 weights with a positive sum.")
        return sum(weights[:elapsed]) / sum(weights)

    rows = []
    pl_accounts = {a for a in set(ytd_tot) | set(budget) if chart[a].kind in ("income", "expense")}
    for acc in sorted(pl_accounts):
        a = chart[acc]
        ytd = _natural(chart, acc, ytd_tot.get(acc, 0.0))
        b_year = _natural(chart, acc, budget[acc]) if acc in budget else None
        b_ytd = b_year * budget_share(acc) if b_year is not None else None
        forecast = ytd + (b_year - b_ytd) if b_year is not None else ytd * 12 / elapsed
        var = ytd - b_ytd if b_ytd is not None else None
        var_pct = var / abs(b_ytd) * 100 if var is not None and b_ytd else None
        bad = var is not None and ((a.kind == "expense" and var > 0) or (a.kind == "income" and var < 0))
        flag = ""
        if bad and abs(var) >= min_variance and (var_pct is None or abs(var_pct) >= threshold_pct):
            flag = "over" if a.kind == "expense" else "under"
        rows.append({"account": acc, "name": a.name, "group": a.group, "kind": a.kind,
                     "month": _natural(chart, acc, month_tot.get(acc, 0.0)), "ytd": ytd,
                     "budget_ytd": b_ytd, "budget_year": b_year, "forecast": forecast, "variance": var,
                     "variance_pct": var_pct, "flag": flag})
    cols = ["account", "name", "group", "kind", "month", "ytd", "budget_ytd", "budget_year", "forecast",
            "variance", "variance_pct", "flag"]
    lines = pd.DataFrame(rows, columns=cols)
    groups = _group_lines(lines)

    def total(kind: str, col: str) -> float:
        return float(lines.loc[lines["kind"] == kind, col].fillna(0).sum())

    totals = {f"{k}_{c}": total(k, src) for k in ("income", "expense")
              for c, src in (("month", "month"), ("ytd", "ytd"), ("budget_ytd", "budget_ytd"),
                             ("budget_year", "budget_year"), ("forecast", "forecast"))}
    for c in ("month", "ytd", "budget_ytd", "budget_year", "forecast"):
        totals[f"result_{c}"] = totals[f"income_{c}"] - totals[f"expense_{c}"]

    cash = _cash(chart, df, m_start, m_end)
    exp = df[(df["date"] >= m_start) & (df["date"] <= m_end) & (df["source"] != "closing")
             & df["account"].map(lambda a: chart[a].kind == "expense").astype(bool) & (df["amount"] > 0)]
    largest = exp.sort_values("amount", ascending=False).head(top)[["date", "voucher", "account", "text", "amount"]]

    has_budget = bool(budget)
    outgoings = (totals["expense_budget_year"] if has_budget else totals["expense_ytd"] * 12 / elapsed)
    outgoings -= sum(_natural(chart, a, v) for a, v in (budget.items() if has_budget else ytd_tot.items())
                     if chart[a].group == "afskrivninger") * (1 if has_budget else 12 / elapsed)
    metrics: dict[str, float | None] = {
        "liquidity_months": (float(cash["closing"].sum()) / (outgoings / 12)) if outgoings > 0 and len(cash) else None,
        "expense_variance_pct": ((totals["expense_ytd"] - totals["expense_budget_ytd"]) / totals["expense_budget_ytd"]
                                 * 100 if has_budget and totals["expense_budget_ytd"] else None),
        "income_variance_pct": ((totals["income_budget_ytd"] - totals["income_ytd"]) / totals["income_budget_ytd"]
                                * 100 if has_budget and totals["income_budget_ytd"] else None),
        "uncategorized": uncategorized, "unposted": unposted,
    }
    return MonthlyReport(association, year, month, fy_start, lines, groups, totals, cash,
                         largest.reset_index(drop=True), assess(metrics), has_budget)


def _group_lines(lines: pd.DataFrame) -> pd.DataFrame:
    order = list(GROUPS)
    cols = [c for c in ("month", "ytd", "budget_ytd", "variance", "budget_year", "forecast", "actual", "budget",
                        "prior") if c in lines.columns]
    if not len(lines):
        return pd.DataFrame(columns=["group", "name", "kind", *cols])
    g = lines.groupby("group", sort=False).agg({**{c: lambda s: s.sum(min_count=1) for c in cols}, "kind": "first"})
    g = g.reset_index()
    for actual, budget in (("ytd", "budget_ytd"), ("actual", "budget")):
        if "variance" in g.columns and actual in g.columns:
            g["variance"] = g[actual] - g[budget]
    g["name"] = g["group"].map(lambda k: GROUPS[k].name_da)
    g["_o"] = g["group"].map(order.index)
    return g.sort_values("_o").drop(columns="_o")[["group", "name", "kind", *cols]].reset_index(drop=True)


def _cash(chart: ChartOfAccounts, df: pd.DataFrame, start: date, end: date) -> pd.DataFrame:
    rows = []
    for a in chart.in_group("likvider"):
        acc = df[df["account"] == a.number]
        if not len(acc):
            continue
        opening = float(acc.loc[acc["date"] < start, "amount"].sum())
        movement = float(acc.loc[(acc["date"] >= start) & (acc["date"] <= end), "amount"].sum())
        rows.append({"account": a.number, "name": a.name, "opening": opening, "movement": movement,
                     "closing": opening + movement})
    return pd.DataFrame(rows, columns=["account", "name", "opening", "movement", "closing"])


# --- annual report -----------------------------------------------------------------------------------

@dataclass
class AnnualReport:
    """See :func:`annual_report`. Amounts in natural sign."""

    association: str
    label: str
    start: date
    end: date
    accounts: pd.DataFrame
    income_statement: pd.DataFrame
    totals: dict[str, float]
    balance_sheet: pd.DataFrame
    balance_difference: float
    budget: pd.DataFrame
    key_figures: KeyFigures | None
    tax: TaxAssessment
    compliance: list[ComplianceItem]
    signals: list[HealthSignal]
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "association": self.association, "label": self.label, "start": self.start.isoformat(),
            "end": self.end.isoformat(), "totals": self.totals,
            "income_statement": _records(self.income_statement),
            "balance_sheet": _records(self.balance_sheet), "balance_difference": self.balance_difference,
            "budget": _records(self.budget), "accounts": _records(self.accounts),
            "key_figures": _records(self.key_figures.to_frame()) if self.key_figures else None,
            "tax": self.tax.__dict__, "compliance": [c.__dict__ for c in self.compliance],
            "signals": [s.__dict__ for s in self.signals],
        }

    def to_markdown(self, lang: str = "da") -> str:
        t = lambda k: _t(k, lang)  # noqa: E731
        f = lambda v: fmt_amount(v, lang)  # noqa: E731
        span = (f"{self.start:%d-%m-%Y} – {self.end:%d-%m-%Y}" if lang == "da"
                else f"{self.start:%Y-%m-%d} – {self.end:%Y-%m-%d}")
        out = [f"# {t('annual_title')} {self.label}" + (f" – {self.association}" if self.association else ""),
               "", span, "", f"## {t('summary')}", ""]
        tot = self.totals
        out += [_md_table(["", t("actual"), t("budget"), t("prior")], [
            [t("income_total"), f(tot["income"]), f(tot.get("income_budget")), f(tot.get("income_prior"))],
            [t("expenses"), f(tot["expenses"]), f(tot.get("expenses_budget")), f(tot.get("expenses_prior"))],
            [f"**{t('result')}**", f"**{f(tot['result'])}**", f(tot.get("result_budget")), f(tot.get("result_prior"))],
            [t("repayments"), f(tot["repayments"]), "", f(tot.get("repayments_prior"))],
            [t("cash_result"), f(tot["cash_result"]), "", ""],
        ], "lrrr"), ""]
        if self.signals:
            out += [f"### {t('health')}", ""]
            for s in self.signals:
                line = f"- **{_LEVEL[s.level][0 if lang == 'da' else 1]}**: {s.message(lang)}"
                out.append(line + (f" {s.advice(lang)}" if s.advice(lang) else ""))
            out.append("")
        out += [f"## {t('income_statement')}", "",
                _md_table(["", t("actual"), t("budget"), t("variance"), t("prior")],
                          [[_row_label(r, lang), f(r["actual"]), f(r["budget"]),
                            f(r["variance"]), f(r["prior"])] for r in _records(self.income_statement)],
                          "lrrrr"), ""]
        out += [f"## {t('balance_sheet')} {self.end:%d-%m-%Y}" if lang == "da" else
                f"## {t('balance_sheet')} {self.end:%Y-%m-%d}", "",
                _md_table(["", t("closing"), t("opening")],
                          [[_row_label(r, lang), f(r["amount"]), f(r["opening"])]
                           for r in _records(self.balance_sheet)], "lrr"), ""]
        if abs(self.balance_difference) >= 0.01:
            out += [f"**{t('check')}: {fmt_amount(self.balance_difference, lang, 2)}**", ""]
        if len(self.budget):
            out += [f"## {t('budget_section')}", "",
                    _md_table([t("group"), t("actual"), t("budget"), t("next_budget"), t("change")],
                              [[GROUPS[r["group"]].name(lang), f(r["actual"]), f(r["budget"]), f(r["next_budget"]),
                                f(r["change"])]
                               for r in _records(self.budget)], "lrrrr"), ""]
        if self.key_figures:
            out += [f"## {t('key_figures')}", "",
                    _md_table([t("code"), t("name"), t("value"), t("unit"), t("note")],
                              [[k.code, k.label(lang), fmt_amount(k.value, lang, 0 if k.unit == "kr." else 2)
                                if k.value is not None else "–", k.unit, k.note]
                               for k in self.key_figures.figures], "llrll"), ""]
        out += [f"## {t('tax')}", ""]
        if self.tax.likely_taxable:
            out += [_md_table(["", t("amount")], [
                [t("letting_income"), f(self.tax.letting_income)],
                [t("deductible"), f(self.tax.deductible_costs)],
                [t("taxable"), f(self.tax.taxable_income)],
                [t("est_tax"), f(self.tax.estimated_tax)]], "lr"), ""]
        out += [f"- {n}" for n in self.tax.notes(lang)] + [""]
        out += [f"## {t('compliance')}", ""]
        out += [f"- **{_STATUS[c.status][0 if lang == 'da' else 1]}**: {c.text(lang)}" for c in self.compliance]
        out += ["", f"## {t('accounts')}", "",
                _md_table([t("account"), t("name"), t("actual"), t("budget"), t("prior")],
                          [[r.account, r.name, f(r.actual), f(r.budget), f(r.prior)]
                           for r in self.accounts.itertuples()], "llrrr"), "", f"_{t('disclaimer')}_", ""]
        return "\n".join(out)

    def to_excel(self, path: str | Path | None = None, lang: str = "da") -> bytes:
        """Write the report as .xlsx (to ``path`` if given) and return the bytes."""
        summary = pd.DataFrame([{"": k, _t("amount", lang): v} for k, v in self.totals.items()])
        sheets = {_t("summary", lang): summary, _t("income_statement", lang): self.income_statement,
                  _t("balance_sheet", lang): self.balance_sheet, _t("budget_section", lang): self.budget,
                  _t("accounts", lang): self.accounts}
        if self.key_figures:
            sheets[_t("key_figures", lang)] = self.key_figures.to_frame(lang)
        sheets[_t("health", lang)] = pd.DataFrame(
            [{"level": s.level, "message": s.message(lang), "advice": s.advice(lang)} for s in self.signals],
            columns=["level", "message", "advice"])
        sheets[_t("compliance", lang)] = pd.DataFrame(
            [{"status": c.status, "text": c.text(lang)} for c in self.compliance], columns=["status", "text"])
        return _excel(sheets, path)


def _repayments(chart: ChartOfAccounts, df: pd.DataFrame, start: date, end: date) -> float:
    """Debit movements on mortgage accounts in the period, opening balances excluded."""
    debt = {a.number for a in chart.in_group("prioritetsgaeld")}
    m = (df["account"].isin(debt) & (df["date"] >= start) & (df["date"] <= end) & (df["amount"] > 0)
         & ~df["source"].isin(["opening", "closing"]))
    return float(df.loc[m, "amount"].sum())


def _sum_groups(chart: ChartOfAccounts, totals: Mapping[str, float], *groups: str) -> float:
    return sum(_natural(chart, a, v) for a, v in totals.items() if chart[a].group in groups)


def _sum_sections(chart: ChartOfAccounts, totals: Mapping[str, float], *sections: str) -> float:
    return sum(_natural(chart, a, v) for a, v in totals.items() if chart[a].section in sections)


def annual_report(chart: ChartOfAccounts, postings: pd.DataFrame, start: date, end: date, *,
                  budget: Mapping[str, float] | None = None, next_budget: Mapping[str, float] | None = None,
                  key_inputs: KeyFigureInputs | None = None, association: str = "", label: str = "",
                  arrears: float | None = None, vat_registered: bool = False, uncategorized: int = 0,
                  unposted: int = 0, bank_statement_balance: float | None = None) -> AnnualReport:
    """The annual report for the fiscal year ``start``..``end``.

    Args:
        budget, next_budget: This and next year's budget per account
            (expenses +, income −). A budget on a mortgage account is the
            planned repayment.
        key_inputs: Areas and valuation facts for the key figures; without
            them the key figures and per-m² signals are left out.
        arrears: Members' overdue charges at year end (restancer).
        bank_statement_balance: The bank statements' combined closing
            balance; a difference from the books becomes a compliance item.
        uncategorized, unposted: Bank lines still to handle.
    """
    df = normalize_postings(postings)
    budget, next_budget = dict(budget or {}), dict(next_budget or {})
    _check_accounts(chart, set(df["account"]) | set(budget) | set(next_budget))
    prior_start, prior_end = _shift_year(start, -1), _shift_year(end, -1)
    cur = _totals(df, start, end)
    prior = _totals(df, prior_start, prior_end)
    has_prior = bool(len(df[(df["date"] >= prior_start) & (df["date"] <= prior_end)]))

    # accounts ----------------------------------------------------------------------------------
    rows = []
    for acc in sorted({a for a in set(cur) | set(prior) | set(budget) if chart[a].kind in ("income", "expense")}):
        a = chart[acc]
        actual = _natural(chart, acc, cur.get(acc, 0.0))
        b = _natural(chart, acc, budget[acc]) if acc in budget else None
        rows.append({"account": acc, "name": a.name, "group": a.group, "kind": a.kind, "actual": actual,
                     "budget": b, "prior": _natural(chart, acc, prior.get(acc, 0.0)) if has_prior else None})
    accounts = pd.DataFrame(rows, columns=["account", "name", "group", "kind", "actual", "budget", "prior"])

    def section_total(totals: Mapping[str, float], *sections: str) -> float:
        return _sum_sections(chart, totals, *sections)

    b_tot = {a: v for a, v in budget.items() if chart[a].kind in ("income", "expense")}
    op_inc, op_exp = section_total(cur, "operating_income"), section_total(cur, "operating_expense")
    fin_inc, fin_exp = section_total(cur, "financial_income"), section_total(cur, "financial_expense")
    result = op_inc + fin_inc - op_exp - fin_exp
    depreciation = _sum_groups(chart, cur, "afskrivninger")
    repayments = _repayments(chart, df, start, end)
    totals: dict[str, float] = {
        "income": op_inc + fin_inc, "expenses": op_exp + fin_exp, "operating_result": op_inc - op_exp,
        "financial_net": fin_inc - fin_exp, "result": result, "depreciation": depreciation,
        "repayments": repayments, "cash_result": result + depreciation - repayments,
    }
    if b_tot:
        bi = section_total(b_tot, *INCOME_SECTIONS)
        be = section_total(b_tot, *EXPENSE_SECTIONS)
        totals.update(income_budget=bi, expenses_budget=be, result_budget=bi - be)
    if has_prior:
        pi, pe = section_total(prior, *INCOME_SECTIONS), section_total(prior, *EXPENSE_SECTIONS)
        totals.update(income_prior=pi, expenses_prior=pe, result_prior=pi - pe,
                      repayments_prior=_repayments(chart, df, prior_start, prior_end))
    if arrears is not None:
        totals["arrears"] = arrears

    income_statement = _income_statement(chart, accounts, totals, bool(b_tot), has_prior)

    # balance sheet -----------------------------------------------------------------------------
    closing_bal = _totals(df, None, end, include_closing=True)
    opening_bal = _totals(df[(df["date"] < start) | ((df["date"] == start) & (df["source"] == "opening"))],
                          None, None, include_closing=True)
    balance_sheet, diff = _balance_sheet(chart, closing_bal, opening_bal)

    # budget ------------------------------------------------------------------------------------
    budget_rows = []
    if b_tot or next_budget:
        for g in GROUPS.values():
            if g.section not in INCOME_SECTIONS + EXPENSE_SECTIONS:
                continue
            accs = {a.number for a in chart.in_group(g.key)}
            actual = sum(_natural(chart, a, cur.get(a, 0.0)) for a in accs)
            b = sum(_natural(chart, a, budget[a]) for a in accs if a in budget)
            nb = sum(_natural(chart, a, next_budget[a]) for a in accs if a in next_budget)
            if actual or b or nb:
                budget_rows.append({"group": g.key, "name": g.name_da, "section": g.section, "actual": actual,
                                    "budget": b, "next_budget": nb if next_budget else None,
                                    "change": nb - b if next_budget else None})
    budget_frame = pd.DataFrame(budget_rows, columns=["group", "name", "section", "actual", "budget", "next_budget",
                                                      "change"])

    # key figures -------------------------------------------------------------------------------
    def year_values(fn) -> list[float | None]:
        values = []
        for k in (2, 1, 0):
            s, e = _shift_year(start, -k), _shift_year(end, -k)
            has = bool(len(df[(df["date"] >= s) & (df["date"] <= e)]))
            values.append(fn(s, e) if has else None)
        return values

    def year_result(s: date, e: date) -> float:
        tt = _totals(df, s, e)
        return section_total(tt, *INCOME_SECTIONS) - section_total(tt, *EXPENSE_SECTIONS)

    property_book = _sum_groups(chart, closing_bal, "ejendom")
    current_assets = _sum_groups(chart, closing_bal, "tilgodehavender", "likvider")
    cash_closing = _sum_groups(chart, closing_bal, "likvider")
    mortgage = _sum_groups(chart, closing_bal, "prioritetsgaeld")
    other_liab = _sum_groups(chart, closing_bal, "kortfristet_gaeld")
    reserves = _sum_groups(chart, closing_bal, "reserver")
    kf = None
    if key_inputs is not None:
        kf = compute_key_figures(
            key_inputs, boligafgift=_sum_groups(chart, cur, "boligafgift"),
            residential_rent=_sum_groups(chart, cur, "leje_bolig"),
            commercial_rent=_sum_groups(chart, cur, "leje_erhverv"),
            results_before_repayments=year_values(year_result),
            maintenance_ongoing=year_values(lambda s, e: _sum_groups(chart, _totals(df, s, e), "vedligehold_loebende")),
            maintenance_restoration=year_values(
                lambda s, e: _sum_groups(chart, _totals(df, s, e), "vedligehold_genopretning")),
            repayments=year_values(lambda s, e: _repayments(chart, df, s, e)),
            property_book_value=property_book, current_assets=current_assets, mortgage_debt=mortgage,
            other_liabilities=other_liab, reserves=reserves)

    # tax ---------------------------------------------------------------------------------------
    letting_income = _sum_groups(chart, cur, "leje_bolig", "leje_erhverv")
    letting_only = sum(_natural(chart, a, v) for a, v in cur.items()
                       if chart[a].kind == "expense" and chart[a].tax == "letting")
    tax = assess_corporate_tax(
        letting_income=letting_income, common_costs=totals["expenses"] - letting_only - depreciation,
        letting_only_costs=letting_only,
        letting_area_m2=key_inputs.letting_area_m2 if key_inputs else None,
        total_area_m2=key_inputs.area_total if key_inputs else None, total_income=totals["income"],
        commercial_income=_sum_groups(chart, cur, "leje_erhverv"), vat_registered=vat_registered)

    # compliance ----------------------------------------------------------------------------------
    turnover = section_total(cur, "operating_income")
    compliance = compliance_checks(
        fiscal_year_start=start, fiscal_year_end=end, turnover=turnover,
        prior_turnover=section_total(prior, "operating_income") if has_prior else None,
        unposted=unposted, uncategorized=uncategorized,
        unbalanced_bank=(bank_statement_balance is not None and abs(bank_statement_balance - cash_closing) >= 0.01),
        key_figures_missing=kf.missing if kf else ["H1-R (KeyFigureInputs mangler / missing)"],
        has_maintenance_plan=key_inputs.maintenance_plan if key_inputs else None)
    if abs(diff) >= 0.01:
        compliance.insert(0, ComplianceItem("balance", "todo",
                                            f"Balancen stemmer ikke: difference {fmt_amount(diff, 'da', 2)} kr.",
                                            f"The balance sheet does not balance: difference {diff:,.2f}."))

    # health ----------------------------------------------------------------------------------------
    outgoings = totals["expenses"] - depreciation + repayments
    prop_value = (key_inputs.property_value if key_inputs and key_inputs.property_value is not None
                  else property_book)
    metrics: dict[str, float | None] = {
        "liquidity_months": cash_closing / (outgoings / 12) if outgoings > 0 else None,
        "result_before_repayments": result,
        "result_after_repayments": totals["cash_result"],
        "expense_variance_pct": ((totals["expenses"] - totals["expenses_budget"]) / totals["expenses_budget"] * 100
                                 if b_tot and totals["expenses_budget"] else None),
        "income_variance_pct": ((totals["income_budget"] - totals["income"]) / totals["income_budget"] * 100
                                if b_tot and totals["income_budget"] else None),
        "maintenance_per_m2": (_sum_groups(chart, cur, *MAINTENANCE_GROUPS) / key_inputs.area_total
                               if key_inputs else None),
        "reserve_pct": (kf.value("F4") if kf else None),
        "equity_ratio_pct": ((property_book - mortgage - other_liab) / property_book * 100 if property_book else None),
        "arrears_pct": (arrears / _sum_groups(chart, cur, "boligafgift") * 100
                        if arrears is not None and _sum_groups(chart, cur, "boligafgift") else None),
        "uncategorized": uncategorized, "unposted": unposted,
    }
    return AnnualReport(association, label or (str(start.year) if start.year == end.year
                                                else f"{start.year}/{end.year}"),
                        start, end, accounts, income_statement, totals, balance_sheet, diff, budget_frame, kf, tax,
                        compliance, assess(metrics), {"cash": cash_closing, "property_value": prop_value})


def _income_statement(chart: ChartOfAccounts, accounts: pd.DataFrame, totals: dict[str, float],
                      has_budget: bool, has_prior: bool) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    groups = _group_lines(accounts)

    def add(label: str, actual: float, budget: float | None, prior: float | None, row: str, key: str = "") -> None:
        rows.append({"row": row, "key": key, "label": label, "actual": actual, "budget": budget,
                     "variance": actual - budget if budget is not None else None, "prior": prior})

    def section_rows(*sections: str) -> tuple[float, float | None, float | None]:
        a = b = p = 0.0
        for r in groups.to_dict("records"):
            if GROUPS[r["group"]].section in sections:
                add(r["name"], r["actual"], r["budget"] if has_budget else None, r["prior"] if has_prior else None,
                    "group", r["group"])
                a += r["actual"]
                b += 0 if pd.isna(r["budget"]) else r["budget"]
                p += 0 if r["prior"] is None or pd.isna(r["prior"]) else r["prior"]
        return a, (b if has_budget else None), (p if has_prior else None)

    ia, ib, ip = section_rows("operating_income")
    add(_L["income_total"][0], ia, ib, ip, "total", "income_total")
    ea, eb, ep = section_rows("operating_expense")
    add(_L["operating_expenses"][0], ea, eb, ep, "total", "operating_expenses")
    sub = lambda x, y: None if x is None else x - y  # noqa: E731
    add(_L["operating_result"][0], ia - ea, sub(ib, eb or 0), sub(ip, ep or 0), "total", "operating_result")
    fia, fib, fip = section_rows("financial_income")
    fea, feb, fep = section_rows("financial_expense")
    add(_L["financial_net"][0], fia - fea, sub(fib, feb or 0), sub(fip, fep or 0), "total", "financial_net")
    add(_L["result"][0], totals["result"], totals.get("result_budget"), totals.get("result_prior"), "total", "result")
    add(_L["repayments"][0], totals["repayments"], None, totals.get("repayments_prior"), "total", "repayments")
    add(_L["cash_result"][0], totals["cash_result"], None, None, "total", "cash_result")
    return pd.DataFrame(rows, columns=["row", "key", "label", "actual", "budget", "variance", "prior"])


def _balance_sheet(chart: ChartOfAccounts, closing: Mapping[str, float], opening: Mapping[str, float]
                   ) -> tuple[pd.DataFrame, float]:
    rows: list[dict[str, Any]] = []

    def unclosed(bal: Mapping[str, float]) -> float:
        return -sum(v for a, v in bal.items() if chart[a].kind in ("income", "expense"))

    def add(label: str, amount: float, opening_amount: float, row: str, key: str = "") -> None:
        rows.append({"row": row, "key": key, "label": label, "amount": amount, "opening": opening_amount})

    asset_total = asset_open = 0.0
    for g in GROUPS.values():
        if g.section in ("fixed_asset", "current_asset", "liquid_asset"):
            c, o = _sum_groups(chart, closing, g.key), _sum_groups(chart, opening, g.key)
            if c or o:
                add(g.name_da, c, o, "group", g.key)
                asset_total += c
                asset_open += o
    add(_L["assets_total"][0], asset_total, asset_open, "total", "assets_total")
    le_total = le_open = 0.0
    for g in GROUPS.values():
        if g.section in ("equity", "long_term_debt", "short_term_debt"):
            c, o = _sum_groups(chart, closing, g.key), _sum_groups(chart, opening, g.key)
            if g.key == "overfoert_resultat":
                c, o = c + unclosed(closing), o + unclosed(opening)
            if c or o:
                add(g.name_da, c, o, "group", g.key)
                le_total += c
                le_open += o
    add(_L["liabilities_total"][0], le_total, le_open, "total", "liabilities_total")
    return pd.DataFrame(rows, columns=["row", "key", "label", "amount", "opening"]), round(asset_total - le_total, 2)
