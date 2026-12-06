# pyABF

Tools for computing and modelling the finances of a Danish housing
cooperative (*andelsboligforening*, ABF): units and share values, mortgage
loans, budgets vs. actuals, land tax (*grundskyld*), a DCF property
valuation (*valuarvurdering*) and the association's bookkeeping: bank
imports without duplicates, a double-entry ledger, monthly and annual
reports with the key figures (*nøgleoplysninger*), health signals and the
Danish rules that apply.

The package is generic. Everything specific to one cooperative (units,
loans, chart of accounts, valuation assumptions) is passed in by the caller.

## Installation

Requires Python 3.12+.

```bash
pip install -e ".[dev]"
pip install -e ".[plot]"   # optional: matplotlib for pyabf.plotting
pip install -e ".[docs]"   # optional: documents (Jinja2, Markdown, WeasyPrint for PDF)
pip install -e ".[excel]"  # optional: read .xlsx bank exports and write Excel reports (openpyxl)
```

## Development

```bash
pip install -e ".[dev,docs]"
ruff check .                         # lint (config in pyproject.toml)
coverage run -m pytest && coverage report   # tests, the README examples, ≥ 99 % coverage
```

The database tests need a PostgreSQL superuser connection:

```bash
pip install -r database/requirements.txt
cd database && TEST_ADMIN_URL=postgresql://postgres:postgres@localhost:5432/postgres pytest
```

CI (`.github/workflows/ci.yml`) runs all three on every push. See
[CHANGELOG.md](CHANGELOG.md) for changes between versions and
[AUDIT.md](AUDIT.md) for the code audit behind 0.2.0.

## Modules

| Module | Contents |
| --- | --- |
| `pyabf.cooperative` | `HousingCooperative`: the main entry point that ties everything together |
| `pyabf.units` | `Unit`, `CooperativeUnit`, `CommercialUnit`, `Improvement` |
| `pyabf.shares` | `ShareCalculation`: property value + liquid assets − debt − buffer → share price per m² |
| `pyabf.plotting` | Monte Carlo charts: share-value ranges per andel, cumulative curves (needs matplotlib) |
| `pyabf.loan` | `Loan`: annuity loans with interest-only periods, contribution rate and bond price |
| `pyabf.accounting` | `AccountEntry`, `AnnualReport`, `DEFAULT_NOTES` |
| `pyabf.budget` | `Budget`, `BudgetTracker`, `AccountMapping`, balance-sheet CSV import, `extrapolate_annual` |
| `pyabf.tax` | `compute_property_tax`, `project_property_tax`: grundskyld under the 2024+ transition rules |
| `pyabf.valuation` | `ValuationAssumptions`, `DCFModel`, `run_sensitivity`, `run_monte_carlo`, `ValuationReport`, `BudgetValuationMapping` |
| `pyabf.project` | `ProjectPlan`: a project budget paid monthly over its duration; a share of it is added to the valuation's improvements |
| `pyabf.financing` | `ProjectFinancing`: pay a project from a loan, a construction credit, liquid assets or a mix, with deposit interest; the credit is refinanced by a loan or paid from the bank at the end |
| `pyabf.documents` | `Invoice`, `Agenda`, `Minutes`, `SalesNotice`, `Notice`, `HouseStyle`: templated documents in one house style, exported to Markdown, HTML and PDF (needs the `docs` extra) |
| `pyabf.bookkeeping` | `read_transactions`, `LocalBooks`, `Ledger`, `Categorizer`, `monthly_report`, `annual_report`, `compute_key_figures`, `assess`, `assess_corporate_tax`, `guide`: bookkeeping for the association, from a bank export to the annual report; command line `pyabf-books` |
| `pyabf.ois` | `OISClient`, `fetch_units`, `fetch_floors`: load a property's BBR units and floors (basements, roof floors) from OIS.dk by BFE number |

All amounts are in DKK. Rates are fractions (`0.02` = 2 %).

## Quick start

### The cooperative, units and share price

```python
>>> from pyabf import HousingCooperative, CooperativeUnit, CommercialUnit, Loan
>>> coop = HousingCooperative(
...     name="A/B Example",
...     units=[
...         CooperativeUnit("Street 1, st. tv.", area=60, rooms=2),
...         CooperativeUnit("Street 1, st. th.", area=80, rooms=3),
...         CommercialUnit("Street 1, kld.", area=100, rooms=1,
...                        is_rental=True, fixed_rent=120_000),
...     ],
...     owned_rate_per_sqm=650,      # boligafgift, DKK/m²/year
...     loans=[Loan("Loan 1", principal=5_000_000, interest_rate=0.02,
...                 term_years=30, bond_price=90)],
... )
>>> coop.total_annual_income
211000
>>> round(coop.compute_and_update_shares(property_value=10_000_000))
39286

```

