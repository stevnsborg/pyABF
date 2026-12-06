"""A books folder: the ledger as CSV files a treasurer can open in Excel.

For associations without the PostgreSQL database (``database/``). The
folder holds::

    chart.csv          chart of accounts (ChartOfAccounts.to_csv)
    rules.csv          categorisation rules (Categorizer.to_csv)
    transactions.csv   imported bank lines; edit the 'account' column
    journal.csv        manual entries: date, voucher, account, amount, text[, source]
    budget-<label>.csv budgets: account, amount (expenses +, income -)

Bank lines with an account are posted as ``bank account / account``;
lines without one are left out of the reports and counted as
uncategorised. Journal lines with the same voucher form one entry and must
sum to zero.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pandas as pd

from .chart import DEFAULT_CHART, ChartOfAccounts
from .importer import ImportResult, RowProblem, read_transactions
from .rules import DEFAULT_RULES, Categorizer
from .transactions import Transaction, assign_fingerprints, parse_amount, parse_date, split_duplicates

TX_FIELDS = ("fingerprint", "bank_account", "date", "amount", "text", "counterparty", "reference", "balance",
             "account", "source_file", "row", "imported_at")
JOURNAL_FIELDS = ("date", "voucher", "account", "amount", "text", "source")


@dataclass
class ImportSummary:
    """What an import did (or would do, for a dry run)."""

    file: str
    read: int
    new: list[Transaction]
    duplicates: list[Transaction]
    look_alikes: list[tuple[Transaction, Transaction]]
    problems: list[RowProblem]
    balance_breaks: list[Transaction]
    categorized: int
    dry_run: bool = False
    date_range: tuple[date, date] | None = None
    warnings: list[str] = field(default_factory=list)

    def format(self) -> str:
        """A human-readable summary for the command line."""
        verb = "would import" if self.dry_run else "imported"
        lines = [f"{self.file}: {self.read} lines read, {len(self.new)} {verb}, "
                 f"{len(self.duplicates)} already imported (skipped), {len(self.problems)} unreadable."]
        if self.date_range:
            lines.append(f"Period: {self.date_range[0]} to {self.date_range[1]}.")
        if self.new:
            lines.append(f"{self.categorized} of {len(self.new)} new lines got an account from the rules; "
                         f"{len(self.new) - self.categorized} need one (pyabf-books uncategorized).")
        for p in self.problems:
            lines.append(f"  row {p.row}: {p.message}")
        for new, old in self.look_alikes:
            lines.append(f"  look-alike: row {new.row} {new.date} {new.amount} {new.text!r} ~ "
                         f"{old.date} {old.text!r} (already imported). Check it is not a duplicate.")
        for t in self.balance_breaks:
            lines.append(f"  balance break at row {t.row} ({t.date} {t.amount}): a line may be missing.")
        lines += [f"  {w}" for w in self.warnings]
        return "\n".join(lines)


class LocalBooks:
    """A books folder (see the module docstring)."""

    def __init__(self, folder: str | Path) -> None:
        self.folder = Path(folder)
        if not self.folder.is_dir():
            raise FileNotFoundError(f"{self.folder} is not a books folder; create one with 'pyabf-books init'.")

    # --- setup -------------------------------------------------------------------------

    @classmethod
    def init(cls, folder: str | Path, year: int | None = None, chart: ChartOfAccounts | None = None) -> LocalBooks:
        """Create a books folder with the default chart, rules and an empty budget.

        Existing files are kept.
        """
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        chart = chart or DEFAULT_CHART
        year = year or date.today().year
        if not (folder / "chart.csv").exists():
            chart.to_csv(folder / "chart.csv")
        if not (folder / "rules.csv").exists():
            Categorizer(DEFAULT_RULES).to_csv(folder / "rules.csv")
        for name, header in (("transactions.csv", TX_FIELDS), ("journal.csv", JOURNAL_FIELDS)):
            if not (folder / name).exists():
                with open(folder / name, "w", newline="", encoding="utf-8") as f:
                    csv.writer(f).writerow(header)
        budget = folder / f"budget-{year}.csv"
        if not budget.exists():
            with open(budget, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["account", "amount", "name"])
                for a in chart.in_section("operating_income", "operating_expense", "financial_income",
                                          "financial_expense"):
                    w.writerow([a.number, 0, a.name])
        return cls(folder)

    @property
    def chart(self) -> ChartOfAccounts:
        p = self.folder / "chart.csv"
        return ChartOfAccounts.from_csv(p) if p.exists() else DEFAULT_CHART

    @property
    def categorizer(self) -> Categorizer:
        p = self.folder / "rules.csv"
        return Categorizer.from_csv(p) if p.exists() else Categorizer(DEFAULT_RULES)

    # --- transactions ----------------------------------------------------------------------

    def _rows(self) -> list[dict[str, str]]:
        p = self.folder / "transactions.csv"
        if not p.exists():
            return []
        with open(p, newline="", encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))

    def _write_rows(self, rows: list[dict[str, str]]) -> None:
        with open(self.folder / "transactions.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, TX_FIELDS, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)

    @staticmethod
    def _to_tx(r: dict[str, str]) -> Transaction:
        return Transaction(date=parse_date(r["date"]), amount=parse_amount(r["amount"]), text=r.get("text", ""),
                           counterparty=r.get("counterparty", ""), reference=r.get("reference", ""),
                           balance=parse_amount(r["balance"]) if r.get("balance") else None,
                           account=(r.get("account") or "").strip() or None, row=int(r.get("row") or 0),
                           fingerprint=r["fingerprint"])

    def transactions(self, bank_account: str | None = None) -> list[Transaction]:
        """Imported lines (of one bank account if given), in import order."""
        return [self._to_tx(r) for r in self._rows() if bank_account is None or r["bank_account"] == bank_account]

    def uncategorized(self) -> list[Transaction]:
        return [t for t in self.transactions() if not t.account]

    def import_file(self, path: str | Path | bytes, *, bank_account: str = "5300", filename: str = "",
                    sheet: str | int | None = None, columns: dict[str, str] | None = None,
                    dry_run: bool = False, invert_sign: bool = False) -> ImportSummary:
        """Import a bank export into the folder, skipping lines already imported.

        Args:
            bank_account: The ledger account of the bank account (group
                ``likvider``) the export belongs to.

        Raises:
            ValueError: If ``bank_account`` is not a cash account.
        """
        chart = self.chart
        if bank_account not in chart or chart[bank_account].group != "likvider":
            raise ValueError(f"Bank account {bank_account!r} must be an account in group 'likvider' "
                             f"(e.g. {chart.first_in_group('likvider').number}).")
        result: ImportResult = read_transactions(path, filename=filename, sheet=sheet, columns=columns,
                                                 invert_sign=invert_sign)
        txs = assign_fingerprints(result.transactions, bank_account)
        check = split_duplicates(txs, existing=self.transactions(bank_account))
        new = self.categorizer.categorize(check.new)
        warnings = [f"account {t.account!r} on row {t.row} is not in the chart; it was cleared."
                    for t in new if t.account and t.account not in chart]
        new = [t if not t.account or t.account in chart else replace(t, account=None) for t in new]
        if not dry_run and new:
            name = filename or (Path(path).name if not isinstance(path, bytes) else "upload")
            stamp = datetime.now().isoformat(timespec="seconds")
            rows = self._rows()
            rows += [{"fingerprint": t.fingerprint, "bank_account": bank_account, "date": t.date.isoformat(),
                      "amount": f"{t.amount:.2f}", "text": t.text, "counterparty": t.counterparty,
                      "reference": t.reference, "balance": "" if t.balance is None else f"{t.balance:.2f}",
                      "account": t.account or "", "source_file": name, "row": str(t.row), "imported_at": stamp}
                     for t in new]
            self._write_rows(rows)
        label = filename or (str(path) if not isinstance(path, bytes) else "upload")
        return ImportSummary(label, len(txs), new, check.duplicates, check.look_alikes, result.problems,
                             result.balance_breaks(), sum(1 for t in new if t.account), dry_run,
                             result.date_range, warnings)

    def recategorize(self) -> int:
        """Apply the rules to lines without an account; returns how many got one."""
        rows = self._rows()
        cat = self.categorizer
        n = 0
        for r in rows:
            if not (r.get("account") or "").strip():
                rule = cat.match(self._to_tx(r))
                if rule:
                    r["account"] = rule.account
                    n += 1
        if n:
            self._write_rows(rows)
        return n

    # --- ledger ---------------------------------------------------------------------------

    def journal(self) -> pd.DataFrame:
        """The manual entries, checked to balance per voucher.

        Raises:
            ValueError: An entry that does not sum to zero, or a bad row.
        """
        p = self.folder / "journal.csv"
        rows = []
        if p.exists():
            with open(p, newline="", encoding="utf-8-sig") as f:
                for n, r in enumerate(csv.DictReader(f), start=2):
                    if not (r.get("account") or "").strip():
                        continue
                    try:
                        rows.append({"date": parse_date(r["date"]), "voucher": (r.get("voucher") or "").strip(),
                                     "account": r["account"].strip(), "amount": parse_amount(r["amount"]),
                                     "text": r.get("text") or "", "source": (r.get("source") or "manual").strip()})
                    except (ValueError, KeyError) as e:
                        raise ValueError(f"journal.csv line {n}: {e}") from None
        sums: dict[str, Decimal] = {}
        for r in rows:
            if not r["voucher"]:
                raise ValueError(f"journal.csv: every line needs a voucher (line for account {r['account']}).")
            sums[r["voucher"]] = sums.get(r["voucher"], Decimal(0)) + r["amount"]
        unbalanced = {v: s for v, s in sums.items() if s != 0}
        if unbalanced:
            raise ValueError("journal.csv: entries that do not sum to 0: "
                             + ", ".join(f"{v} ({s})" for v, s in unbalanced.items()))
        df = pd.DataFrame(rows, columns=list(JOURNAL_FIELDS))
        df["amount"] = df["amount"].astype(float)
        return df

    def postings(self) -> pd.DataFrame:
        """Bank lines with an account plus the journal, as a postings table for the reports.

        Raises:
            ValueError: If an account is not in the chart.
        """
        chart = self.chart
        rows = []
        for r in self._rows():
            acc = (r.get("account") or "").strip()
            if not acc:
                continue
            if acc not in chart:
                raise ValueError(f"transactions.csv: account {acc!r} ({r['date']} {r['text']!r}) is not in the chart.")
            d, amt, voucher = parse_date(r["date"]), float(parse_amount(r["amount"])), f"B-{r['fingerprint'][:8]}"
            text = r.get("text", "")
            rows += [{"date": d, "voucher": voucher, "account": r["bank_account"], "amount": amt, "text": text,
                      "source": "bank"},
                     {"date": d, "voucher": voucher, "account": acc, "amount": -amt, "text": text, "source": "bank"}]
        bank = pd.DataFrame(rows, columns=list(JOURNAL_FIELDS))
        journal = self.journal()
        frames = [f for f in (bank, journal) if len(f)]
        df = pd.concat(frames, ignore_index=True) if frames else bank
        unknown = sorted(set(df["account"]) - set(chart.accounts))
        if unknown:
            raise ValueError(f"journal.csv: account(s) not in the chart: {', '.join(unknown)}.")
        return df.sort_values(["date", "voucher"], kind="stable").reset_index(drop=True)

    def budget(self, label: str | int) -> dict[str, float]:
        """``budget-<label>.csv`` as ``{account: amount}``; empty if the file is missing."""
        return load_budget(self.folder / f"budget-{label}.csv") if (self.folder / f"budget-{label}.csv").exists() \
            else {}


def load_budget(path: str | Path) -> dict[str, float]:
    """A budget CSV (``account``, ``amount``) as ``{account: amount}``; zero lines are dropped."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not {"account", "amount"} <= set(reader.fieldnames or ()):
            raise ValueError(f"{path}: a budget needs the columns 'account' and 'amount'.")
        out = {}
        for r in reader:
            acc = (r["account"] or "").strip()
            if acc and (r["amount"] or "").strip():
                amount = float(parse_amount(r["amount"]))
                if amount:
                    out[acc] = out.get(acc, 0.0) + amount
        return out
