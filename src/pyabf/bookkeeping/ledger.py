"""A double-entry general ledger (finansbogholderi).

Every posting is a balanced :class:`JournalEntry`: its lines sum to zero
(debit positive, credit negative). Bank transactions become entries
against the bank's asset account; mortgage payments, accruals, opening
balances and depreciation are entered by hand. Entries are never deleted:
a mistake is corrected with :meth:`Ledger.reverse`, as bogføringsloven
requires an audit trail.

The ledger keeps everything in memory. :meth:`Ledger.postings` gives the
flat table the reports in :mod:`pyabf.bookkeeping.reports` read, the same
table the database's ``oa.journal_line`` produces.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

import pandas as pd

from .chart import ChartOfAccounts
from .transactions import CENT, Transaction

SOURCES = ("bank", "manual", "opening", "closing", "adjustment", "reversal")


@dataclass(frozen=True)
class JournalLine:
    account: str
    amount: Decimal
    text: str = ""


@dataclass
class JournalEntry:
    """One voucher (bilag) with its lines.

    Attributes:
        date: Posting date.
        text: Description.
        lines: The lines; amounts sum to zero.
        voucher: Voucher number, set by the ledger (``"2026-0001"``).
        source: ``bank``, ``manual``, ``opening``, ``closing``,
            ``adjustment`` or ``reversal``.
        fingerprint: The bank transaction's fingerprint for ``bank`` entries.
        reverses: Voucher of the entry this one reverses.
    """

    date: date
    text: str
    lines: list[JournalLine]
    voucher: str = ""
    source: str = "manual"
    fingerprint: str = ""
    reverses: str = ""

    def __post_init__(self) -> None:
        if self.source not in SOURCES:
            raise ValueError(f"source must be one of {SOURCES}, got {self.source!r}.")
        if len(self.lines) < 2:
            raise ValueError("A journal entry needs at least two lines.")
        total = sum((ln.amount for ln in self.lines), Decimal(0))
        if total != 0:
            raise ValueError(f"Journal entry {self.text!r} does not balance: lines sum to {total}.")

    @property
    def total_debit(self) -> Decimal:
        return sum((ln.amount for ln in self.lines if ln.amount > 0), Decimal(0))


def _money(value: Decimal | float | int | str) -> Decimal:
    return Decimal(str(value)).quantize(CENT)


@dataclass
class Ledger:
    """The general ledger of one association.

    Attributes:
        chart: The chart of accounts every line must use.
        entries: Posted entries, in posting order.
        closed_until: Entries dated on or before this date are refused
            (the last closed fiscal year's end).
    """

    chart: ChartOfAccounts
    entries: list[JournalEntry] = field(default_factory=list)
    closed_until: date | None = None
    _counters: dict[int, int] = field(default_factory=dict, repr=False)

    def post(self, entry_date: date, text: str, lines: Iterable[tuple[str, Decimal | float | int | str]],
             *, source: str = "manual", fingerprint: str = "", reverses: str = "") -> JournalEntry:
        """Post a balanced entry and give it the next voucher number of its year.

        Args:
            lines: ``(account number, amount)`` pairs, debit positive.

        Raises:
            ValueError: Unknown account, an entry that does not balance, a
                date in a closed year, or a bank transaction posted twice.
        """
        if self.closed_until is not None and entry_date <= self.closed_until:
            raise ValueError(f"The books are closed until {self.closed_until}; post in a later period.")
        if fingerprint and any(e.fingerprint == fingerprint for e in self.entries):
            raise ValueError("This bank transaction is already posted.")
        jl = [JournalLine(acc, _money(amt)) for acc, amt in lines if _money(amt) != 0]
        for ln in jl:
            self.chart[ln.account]          # KeyError for an unknown account
        entry = JournalEntry(entry_date, text, jl, source=source, fingerprint=fingerprint, reverses=reverses)
        n = self._counters.get(entry_date.year, 0) + 1
        self._counters[entry_date.year] = n
        entry.voucher = f"{entry_date.year}-{n:04d}"
        self.entries.append(entry)
        return entry

    def post_transaction(self, tx: Transaction, bank_account: str,
                         split: Iterable[tuple[str, Decimal | float | int | str]] | None = None) -> JournalEntry:
        """Post a bank transaction against ``bank_account``.

        Without ``split`` the counter-account is ``tx.account``. A split
        gives the counter lines yourself, debit positive, summing to
        ``-tx.amount``; e.g. a mortgage payment of -30,000 as
        ``[("4100", 12000), ("4110", 3000), ("6000", 15000)]``.

        Raises:
            ValueError: If the transaction has no account and no split.
        """
        if split is None:
            if not tx.account:
                raise ValueError(f"Row {tx.row} ({tx.date} {tx.text!r} {tx.amount}) has no account; "
                                 "categorise it or give a split.")
            split = [(tx.account, -tx.amount)]
        text = tx.text if not tx.reference else f"{tx.text} ({tx.reference})"
        return self.post(tx.date, text, [(bank_account, tx.amount), *split], source="bank",
                         fingerprint=tx.fingerprint)

    def reverse(self, voucher: str, entry_date: date, text: str = "") -> JournalEntry:
        """Post the opposite of an entry (the only way to undo one).

        Raises:
            KeyError: Unknown voucher.
            ValueError: If it is already reversed.
        """
        original = next((e for e in self.entries if e.voucher == voucher), None)
        if original is None:
            raise KeyError(f"No entry with voucher {voucher!r}.")
        if any(e.reverses == voucher for e in self.entries):
            raise ValueError(f"Entry {voucher} is already reversed.")
        return self.post(entry_date, text or f"Tilbageførsel af {voucher}: {original.text}",
                         [(ln.account, -ln.amount) for ln in original.lines], source="reversal", reverses=voucher)

    def open_balances(self, entry_date: date, balances: dict[str, Decimal | float | int | str],
                      text: str = "Primobalance") -> JournalEntry:
        """Post opening balances (debit positive). The difference goes to retained earnings.

        Use it once, when the books move into this ledger.
        """
        lines = [(acc, amt) for acc, amt in balances.items()]
        diff = -sum((_money(a) for _, a in lines), Decimal(0))
        if diff:
            lines.append((self.chart.first_in_group("overfoert_resultat").number, diff))
        return self.post(entry_date, text, lines, source="opening")

    def close_year(self, start: date, end: date, text: str = "Årsafslutning") -> JournalEntry | None:
        """Transfer the year's result to retained earnings and lock the period.

        Every income and expense account is brought to zero for the year
        with one ``closing`` entry dated ``end``; the result goes to the
        first account of group ``overfoert_resultat``. Returns ``None`` when
        the year has no income or expense.
        """
        balances = self.balances(start, end, kinds=("income", "expense"))
        lines = [(acc, -amt) for acc, amt in balances.items() if amt]
        entry = None
        if lines:
            result = -sum((amt for _, amt in lines), Decimal(0))
            lines.append((self.chart.first_in_group("overfoert_resultat").number, result))
            entry = self.post(end, text, lines, source="closing")
        self.closed_until = end
        return entry

    # --- reading ---------------------------------------------------------------------

    def balances(self, start: date | None = None, end: date | None = None,
                 kinds: tuple[str, ...] | None = None, include_closing: bool = True) -> dict[str, Decimal]:
        """Sum per account of lines dated ``start``..``end`` (inclusive)."""
        out: dict[str, Decimal] = {}
        for e in self.entries:
            if (start and e.date < start) or (end and e.date > end) or (
                    not include_closing and e.source == "closing"):
                continue
            for ln in e.lines:
                if kinds is None or self.chart[ln.account].kind in kinds:
                    out[ln.account] = out.get(ln.account, Decimal(0)) + ln.amount
        return dict(sorted(out.items()))

    def postings(self) -> pd.DataFrame:
        """One row per line: ``date``, ``voucher``, ``account``, ``amount`` (float), ``text``, ``source``."""
        rows = [{"date": e.date, "voucher": e.voucher, "account": ln.account, "amount": float(ln.amount),
                 "text": ln.text or e.text, "source": e.source}
                for e in self.entries for ln in e.lines]
        return pd.DataFrame(rows, columns=["date", "voucher", "account", "amount", "text", "source"])

    def trial_balance(self, start: date | None = None, end: date | None = None) -> pd.DataFrame:
        """Saldobalance: ``account``, ``name``, ``group``, ``kind``, ``balance`` for accounts with movements."""
        rows = [{"account": acc, "name": self.chart[acc].name, "group": self.chart[acc].group,
                 "kind": self.chart[acc].kind, "balance": float(amt)}
                for acc, amt in self.balances(start, end).items()]
        return pd.DataFrame(rows, columns=["account", "name", "group", "kind", "balance"])