### Loading units from OIS.dk

Given the BFE numbers of the cooperative's properties, the units (area,
rooms, bathrooms, address) can be fetched from BBR via OIS.dk. Housing
units become `CooperativeUnit`, everything else `CommercialUnit`. BBR does
not say which units the cooperative lets out, so all units start as
owner-occupied.

```python
coop = HousingCooperative.from_ois("A/B Example", bfe_numbers=[6018310],
                                   owned_rate_per_sqm=650)
# or, on an existing cooperative:
coop.add_units_from_ois([6018310])

# Basements and roof floors are not units in BBR; fetch them separately
from pyabf import fetch_floors
basements = [f for f in fetch_floors([6018310]) if f.kind == "basement"]
```

### Loans

```python
>>> loan = Loan("Loan 2", principal=1_000_000, interest_rate=0.03,
...             contribution_rate=0.005, term_years=20, payments_per_year=4)
>>> round(loan.balance_after_years(10))
586248
>>> list(loan.annual_schedule().columns)
['loan', 'year', 'interest', 'principal_payment', 'total_payment', 'closing_balance', 'market_value']

```

### Budget vs. actuals

Amounts follow the bookkeeping sign convention: expenses positive, income
negative. The mapping from account numbers to budget lines is up to you.

```python
>>> import io
>>> from pyabf import (Budget, BudgetCategory, BudgetLineItem, CategoryType,
...                    AccountMapping, BudgetTracker, load_balance_sheet_csv)
>>> budget = Budget(fiscal_year="2025/2026", rent_amount=1_000_000)
>>> income = BudgetCategory("income", "Indtægter", CategoryType.INCOME)
>>> income.add_item(BudgetLineItem("rent", "Boligafgift", budgeted=-1_000_000))
>>> ops = BudgetCategory("ops", "Driftsudgifter", CategoryType.EXPENSE)
>>> ops.add_item(BudgetLineItem("insurance", "Forsikringer", budgeted=200_000))
>>> budget.add_category(income); budget.add_category(ops)
>>> mapping = AccountMapping({"11310": "rent", "13100": "insurance"})
>>> csv_text = (
...     "Fin.;Konto;Tekst;D/S;Bem.;Bev. per.;Saldo pr.;Budget året\n"
...     "1;11310;Boligafgift;;;0,00;-500.000,00;-1.000.000,00\n"
...     "1;13100;Forsikringer;;;0,00;110.000,00;200.000,00\n"
... )
>>> tracker = BudgetTracker(budget, mapping)
>>> tracker.update_actuals(load_balance_sheet_csv(io.StringIO(csv_text)))
{}
>>> budget.find_item("insurance").utilisation
0.55
>>> nxt = tracker.suggest_next_year_budget(months_elapsed=6, inflation_rate=0.02)
>>> nxt.fiscal_year, nxt.find_item("insurance").budgeted
('2026/2027', 224500)

```

### Land tax (grundskyld)

```python
>>> from pyabf import compute_property_tax
>>> tax, increase = compute_property_tax(
...     new_property_value=20_000_000, old_property_value=200_000,
...     tax_rate=0.026, tax_year=2026)
>>> round(tax), round(increase)
(245120, 19760)

```

The rule parameters (first year 2024, 2.8 % first-year increase, 4.75 %
annual cap, 20 % discount) are keyword arguments you can override.
`project_property_tax` gives the same for a range of years:

```python
>>> from pyabf import project_property_tax
>>> table = project_property_tax(20_000_000, 200_000, 0.026, start_year=2025, end_year=2027)
>>> list(table.columns), round(table.loc[2026, "tax"])
(['tax', 'increase'], 245120)

```

### DCF valuation

