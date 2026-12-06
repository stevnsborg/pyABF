"""Step-by-step guides for the treasurer, shown by ``pyabf-books guide``.

Plain text, English with the Danish terms the administrator and auditor
use. :data:`TOPICS` maps a topic to ``(title, text)``.
"""

from __future__ import annotations

from .danish_rules import RULES

_START = """\
1. Create a books folder:            pyabf-books init books/
   It holds chart.csv (the chart of accounts), rules.csv (categorisation
   rules), journal.csv (manual entries), budget-<year>.csv and the imported
   transactions.csv. Edit chart.csv to the administrator's account numbers
   if they differ, BEFORE importing.
2. Enter opening balances in journal.csv on the first day of the fiscal
   year (from last year's audited balance sheet): property (5000), bank
   (5300), receivables, mortgage debt (6000, negative), reserves (7100,
   negative), andelsindskud (7000, negative). The entry must sum to 0.
3. Fill in budget-<year>.csv from the budget the general meeting adopted
   (expenses positive, income negative).
4. Each month: import the bank export, categorise, report (see 'month-end').
"""

_IMPORT = """\
Export the bank account as Excel (.xlsx) or CSV, whole days, any period.
Overlapping periods are fine: lines already imported are recognised and
skipped.

  pyabf-books preview statement.xlsx            # what will be read; nothing is saved
  pyabf-books import statement.xlsx --books books/
  pyabf-books import statement.xlsx --api http://localhost:8000 \\
      --association-id 1 --bank-account-id 1    # into the database

How duplicates are found: each line gets a fingerprint from the account,
date, amount, text and its number among identical lines that day. Two
identical payments on the same day are both kept; the same line in two
exports is kept once. If the bank gives a transaction id, that is used.

Look-alikes: a new line with the same amount within 3 days of an existing
line but a different text is imported and listed, because banks sometimes
change a line's text after booking. Check them and ignore the duplicate.

Rows that cannot be read (no date, no amount) are listed with their row
number and are NOT imported. Fix the sheet and import again; the lines
already imported are skipped.

If the export has a balance (saldo) column, breaks in the running balance
are reported: they mean a missing line or a file not in date order.
"""

_MONTH_END = """\
Month-end close (månedsafslutning), about 30 minutes:

1. Import the month's bank export(s) for every account (operating, savings).
2. Categorise: lines matching rules.csv get an account automatically.
   'pyabf-books uncategorized' lists the rest; give each an account in
   transactions.csv (column 'account') or add a rule so it happens next
   time. Prefer rules: they make next month faster.
3. Mortgage payments (terminsydelser) go to the suspense account 6190.
   Split them with a manual entry in journal.csv from the lender's
   statement: debit interest 4100, fee 4110, repayment 6000; credit 6190.
4. Check that the bank balance in the report equals the bank statement.
5. Run the report:  pyabf-books monthly --books books/ --month 2026-03 -o 2026-03.md
6. Read the health signals and the accounts off budget. Explain each
   flagged account in one line to the board (timing, or a real overspend?).
7. Keep every voucher (bilag): invoices and receipts, linked by the
   reference in the bank text. The bookkeeping act requires a voucher for
   every entry, kept 5 years.
"""

_YEAR_END = """\
Year-end (årsafslutning) before the accounts go to the auditor:

1. All months closed (above); no uncategorised or unposted lines.
2. Reconcile every bank account and the mortgage debt with the year-end
   statements (bank and lender).
3. Accruals (periodisering) in journal.csv: costs for the year paid next
   year (debit expense, credit 6100), charges paid in advance (6110),
   prepaid costs (5220), arrears (5200).
4. Depreciation (2800 / 5100) if the association depreciates equipment.
5. Run the annual report with the key-figure inputs:
     pyabf-books annual --books books/ --year 2026 --share-area 2450 \\
        --total-area 2700 --property-value 98000000 --budget books/budget-2026.csv \\
        --next-budget books/budget-2027.csv -o annual-2026.xlsx
6. Go through the checklist section; fill in the key figures marked as
   manual (A-G, I, L, N, O, Q) in the notes.
7. The general meeting adopts the accounts, the share value (andelsværdi)
   and the budget. Present the key figures form (bilag 4): F1-F3, H1,
   K1-K3, L1, P.
8. Transfer the result to retained earnings (closing entry) once adopted;
   then the year is locked.
"""

