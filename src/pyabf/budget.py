"""Budgets, actuals from a trial-balance export, and next year's budget.

Sign convention: amounts follow the bookkeeping convention of Danish
trial-balance exports, expenses positive and income negative. Enter budget
lines the same way (rent income as ``budgeted=-4_385_000``) so actuals can
be compared directly.

Which account numbers belong to which budget line is up to the caller
(:class:`AccountMapping`), so any chart of accounts works.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import IO


class CategoryType(Enum):
    INCOME = "income"
    EXPENSE = "expense"


@dataclass
class BudgetLineItem:
    """One budget line.

    Attributes:
        key: Identifier (``"property_tax"``).
        name: Label (``"Ejendomsskatter"``).
        budgeted: Budgeted amount for the year (expense +, income −).
        actual: Year-to-date actual, set from a balance sheet.
    """

    key: str
    name: str
    budgeted: float = 0.0
    actual: float = 0.0

    @property
    def variance(self) -> float:
        """Actual − budgeted (positive = over budget for an expense)."""
        return self.actual - self.budgeted

    @property
    def utilisation(self) -> float | None:
        """Actual / budgeted; ``None`` when nothing is budgeted."""
        return self.actual / self.budgeted if self.budgeted else None


@dataclass
class BudgetCategory:
    """A group of budget lines (``"Driftsudgifter"``), keyed by line key."""

    key: str
    name: str
    category_type: CategoryType
    items: dict[str, BudgetLineItem] = field(default_factory=dict)

    def add_item(self, item: BudgetLineItem) -> None:
        """Add or replace a line."""
        self.items[item.key] = item

    @property
    def total_budgeted(self) -> float:
        return sum(i.budgeted for i in self.items.values())

    @property
    def total_actual(self) -> float:
        return sum(i.actual for i in self.items.values())

    @property
    def total_variance(self) -> float:
        return self.total_actual - self.total_budgeted


@dataclass
class Budget:
    """A year's budget.

    Attributes:
        fiscal_year: Label, e.g. ``"2025/2026"`` or ``"2025"``.
        categories: Categories keyed by their key.
        rent_amount: Annual boligafgift from the andele (positive); used to
            size a rent increase.
        mortgage_principal: Annual repayment (afdrag); not an operating
            cost but reduces liquidity.
        depreciation: Annual depreciation (afskrivninger).
    """

    fiscal_year: str
    categories: dict[str, BudgetCategory] = field(default_factory=dict)
    rent_amount: float = 0.0
    mortgage_principal: float = 0.0
    depreciation: float = 0.0

    def add_category(self, cat: BudgetCategory) -> None:
        """Add or replace a category."""
        self.categories[cat.key] = cat

    def items(self) -> list[BudgetLineItem]:
        """All lines, category by category."""
        return [i for c in self.categories.values() for i in c.items.values()]

    def find_item(self, item_key: str) -> BudgetLineItem | None:
        """The line with ``item_key`` in any category, or ``None``."""
        return next((c.items[item_key] for c in self.categories.values()
                     if item_key in c.items), None)

    def _total(self, kind: CategoryType, attr: str) -> float:
        return sum(getattr(c, attr) for c in self.categories.values()
                   if c.category_type is kind)

    @property
    def total_income_budgeted(self) -> float:
        """Budgeted income (negative)."""
        return self._total(CategoryType.INCOME, "total_budgeted")

    @property
    def total_income_actual(self) -> float:
        """Actual income (negative)."""
        return self._total(CategoryType.INCOME, "total_actual")

    @property
    def total_expense_budgeted(self) -> float:
        return self._total(CategoryType.EXPENSE, "total_budgeted")

    @property
    def total_expense_actual(self) -> float:
        return self._total(CategoryType.EXPENSE, "total_actual")

    @property
    def operating_result_budgeted(self) -> float:
        """Income − expenses, budgeted (positive = surplus)."""
        return -(self.total_income_budgeted + self.total_expense_budgeted)

    @property
    def operating_result_actual(self) -> float:
        """Income − expenses, actual (positive = surplus)."""
        return -(self.total_income_actual + self.total_expense_actual)

    @property
    def liquidity_result_budgeted(self) -> float:
        """Budgeted operating result − mortgage principal − depreciation."""
        return self.operating_result_budgeted - self.mortgage_principal - self.depreciation


@dataclass
class AccountMapping:
    """Which budget line each bookkeeping account belongs to.

    Attributes:
        account_to_item: Account number → budget line key. Several accounts
            may share a line; their balances are summed.
        unmapped_category: Key of a category that collects the accounts not
            in the mapping, each as its own line ``"account:<number>"``.
            ``None``: unmapped accounts are only reported by
            :meth:`BudgetTracker.update_actuals`.
    """

    account_to_item: dict[str, str] = field(default_factory=dict)
    unmapped_category: str | None = None


@dataclass
class BalanceSheetRow:
    """A row of a trial-balance export.

    Attributes:
        account_number: Konto.
        description: Tekst.
        period_movement: Movement in the latest period.
        ytd_balance: Year-to-date balance (saldo).
        annual_budget: The bookkeeping system's full-year budget.
    """

    account_number: str
    description: str
    period_movement: float = 0.0
    ytd_balance: float = 0.0
    annual_budget: float = 0.0


def parse_danish_number(value: str) -> float:
    """Parse ``'1.234,56'`` to ``1234.56``; blank or unparseable gives 0.0.

    >>> parse_danish_number("-20.477,27")
    -20477.27
    """
    try:
        return float(value.strip().replace(".", "").replace(",", "."))
    except (ValueError, AttributeError):
        return 0.0


def load_balance_sheet_csv(
    source: str | Path | IO[str],
    *,
    account_col: int = 1,
    description_col: int = 2,
    period_col: int = 5,
    ytd_col: int = 6,
    budget_col: int = 7,
    delimiter: str = ";",
    skip_rows: int = 1,
    encoding: str = "utf-8-sig",
) -> list[BalanceSheetRow]:
    """Read a trial-balance CSV export.

    The default columns match a common administrator export:
    ``Fin.;Konto;Tekst;D/S;Bem.;Bev. per.;Saldo pr.;Budget året``. Every
    column index, the delimiter and the number of header rows can be set.

    Args:
        source: Path or open text file.
        encoding: Used only when ``source`` is a path.

    Returns:
        The rows with a numeric account number; section headers and
        subtotals are skipped. Missing amount cells are 0.
    """
    if isinstance(source, (str, Path)):
        with open(source, newline="", encoding=encoding) as f:
            return load_balance_sheet_csv(
                f, account_col=account_col, description_col=description_col,
                period_col=period_col, ytd_col=ytd_col, budget_col=budget_col,
                delimiter=delimiter, skip_rows=skip_rows)

    def cell(raw: list[str], col: int) -> str:
        return raw[col].strip() if col < len(raw) else ""

    rows = []
    for raw in list(csv.reader(source, delimiter=delimiter))[skip_rows:]:
        account = cell(raw, account_col)
        if account.isascii() and account.isdigit():
            rows.append(BalanceSheetRow(
                account, cell(raw, description_col),
                *(parse_danish_number(cell(raw, c)) for c in (period_col, ytd_col, budget_col)),
            ))
    return rows


def extrapolate_annual(ytd: float, months_elapsed: int, total_months: int = 12) -> float:
    """Scale a year-to-date amount linearly to a full year.

    Returns ``ytd`` unchanged when ``months_elapsed`` is outside
    ``1..total_months - 1``.
    """
    if 0 < months_elapsed < total_months:
        return ytd * total_months / months_elapsed
    return ytd


@dataclass
class BudgetTracker:
    """Compares a budget with the actuals and suggests next year's budget.

    1. Build a :class:`Budget` and an :class:`AccountMapping`.
    2. :meth:`update_actuals` (or :meth:`update_actuals_from_file`).
    3. Read the variances on the budget, or :meth:`variance_report`.
    4. :meth:`suggest_next_year_budget`.

    Attributes:
        budget: The budget being tracked.
        mapping: Account → budget line.
        balance_rows: The rows last loaded.
    """

    budget: Budget
    mapping: AccountMapping
    balance_rows: list[BalanceSheetRow] = field(default_factory=list)

    def update_actuals(self, rows: list[BalanceSheetRow]) -> dict[str, float]:
        """Set every line's ``actual`` from the balance rows.

        Actuals are reset to zero, then each row's YTD balance is added to
        its mapped line. Unmapped accounts (or accounts mapped to a line
        the budget does not have) go to ``mapping.unmapped_category`` if
        set.

        Returns:
            ``{account number: YTD balance}`` of the unmapped accounts
            (accounts not in the mapping only when non-zero).
        """
        self.balance_rows = rows
        for item in self.budget.items():
            item.actual = 0.0
        catch_all = self.budget.categories.get(self.mapping.unmapped_category)

        unmapped: dict[str, float] = {}
        for row in rows:
            key = self.mapping.account_to_item.get(row.account_number)
            item = self.budget.find_item(key) if key is not None else None
            if item is None:
                if key is None and row.ytd_balance == 0:
                    continue
                unmapped[row.account_number] = unmapped.get(row.account_number, 0.0) + row.ytd_balance
                if catch_all is None:
                    continue
                item = catch_all.items.setdefault(
                    f"account:{row.account_number}",
                    BudgetLineItem(f"account:{row.account_number}",
                                   row.description or row.account_number))
            item.actual += row.ytd_balance
        return unmapped

    def update_actuals_from_file(self, path: str | Path, **csv_kwargs) -> dict[str, float]:
        """:func:`load_balance_sheet_csv` then :meth:`update_actuals`."""
        return self.update_actuals(load_balance_sheet_csv(path, **csv_kwargs))

    def suggest_next_year_budget(
        self,
        *,
        months_elapsed: int = 12,
        inflation_rate: float = 0.0,
        max_rent_increase_pct: float = 0.05,
        prior_year_actuals: dict[str, float] | None = None,
        overrides: dict[str, float] | None = None,
        current_year_weight: float = 0.6,
        rounding: int = 500,
        rent_rounding: int = 1000,
        min_rent_increase_pct: float = 0.005,
    ) -> Budget:
        """A budget for the next fiscal year.

        1. Expense lines: the larger of this year's budget and the actual
           extrapolated to a full year (blended with ``prior_year_actuals``
           by ``current_year_weight`` when given), plus inflation.
        2. Income lines: this year's budget.
        3. ``overrides`` (line key → amount) replace the suggestion.
        4. Every line is rounded to ``rounding`` (0 or 1: no rounding).
        5. If the liquidity result is a deficit, the rent is raised by
           what covers it, capped at ``max_rent_increase_pct``; increases
           up to ``min_rent_increase_pct`` are skipped. Rent never falls.

        The suggested rent is only in ``rent_amount``; income lines are not
        changed, so the budget's result is before any rent increase.
        """
        overrides = overrides or {}
        prior = prior_year_actuals or {}
        new = Budget(_increment_fiscal_year(self.budget.fiscal_year),
                     rent_amount=self.budget.rent_amount,
                     mortgage_principal=self.budget.mortgage_principal,
                     depreciation=self.budget.depreciation)

        for cat in self.budget.categories.values():
            new_cat = BudgetCategory(cat.key, cat.name, cat.category_type)
            for item in cat.items.values():
                if item.key in overrides:
                    amount = overrides[item.key]
                elif cat.category_type is CategoryType.INCOME:
                    amount = item.budgeted
                else:
                    actual = extrapolate_annual(item.actual, months_elapsed)
                    if item.key in prior:
                        actual = (current_year_weight * actual
                                  + (1 - current_year_weight) * prior[item.key])
                    base = max(abs(item.budgeted), abs(actual))
                    amount = (-base if item.budgeted < 0 else base) * (1 + inflation_rate)
                new_cat.add_item(BudgetLineItem(item.key, item.name, _round_to(amount, rounding)))
            new.add_category(new_cat)

        deficit = -new.liquidity_result_budgeted
        if deficit > 0 and new.rent_amount > 0:
            increase = min(deficit / new.rent_amount, max_rent_increase_pct)
            if increase > min_rent_increase_pct:
                new.rent_amount = _round_to(new.rent_amount * (1 + increase), rent_rounding)
        return new

    def variance_report(self) -> list[dict]:
        """One record per line: ``category``, ``item``, ``key``, ``budgeted``,
        ``actual``, ``variance`` and ``utilisation_pct``. Pass it to
        ``pandas.DataFrame`` for a table."""
        return [
            {"category": cat.name, "item": item.name, "key": item.key,
             "budgeted": item.budgeted, "actual": item.actual, "variance": item.variance,
             "utilisation_pct": (None if item.utilisation is None
                                 else round(item.utilisation * 100, 1))}
            for cat in self.budget.categories.values() for item in cat.items.values()
        ]


def _round_to(value: float, nearest: int) -> float:
    """Round to the nearest multiple of ``nearest`` (no rounding if <= 0)."""
    return round(value / nearest) * nearest if nearest > 0 else value


def _increment_fiscal_year(label: str) -> str:
    """``'2025/2026'`` → ``'2026/2027'``, ``'2025'`` → ``'2026'``.

    Raises:
        ValueError: For any other label.
    """
    try:
        return "/".join(str(int(part) + 1) for part in label.split("/"))
    except ValueError:
        raise ValueError(f"Cannot derive the next fiscal year from {label!r}.") from None
