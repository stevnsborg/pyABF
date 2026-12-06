# Changelog

## 0.3.0

Bookkeeping for the association: from the bank export to the annual report.

### Added

- `pyabf.bookkeeping`, a new subpackage:
  - `read_transactions` reads bank exports and transaction sheets (`.xlsx`,
    `.xlsm`, `.csv`). It finds the header row below any preamble, reads
    Danish and English column names and number and date formats, takes one
    signed amount column or separate in/out columns, skips subtotal rows, and
    lists unreadable rows and breaks in the running balance.
  - Duplicate-free imports. `assign_fingerprints` and `split_duplicates`
    give each line a fingerprint (bank account, date, amount, normalised text
    and its place among identical lines that day, or the bank's id). Lines
    already imported are skipped; identical payments on one day are both kept;
    same-amount lines with a different text within 3 days are reported as
    look-alikes.
  - `DEFAULT_CHART`: a chart of accounts on the standard layout of an
    andelsboligforening's annual accounts, with a report group per account.
  - `Categorizer` and `DEFAULT_RULES`: regex rules from bank text to account.
  - `Ledger`: balanced journal entries, mortgage payment splits, reversals,
    opening balances, year-end closing and a trial balance.
  - `monthly_report`: the month and year to date against the budget, a
    full-year forecast, accounts off budget, largest expenses, cash and health
    signals. `annual_report`: income statement, balance sheet, budget and next
    year's budget, key figures, tax estimate, compliance checklist. Both export
    to Markdown, Excel and JSON in Danish or English.
  - `compute_key_figures`: the key figures (nøgleoplysninger) of
    BEK 1333/2021 that the books can give (F2–F4, H1–H3, J, K1–K3, M1–M3, P, R).
  - `assess`: health signals (liquidity, result after repayments, budget
    variance, maintenance per m², reserves, equity, arrears, unhandled bank
    lines) with advice in Danish and English.
  - `danish_rules`: the rules that apply, with sources (ABL § 5,
    BEK 1333/2021, the bookkeeping act and its digital-bookkeeping
    requirement from 2026, SEL § 1, stk. 1, nr. 6 on lettings, VAT, property
    taxes), `assess_corporate_tax` and `compliance_checks`.
  - `guide`: how-to guides (start, import, month-end, year-end, tax, key
    figures, health, rules).
  - `LocalBooks`: the books as CSV files in a folder.
- `pyabf-books`, a command line for all of the above: `init`, `preview`,
  `import` (into a books folder or the database API), `uncategorized`,
  `categorize`, `monthly`, `annual`, `guide`, `rules`.
- `excel` extra (openpyxl).
- Database: migration `0005_bookkeeping.sql` (bank accounts, import batches,
  bank transactions with a unique fingerprint, categorisation rules, journal
  entries that must balance and cannot be changed once posted, closing of
  fiscal years) and the bookkeeping endpoints in `app/routers/bookkeeping.py`.
  See `database/README.md#bookkeeping`.

## 0.2.0

A refactor after a code audit (see [AUDIT.md](AUDIT.md)). The package is
about 25 % smaller (7,766 → 5,785 lines in `src/pyabf`). Test coverage of
`src/pyabf` is up from 91 % to 100 % of lines. The public API is smaller
and more uniform, and some of the changes below break existing code.

### Fixed

- `HousingCooperative.total_annual_principal` and
  `total_annual_debt_service` multiplied the first payment period by the
  number of payments per year. That is wrong for any annuity, where the
  repayment grows each period. It is also wrong for an interest-only
  period that ends during the first year. Both now sum the first year of
  `Loan.annual_schedule()`. Example: a 10-year annuity at 4 % plus one
  with six months of interest-only. The old value was 98,187 DKK; the
  true first-year repayment is 134,662 DKK.
- `Improvement` with linear depreciation and a lifespan of 0 or less now
  fails when it is created. It used to fail only when its value was asked
  for.
- `_increment_fiscal_year` (used by
  `BudgetTracker.suggest_next_year_budget`) raises `ValueError` for a
  label it cannot read, such as `"FY25"`. It used to return `"FY25+1"`.
- The docstring of `run_monte_carlo` named an output column
  (`debt_market_value`) that does not exist. The column is
  `mortgage_debt`.

### Added

- `Loan.first_year()`: the first row of `annual_schedule()`, or zeros for
  an empty schedule.
- `HousingCooperative.set_rates(owned=None, rental=None)` and
  `refresh_rates()`.
- `pyabf.project_property_tax(new, old, rate, start_year, end_year,
  **rules)`: grundskyld for a range of years as a DataFrame indexed by
  year, with columns `tax` and `increase`.
- `pyabf.extrapolate_annual(ytd, months_elapsed, total_months=12)`.
- `Budget.items()`: every line item of the budget.
- `RentAssumptions.uplift_per_sqm`.
- `pyabf.valuation.OPERATING_AMOUNT_FIELDS`, `cash_flow.COLUMNS`,
  `cash_flow.project_year`, `monte_carlo.with_parameters` and
  `monte_carlo.make_rng`.
- Tooling: ruff and coverage config in `pyproject.toml`, which also fails
  the coverage report below 99 %. The `dev` extra now includes `coverage`,
  `ruff` and `matplotlib`. A GitHub Actions workflow runs lint, the
  package tests on Python 3.12 and 3.13, and the database tests against
  PostgreSQL 16.

### Changed (breaking)

**HousingCooperative**

| Removed / changed | Use instead |
| --- | --- |
| `get_annual_report(year)` | `coop.annual_reports.get(year)` |
| `get_budget(fy)` | `coop.budgets.get(fy)` |
| `compute_property_tax(...)` | `pyabf.compute_property_tax(...)` |
| `project_property_tax(...)` (returned a list) | `pyabf.project_property_tax(...)` (returns a DataFrame) |
| `update_budget_actuals_from_file(fy, path)` | `coop.create_budget_tracker(fy).update_actuals_from_file(path)` |
| `suggest_next_budget(fy, **kw)` | `coop.create_budget_tracker(fy).suggest_next_year_budget(**kw)` |
| `run_valuation_with_report(a)` | `ValuationReport(coop.run_valuation(a), a)` |
| `update_share_values(price)` | `compute_and_update_shares(property_value, ...)` |
| `set_owned_rate(r)`, `set_rental_rate(r)` | `set_rates(owned=r)`, `set_rates(rental=r)` |
| `share_calculation`, `compute_share_price` and `compute_and_update_shares` took the balance items positionally, and in different orders | The balance items are keyword-only: `liquid_assets=`, `other_assets=`, `other_liabilities=`, `buffer=` |
| `run_monte_carlo(..., liquid_assets=...)` and so on | Unchanged names, now passed through `**balance` |
| `valuation_assumptions_from_budget` raised `ValueError` for a missing budget | Raises `KeyError`, like every other lookup by fiscal year |

**Other modules**

- `CooperativeUnit.compute_share_value(new_price_per_sqm)`: the argument
  is renamed to `price_per_sqm`.
- `AccountEntry.add_item` and `remove_item` are removed. Use the dict:
  `note.items[key] = amount` and `del note.items[key]`.
- `AccountMapping.add`, `add_many` and `lookup` are removed. Pass the
  mapping when you create it, `AccountMapping({"11310": "rent"})`, and
  edit `mapping.account_to_item` directly.
- The private `BudgetTracker._extrapolate_annual` is replaced by
  `pyabf.extrapolate_annual`.
- The tuples `shares.DEBT_BASES`, `budget_inputs.BUDGET_BASES` and
  `financing.CREDIT_SETTLEMENTS` are removed. The choices are the
  `Literal` types `DebtBasis`, `BudgetBasis` and `CreditSettlement`.
- `pyabf.valuation.DEFAULT_IMPROVEMENT_ALLOWANCES` is removed. It was an
  example list from one cooperative.
- `AnnualCashFlow.improvement_allowances` and `capital_return` are
  removed. The projection always set them to 0, because both are part of
  the rent roll. The columns "Improvement allowances" and "Capital return"
  are gone from `CashFlowProjection.to_dataframe()` and the report.
  `ImprovementAllowance` and `CapitalReturnAssumptions` are still listed
  in the report's inputs.
- `pyabf.valuation.compute_net_present_value` (deprecated since 0.1) and
  the module `valuation/_legacy.py` are removed. Use
  `DCFModel(assumptions).compute()`.
- `pyabf.documents.render_template` treats its argument as a file only if
  it is one line long and names an existing file. Otherwise it is
  template text.

### Database app (`database/`)

There are no changes to the API or schema. Code style only:

- `crud._get_or_404` is public as `get_or_404`, because the routers
  import it.
- `Optional[...]` is now written `... | None`.
- `datetime.UTC`, `contextlib.suppress` and `ClassVar` are used where
  they apply.
- Single-letter `l` variables are renamed.
- `docs/extract_schema.py` is rewritten as functions. Its output is
  byte-identical.
- The test files have an unused import removed.

## 0.1.0

First version.
