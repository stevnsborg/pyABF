"""Bookkeeping for an andelsboligforening: import, ledger, reports, guidance.

* :mod:`~pyabf.bookkeeping.importer`: read bank exports (Excel or CSV) from
  any Danish bank; :mod:`~pyabf.bookkeeping.transactions` recognises lines
  already imported, so nothing is booked twice.
* :mod:`~pyabf.bookkeeping.rules`: categorise lines with rules.
* :mod:`~pyabf.bookkeeping.chart` and :mod:`~pyabf.bookkeeping.ledger`: a
  chart of accounts in the ABF layout and a double-entry ledger.
* :mod:`~pyabf.bookkeeping.reports`: monthly report and annual report
  (results, balance sheet, budget, key figures, tax, checklist).
* :mod:`~pyabf.bookkeeping.health`, :mod:`~pyabf.bookkeeping.danish_rules`
  and :mod:`~pyabf.bookkeeping.guidance`: signals, Danish rules with
  sources, and step-by-step guides.
* :mod:`~pyabf.bookkeeping.store`: the ledger as CSV files in a folder,
  for associations without the database; ``pyabf-books`` is its CLI.

Reading Excel needs openpyxl (``pip install 'pyABF[excel]'``).
"""

from .chart import DEFAULT_CHART, GROUPS, Account, ChartOfAccounts, Group
from .danish_rules import RULES, ComplianceItem, Rule, TaxAssessment, assess_corporate_tax, compliance_checks
from .guidance import guide
from .health import THRESHOLDS, HealthSignal, assess
from .importer import ColumnMap, ImportResult, RowProblem, read_transactions
from .keyfigures import KeyFigure, KeyFigureInputs, KeyFigures, compute_key_figures
from .ledger import JournalEntry, JournalLine, Ledger
from .reports import AnnualReport, MonthlyReport, annual_report, monthly_report, normalize_postings
from .rules import DEFAULT_RULES, Categorizer, CategoryRule, default_categorizer
from .store import ImportSummary, LocalBooks, load_budget
from .transactions import (
    DuplicateCheck,
    Transaction,
    assign_fingerprints,
    fingerprint,
    normalize_text,
    parse_amount,
    parse_date,
    split_duplicates,
)

__all__ = [
    "DEFAULT_CHART",
    "DEFAULT_RULES",
    "GROUPS",
    "RULES",
    "THRESHOLDS",
    "Account",
    "AnnualReport",
    "Categorizer",
    "CategoryRule",
    "ChartOfAccounts",
    "ColumnMap",
    "ComplianceItem",
    "DuplicateCheck",
    "Group",
    "HealthSignal",
    "ImportResult",
    "ImportSummary",
    "JournalEntry",
    "JournalLine",
    "KeyFigure",
    "KeyFigureInputs",
    "KeyFigures",
    "Ledger",
    "LocalBooks",
    "MonthlyReport",
    "RowProblem",
    "Rule",
    "TaxAssessment",
    "Transaction",
    "annual_report",
    "assess",
    "assess_corporate_tax",
    "assign_fingerprints",
    "compliance_checks",
    "compute_key_figures",
    "default_categorizer",
    "fingerprint",
    "guide",
    "load_budget",
    "monthly_report",
    "normalize_postings",
    "normalize_text",
    "parse_amount",
    "parse_date",
    "read_transactions",
    "split_duplicates",
]