_TAX = """\
Tax and VAT for an andelsboligforening (see 'pyabf-books rules' for sources):

- Boligafgift from members is not taxable.
- Letting to non-members (flats or commercial premises) is business
  activity: the association is taxable on it (SEL § 1, stk. 1, nr. 6) at
  22 %, on rent minus the proportional share of costs (normally by area).
  It must file a corporate tax return. The annual report estimates this;
  the auditor makes the return.
- When letting stops (the last let flat becomes a share), the association
  is taxed on the exit (SEL § 5, stk. 6). Ask the auditor first.
- Letting is VAT-exempt, so costs are booked including VAT. For commercial
  premises voluntary VAT registration (momsloven § 51) can pay off.
- The association pays grundskyld (and maybe dækningsafgift on commercial
  premises); members pay no ejendomsværdiskat. pyabf.compute_property_tax
  projects grundskyld under the 2024 rules.
"""

_KEY_FIGURES = """\
Key figures (nøgleoplysninger, BEK 1333/2021):

Computed by the annual report from the books plus --share-area etc.:
  F2-F4  property value, reserves, reserves % of property value
  H1-H3  charges per andels-m², commercial and residential rent per m²
  J      surplus before repayments per andels-m², last 3 years
  K1-K3  share value, debt less current assets, technical share value per andels-m²
  M1-M3  maintenance per m² (ongoing, restoration, total), last 3 years
  P      equity in the property (property book value minus liabilities)
  R      repayments per andels-m², last 3 years
Filled in by the board: A-G (facts, areas, distribution keys, valuation
principle), I (empty commercial leases), L (maintenance plan), N (energy
label), O and Q (loans: the lenders report these).

Book maintenance on 2500 (ongoing) or 2600 (restoration and renovation)
consistently: M1 and M2 are read from those groups.
"""

_HEALTH = """\
Health signals (rules of thumb; set your own in pyabf.bookkeeping.health.THRESHOLDS):

  liquidity_months      cash ÷ monthly outgoings incl. repayments   watch < 6, act < 3
  result_before_repay.  surplus before repayments                   act < 0
  result_after_repay.   cash result after repayments                watch < 0
  expense_variance_pct  expenses over budget to date                watch ≥ 5 %, act ≥ 10 %
  income_variance_pct   income under budget to date                 watch ≥ 2 %, act ≥ 5 %
  maintenance_per_m2    maintenance per m² per year                 watch < 100, act < 50
  reserve_pct           GF reserves ÷ property value                watch < 2 %, act < 0.5 %
  equity_ratio_pct      equity ÷ property book value                watch < 30 %, act < 15 %
  arrears_pct           arrears ÷ annual charges                    watch ≥ 1 %, act ≥ 3 %
  uncategorized/unposted bank lines still to handle                  watch ≥ 1

Each signal comes with what it means and what the board can do.
"""


def _rules_text() -> str:
    parts = []
    for r in RULES:
        parts.append(f"{r.title} ({r.source})\n  {r.summary_en}\n  {r.url}".rstrip())
    return "\n\n".join(parts) + "\n\nThis is guidance, not legal advice. The auditor's assessment decides.\n"


TOPICS: dict[str, tuple[str, str]] = {
    "start": ("Getting started", _START),
    "import": ("Importing bank exports without duplicates", _IMPORT),
    "month-end": ("Month-end close", _MONTH_END),
    "year-end": ("Year-end and the annual report", _YEAR_END),
    "tax": ("Tax and VAT", _TAX),
    "key-figures": ("Key figures (nøgleoplysninger)", _KEY_FIGURES),
    "health": ("Health signals", _HEALTH),
    "rules": ("Danish rules and sources", _rules_text()),
}


def guide(topic: str | None = None) -> str:
    """The text of a topic, or the list of topics.

    Raises:
        KeyError: Unknown topic.
    """
    if topic is None:
        return "Topics:\n" + "\n".join(f"  {k:<12} {title}" for k, (title, _) in TOPICS.items()) + "\n"
    if topic not in TOPICS:
        raise KeyError(f"Unknown topic {topic!r}; topics: {', '.join(TOPICS)}.")
    title, text = TOPICS[topic]
    return f"{title}\n{'=' * len(title)}\n\n{text}"