```python
>>> from pyabf.valuation import (
...     ValuationAssumptions, PropertyDescription, RentAssumptions,
...     ModernizationPlan, OperatingCostAssumptions, EconomicAssumptions,
...     DCFModel, run_sensitivity,
... )
>>> assumptions = ValuationAssumptions(
...     property_desc=PropertyDescription(total_building_area=5_000,
...                                       residential_area=4_500),
...     rent=RentAssumptions(base_rent_per_sqm=800,
...                          modernized_rent_per_sqm=1_400,
...                          total_base_residential_rent=3_600_000),
...     modernization=ModernizationPlan(total_area_sqm=4_500,
...                                     cost_per_sqm=15_000,
...                                     duration_years=15),
...     operating=OperatingCostAssumptions(total_operating_cost=1_200_000),
...     economic=EconomicAssumptions(inflation_rate=0.02,
...                                  required_real_return=0.0325),
... )
>>> result = DCFModel(assumptions).compute()
>>> result.total_value_rounded > 0
True
>>> grid = run_sensitivity(assumptions)  # required return × rent level
>>> grid.to_dataframe().shape
(7, 5)

```

`ValuationReport(result, assumptions).to_text()` renders a full text report
with the assumptions, NPV breakdown, cash-flow table and sensitivity grid.

### Project plans

A `ProjectPlan` has a budget and a duration in months. The cost is paid in
equal monthly amounts from the start month. `improvement_fraction` is the
share of the cost that counts as an improvement: `add_to_valuation` adds
one `ImprovementAllowance` per calendar year (the amount paid that year) to
the valuation's improvements.

```python
>>> from pyabf import ProjectPlan
>>> plan = ProjectPlan("New windows", budget=2_400_000, duration_months=18,
...                    start_year=2026, start_month=10,
...                    improvement_fraction=0.30, yield_rate=0.05)
>>> round(plan.monthly_payment), plan.improvement_value
(133333, 720000.0)
>>> plan.end_year, plan.end_month
(2028, 3)
>>> annual = plan.annual_payments()        # summed per calendar year
>>> annual["months"].to_dict()
{2026: 3, 2027: 12, 2028: 3}
>>> annual["improvement"].round().to_dict()
{2026: 120000.0, 2027: 480000.0, 2028: 120000.0}
>>> plan.add_to_valuation(assumptions)
>>> [imp.name for imp in assumptions.improvements]
['New windows (2026)', 'New windows (2027)', 'New windows (2028)']
>>> round(assumptions.total_improvement_allowance)   # 720,000 × 5 %
36000

```

`payment_schedule()` gives the month-by-month payments.

### Financing a project

`ProjectFinancing` pays a project's monthly payments from a loan taken at
the start (`loan_fraction`), a construction credit drawn month by month
(`credit_fraction`) and liquid assets (the rest). The bank balance starts
at `liquid_assets`, holds the loan's proceeds, pays the loan's payments
and earns `deposit_rate`. At the end of the project the credit, including
capitalised interest, is either refinanced by a loan
(`credit_settlement="loan"`, on `settlement_loan` terms or else `loan`'s)
or paid from the bank (`"liquid"`). Loans are raised at their bond price.

```python
>>> from pyabf import ProjectFinancing
>>> fin = ProjectFinancing(
...     plan,                                   # the 2.4M window project
...     loan_fraction=0.5, credit_fraction=0.3, # 20 % from liquid assets
...     loan=Loan("Windows loan", interest_rate=0.04, term_years=30,
...               interest_only_years=2, bond_price=98),
...     credit_interest_rate=0.06,
...     liquid_assets=1_000_000, deposit_rate=0.015,
...     credit_settlement="loan",
... )
>>> [loan.name for loan in fin.loans()]
['Windows loan', 'Windows loan (credit)']
>>> s = fin.summary()
>>> round(s["financed_by_credit"]), round(s["credit_at_end"])
(720000, 751432)
>>> fin.shortfall                              # the bank never goes negative
0.0
>>> list(fin.annual_schedule().columns)[:4]
['project_payment', 'credit_draw', 'paid_from_bank', 'credit_interest']

```

`schedule()` has the month-by-month flows and balances. `loans()` gives
the new loans at their original principal (the credit's loan starts when
the project ends), ready to add to `coop.loans`.

### Monte Carlo valuation

`run_monte_carlo` draws the selected parameters from normal distributions
around their base values and re-runs the DCF model for every draw. The
default spread is 2.5 % of the value for amounts and 0.25 percentage
points for rates (`*_rate`, `*_return`, `*_pct`, `*_fraction`), with 1000
draws. Parameters are dotted paths into `ValuationAssumptions`.

```python
>>> from pyabf.valuation import run_monte_carlo, ParameterDistribution
>>> mc = run_monte_carlo(assumptions, n_samples=200, seed=1, parameters=[
...     "economic.required_real_return",                  # ±0.25 pp
...     "rent.modernized_rent_per_sqm",                   # ±2.5 %
...     ParameterDistribution("modernization.cost_per_sqm", std=1_000),
... ])
>>> mc.samples.shape             # one row per draw: inputs + outputs
(200, 7)
>>> list(mc.summary().columns)
['base', 'mean', 'std', 'cv', 'p5', 'p25', 'p50', 'p75', 'p95']
>>> mc.sensitivity().index[0]    # the parameter driving most of the spread
'economic.required_real_return'

```

### From property value to share price

Store the valuation inputs and the balance-sheet items on the
cooperative. The share price is the equity (property value + liquid
assets + other assets − mortgage debt − other liabilities) per m² of
owner-occupied residential area. The debt is taken at market value
(`debt_basis="market"`, the default) or at principal
(`debt_basis="principal"`). A `share_price_buffer` is withheld from the
equity before dividing: it stays in the cooperative but is not
distributed to the andele.

```python
>>> coop.valuation_assumptions = assumptions
>>> coop.liquid_assets = 500_000          # likvide beholdninger
>>> calc = coop.share_calculation(coop.run_valuation())
>>> calc.equity == calc.property_value + 500_000 - 5_000_000 * 0.90
True
>>> coop.share_price_buffer = 1_000_000   # withheld from the share price
>>> calc = coop.share_calculation(coop.run_valuation())
>>> calc.share_equity == calc.equity - 1_000_000
True
>>> list(coop.share_values().columns)     # one row per andel
['area', 'price_per_sqm', 'share_value']

```

The cooperative's `run_monte_carlo` applies the same calculation to every
draw, and also varies the loans' bond prices. `share_value_distribution`
turns the sampled share price into the value of each andel:

```python
>>> mc = coop.run_monte_carlo(n_samples=200, seed=1)
>>> mc.base_values["share_price"] == calc.price_per_sqm
True
>>> "loans.Loan 1.bond_price" in mc.samples
True
>>> list(coop.share_value_distribution(mc).columns)
['area', 'base', 'mean', 'std', 'p5', 'p50', 'p95']

```

### Valuation inputs from the budget

Instead of typing in the operating costs and the commercial rent, they can
be computed from a budget. A `BudgetValuationMapping` maps budget lines to
`OperatingCostAssumptions` fields (any other target name becomes a line in
`other`) and lists the income lines that make up the commercial rent.
`basis` picks the budgeted amounts, the actuals, or the actuals
extrapolated to a full year (`months_elapsed`). Parameters the mapping
does not cover are kept, and keyword overrides win over the budget.

```python
>>> from pyabf import BudgetValuationMapping
>>> shop = BudgetCategory("other_income", "Andre indtægter", CategoryType.INCOME)
>>> shop.add_item(BudgetLineItem("shop_rent", "Erhvervsleje", budgeted=-250_000))
>>> budget.add_category(shop)
>>> coop.add_budget(budget)
>>> mapping = BudgetValuationMapping(
...     operating={"insurance": "insurance"},   # budget line → field
...     commercial_rent=["shop_rent"],
...     basis="budgeted",                        # or "actual" / "extrapolated"
... )
>>> from_budget = coop.valuation_assumptions_from_budget(
...     "2025/2026", mapping, caretaker=180_000)  # explicit value wins
>>> from_budget.total_operating_cost, from_budget.rent.total_commercial_rent
(380000.0, 250000)
>>> result = coop.run_valuation(from_budget)

```

The stored `valuation_assumptions` are not changed; store the result there
to use it by default. `mapping.apply(assumptions, budget)` does the same
without a cooperative.

### Documents: invoices, agendas, minutes, sales notices

`pyabf.documents` drafts the association's documents from templates. Each
document type is a dataclass whose fields are the variable contents (unit
number, price, line items, agenda items ...). The design is a
`HouseStyle`: letterhead, footer, colours, font and language. Every type
renders through the same base template and stylesheet, so all documents
look alike.

| Type | Contents |
| --- | --- |
| `Invoice` | recipient, line items (quantity × unit price), VAT per line or per invoice (25 % by default; `vat_rate=0` for exempt supplies), due date, bank details, payment reference |
| `Agenda` | board / general / extraordinary meeting, numbered items with sub-items (5.1, 5.2), kind, presenter, minutes per item (start times are computed), attachments |
| `Minutes` | attendance, chair and minute-taker, quorum, notes and exact decisions per item, votes and majority, action items, next meeting, signature lines; `Minutes.from_agenda(agenda)` starts from the agenda |
| `SalesNotice` | an andel for sale: unit number, area, rooms, share value + improvements + chattels - deductions (fradrag, e.g. from the valuation report) = price, monthly charge, viewings, deadline; `SalesNotice.from_unit(unit, ...)` takes them from a `CooperativeUnit` |
| `Notice` | a letter or stairwell notice: title, key facts (what / when / where), Markdown body |

```python
>>> from pyabf.documents import HouseStyle, Invoice, LineItem, Party
>>> style = HouseStyle(name="A/B Example", address_lines=["Street 1", "2100 København Ø"],
...                    cvr="12345678", bank_reg="1234", bank_account="0001234567")
>>> invoice = Invoice("2026-014", Party("Jens Hansen", unit="12"),
...                   [LineItem("Extra key", 2, 150, "stk."),
...                    LineItem("Hall rental", 1, 500)],
...                   issue_date="2026-12-04", payment_days=14)
>>> invoice.subtotal, invoice.vat_total, invoice.total     # 25 % VAT unless vat_rate is set
(800.0, 200.0, 1000.0)
>>> str(invoice.due)
'2026-12-18'
>>> md = invoice.to_markdown(style)       # Danish by default; language="en" for English
>>> print(md[md.index("| Beskrivelse"):md.index("<div class=\"totals\"")].strip())
| Beskrivelse | Antal | Enhed | Stk.-pris | Beløb |
|---|--:|---|--:|--:|
| Extra key | 2 | stk. | 150,00 kr. | 300,00 kr. |
| Hall rental | 1 |  | 500,00 kr. | 500,00 kr. |

```

Export:

```python
invoice.to_pdf("outbox/invoice-2026-014.pdf", style)       # PDF
invoice.save("outbox/invoice-2026-014", style, pdf=True)   # .md and .pdf
html = invoice.to_html(style)                              # standalone HTML

from pyabf.documents import markdown_to_pdf
markdown_to_pdf("outbox/invoice-2026-014.md", "outbox/invoice-2026-014.pdf", style)
```

`markdown_to_pdf` exports any Markdown file in the house design, including
one edited by hand after rendering. The letterhead and footer in the
Markdown sit between `<!-- letterhead:start/end -->` and
`<!-- footer:start/end -->` markers and are replaced by the styled
versions. PDF export uses WeasyPrint. If WeasyPrint is not installed or its
system libraries are missing (common on Windows), it falls back to headless
Chromium through Playwright (`pip install playwright && playwright install
chromium`, or set `PYABF_CHROMIUM` to an installed Chrome).

**From data files.** Keep the house style in one `style.toml` and each
document's variables in a `.toml` (or `.json`) file with a `kind` key. The
`pyabf-doc` command (also `python -m pyabf.documents`) renders them:

```bash
pyabf-doc example style -o design/style.toml        # starter house style
pyabf-doc example sales_notice -o data/salg-12.toml  # starter data file
pyabf-doc render data/salg-12.toml --style design/style.toml -o outbox/salg-12 --pdf
pyabf-doc pdf outbox/salg-12.md --style design/style.toml   # after editing the .md
pyabf-doc kinds                                       # list document types
```

Values that are missing appear as `[[...]]` in the output and are listed
on stderr.

**Changing the design.** Colours, fonts, logo, page size, language and
single labels are fields in `style.toml`. For more, set `extra_css` (CSS
appended to the base stylesheet) or `template_dir`, a folder whose
`<kind>.md.j2` files replace the built-in templates
(`src/pyabf/documents/templates/`). A new document type is a template
that starts with `{% extends "base.md.j2" %}`, rendered with
`render_template(path, data, style)`.

### Bookkeeping: bank imports, ledger and reports

`pyabf.bookkeeping` keeps the association's books. It reads bank exports
(`.xlsx`, `.xlsm`, `.csv`) from Danish banks: it finds the header row, reads
Danish number and date formats, and handles one signed amount column or
separate columns for money in and out. Each line gets a fingerprint (bank
account, date, amount, text and its place among identical lines that day, or
the bank's own id). A line already imported is skipped, so importing the same
or an overlapping statement twice adds nothing. Two identical payments on
the same day are both kept. A line with the same amount and a different text
within 3 days is reported as a *look-alike* for you to check.

>>> from datetime import date
>>> from decimal import Decimal
>>> from pyabf.bookkeeping import Transaction, assign_fingerprints, parse_amount, split_duplicates
>>> parse_amount("-1.234,56")
Decimal('-1234.56')
>>> january = assign_fingerprints([Transaction(date(2026, 1, 2), Decimal(4500), "Boligafgift 3.tv")], "5300")
>>> again = assign_fingerprints([Transaction(date(2026, 1, 2), Decimal(4500), "BOLIGAFGIFT 3.TV"),
...                              Transaction(date(2026, 2, 2), Decimal(4500), "Boligafgift 3.tv")], "5300")
>>> check = split_duplicates(again, existing=january)
>>> len(check.new), len(check.duplicates)
(1, 1)

Categorisation rules (regular expressions on the text, `rules.csv`) give each
line an account in a chart of accounts built on the standard layout of an
andelsboligforening's annual accounts (`DEFAULT_CHART`). The `Ledger` posts
balanced journal entries (debit positive), splits a mortgage payment into
interest, contribution and repayment, reverses entries and closes the year.
Posted entries are never changed, only reversed.

`monthly_report` gives the month and the year to date against the budget,
with a full-year forecast, the accounts off budget, the largest expenses,
cash movements and health signals. `annual_report` gives the income
statement and the balance sheet with budget and prior year, next year's
budget, the key figures of BEK 1333/2021 (H1 boligafgift per m², K1 andelsværdi,
M1–M3 maintenance, P friværdi, ...), an estimate of the corporate tax on
lettings to non-members (SEL § 1, stk. 1, nr. 6), and a compliance checklist
(bookkeeping act, retention, bank reconciliation). Both are written as
Markdown, Excel or JSON, in Danish or English.

From the command line, with the books kept as CSV files in a folder:

```bash
pyabf-books init books/ --year 2026        # chart.csv, rules.csv, budget-2026.csv
pyabf-books preview kontoudtog.xlsx         # what would be read; saves nothing
pyabf-books import kontoudtog.xlsx --books books/
pyabf-books uncategorized --books books/    # lines the rules did not place
pyabf-books monthly --books books/ --month 2026-03 -o marts.xlsx
pyabf-books annual --books books/ --year 2026 --share-area 2450 -o aarsrapport-2026.md
pyabf-books guide month-end                 # how-to guides: start, import, month-end, year-end, tax, ...
pyabf-books rules                           # the Danish rules that apply, with sources
```

The same import, ledger and reports are in the database API (`/bank-imports`,
`/journal-entries`, `/reports/monthly`, `/reports/annual`; see
[database/README.md](database/README.md#bookkeeping)), where a unique
constraint on the fingerprint also guards against duplicates.

The reports are the board's working figures. They do not replace the audited
annual accounts, and the tax estimate does not replace the auditor's.

### Plots

```python
from pyabf.plotting import plot_share_value_ranges, plot_share_value_cdf

plot_share_value_ranges(mc, coop)            # every andel, or e.g. [50, 75, 110] m²
plot_share_value_cdf(mc, [62], threshold=1_000_000)  # chance a 62 m² andel is below 1M
```

The range chart shows each andel's 90 % and 50 % intervals, median and base
case. The cumulative curve gives, for any amount, the share of simulations
in which the andel is worth less.

See `ABTR1976/monte_carlo_example.py` for a worked example.

## Database and REST API (separate)

[`database/`](database/) holds a PostgreSQL schema and a FastAPI starting point for an owners'
association (*ejerforening*): units and unit types, pseudonymous (GDPR) ownership, sales and their
amounts, expenditure with receipts and payments, and improvements and deficits per unit. It does
not depend on the `pyabf` package and is not installed with it. See
[database/README.md](database/README.md) and the diagram in `database/docs/data-model.html`.
Its `/generate` endpoints fill invoices, payment reminders, sales notices, agendas, minutes and letters
from the database and render them with `pyabf.documents` (see [Documents](database/README.md#documents)).
Charges and invoices carry 25 % VAT by default, and valuation reports store the deductions (fradrag)
registered on each unit, which flow into sales. Its bookkeeping endpoints import bank exports
without duplicates, post a double-entry ledger and produce the monthly and annual reports with
`pyabf.bookkeeping`.

## License

MIT. See [LICENSE](LICENSE).
