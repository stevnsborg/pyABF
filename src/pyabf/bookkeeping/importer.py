"""Read bank statements and transaction lists from Excel and CSV files.

:func:`read_transactions` finds the header row, recognises the columns of
the common Danish bank exports (Danske Bank, Nordea, Jyske Bank, Sydbank,
Arbejdernes Landsbank, Lunar, ...) and of hand-made sheets, and returns
the transactions plus a list of the rows it could not read and why.
Nothing is skipped silently.

Recognised column names (case and accents ignored):

======================  =========================================================
Field                   Header names
======================  =========================================================
date (required)         Dato, Bogført, Bogføringsdato, Posteringsdato, Date
amount (required\\*)     Beløb, Beløb i DKK, Amount
in / out (\\*)           Indbetaling / Udbetaling, Ind / Ud, Kredit / Debet
text                    Tekst, Beskrivelse, Posteringstekst, Text, Description
counterparty            Modtager, Afsender, Navn, Modpart, Counterparty
reference               Bilag, Bilagsnr., Reference, Ref., Voucher
balance                 Saldo, Balance
value date              Rentedato, Valør, Valørdato, Value date
id                      Id, Transaktions-id, Transaction id
account                 Konto, Kontonr., Kategori, Account
======================  =========================================================

\\* Either one signed amount column, or two columns for money in and out.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from itertools import pairwise
from pathlib import Path

from .transactions import Transaction, parse_amount, parse_date

FIELDS = ("date", "amount", "amount_in", "amount_out", "text", "counterparty", "reference", "balance",
          "value_date", "external_id", "account")

_SYNONYMS: dict[str, tuple[str, ...]] = {
    "date": ("dato", "bogfort", "bogforingsdato", "bogfort dato", "posteringsdato", "date", "booking date",
             "transaktionsdato", "handelsdato"),
    "amount": ("belob", "belob i dkk", "belob dkk", "amount", "belob (dkk)"),
    "amount_in": ("indbetaling", "indbetalinger", "ind", "kredit", "indsat", "credit", "in"),
    "amount_out": ("udbetaling", "udbetalinger", "ud", "debet", "haevet", "debit", "out"),
    "text": ("tekst", "beskrivelse", "posteringstekst", "text", "description", "transaktionstekst",
             "meddelelse"),
    "counterparty": ("modtager", "afsender", "navn", "modpart", "counterparty", "payee", "betalingsmodtager",
                     "modtagernavn"),
    "reference": ("bilag", "bilagsnr", "bilagsnummer", "reference", "ref", "voucher", "egen reference"),
    "balance": ("saldo", "balance", "saldo (dkk)"),
    "value_date": ("rentedato", "valor", "valordato", "value date", "rentedag"),
    "external_id": ("id", "transaktions-id", "transaktionsid", "transaction id", "posterings-id"),
    "account": ("konto", "kontonr", "kontonummer", "kategori", "account", "category"),
}


def _norm_header(value: object) -> str:
    s = unicodedata.normalize("NFKD", str(value or "")).replace("ø", "o").replace("Ø", "o")
    s = s.replace("æ", "ae").replace("Æ", "ae").replace("å", "a").replace("Å", "a")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower().strip()
    return re.sub(r"[.:]+$", "", re.sub(r"\s+", " ", s))


_LOOKUP = {_norm_header(name): fld for fld, names in _SYNONYMS.items() for name in names}


@dataclass
class ColumnMap:
    """Which column (0-based) holds which field; ``None`` if absent."""

    columns: dict[str, int] = field(default_factory=dict)

    def __getitem__(self, name: str) -> int | None:
        return self.columns.get(name)

    @property
    def is_complete(self) -> bool:
        return "date" in self.columns and (
            "amount" in self.columns or ("amount_in" in self.columns and "amount_out" in self.columns))

    @classmethod
    def detect(cls, header: Sequence[object]) -> ColumnMap:
        """Match header cells to fields; the first column of a field wins."""
        found: dict[str, int] = {}
        for i, cell in enumerate(header):
            fld = _LOOKUP.get(_norm_header(cell))
            if fld is not None and fld not in found:
                found[fld] = i
        return cls(found)

    @classmethod
    def from_names(cls, header: Sequence[object], names: dict[str, str]) -> ColumnMap:
        """Columns given by the caller as ``{field: header name}``.

        Raises:
            ValueError: For an unknown field or a header that is not there.
        """
        normalised = [_norm_header(h) for h in header]
        found = {}
        for fld, name in names.items():
            if fld not in FIELDS:
                raise ValueError(f"Unknown field {fld!r}; use one of {', '.join(FIELDS)}.")
            try:
                found[fld] = normalised.index(_norm_header(name))
            except ValueError:
                raise ValueError(f"Column {name!r} not found in the header.") from None
        return cls(found)


@dataclass
class RowProblem:
    """A row that was not imported. ``row`` is 1-based as in Excel."""

    row: int
    message: str
    values: tuple = ()


@dataclass
class ImportResult:
    """What :func:`read_transactions` found.

    Attributes:
        transactions: The readable rows, in file order.
        problems: Rows that could not be read (not imported).
        columns: The column map used.
        header_row: 1-based row number of the header.
        sheet: The sheet read (Excel only).
    """

    transactions: list[Transaction]
    problems: list[RowProblem]
    columns: ColumnMap
    header_row: int
    sheet: str | None = None

    @property
    def date_range(self) -> tuple[date, date] | None:
        if not self.transactions:
            return None
        dates = [t.date for t in self.transactions]
        return min(dates), max(dates)

    @property
    def total_in(self) -> Decimal:
        return sum((t.amount for t in self.transactions if t.amount > 0), Decimal(0))

    @property
    def total_out(self) -> Decimal:
        return sum((t.amount for t in self.transactions if t.amount < 0), Decimal(0))

    def balance_breaks(self) -> list[Transaction]:
        """Rows where the exported balance does not follow from the previous row.

        A break means a missing or extra line in the export, or a file that
        is not in date order. Empty when the file has no balance column.
        """
        rows = [t for t in self.transactions if t.balance is not None]
        breaks = []
        forward = backward = 0
        for prev, cur in pairwise(rows):
            forward += prev.balance + cur.amount == cur.balance          # oldest first
            backward += cur.balance + prev.amount == prev.balance        # newest first
        newest_first = backward > forward
        for prev, cur in pairwise(rows):
            ok = (cur.balance + prev.amount == prev.balance) if newest_first else (
                prev.balance + cur.amount == cur.balance)
            if not ok:
                breaks.append(cur)
        return breaks


# --- reading files -------------------------------------------------------------------------

def read_rows(source: str | Path | bytes, *, filename: str = "", sheet: str | int | None = None,
              encoding: str | None = None, delimiter: str | None = None) -> tuple[list[list[object]], str | None]:
    """All rows of an Excel sheet or CSV file as lists of cell values.

    Args:
        source: A path, or the file's bytes (then ``filename`` gives the type).
        sheet: Excel sheet name or 0-based index; default the first sheet
            that has data.
        encoding: CSV encoding; default UTF-8, falling back to Windows-1252.
        delimiter: CSV delimiter; default detected among ``; , tab``.

    Returns:
        The rows and the sheet name (``None`` for CSV).

    Raises:
        ValueError: For an unknown file type or sheet.
    """
    name = filename or (str(source) if not isinstance(source, bytes) else "")
    suffix = Path(name).suffix.lower()
    data = source if isinstance(source, bytes) else Path(source).read_bytes()
    if suffix in (".xlsx", ".xlsm") or data[:2] == b"PK":
        return _read_excel(data, sheet)
    if suffix in ("", ".csv", ".txt", ".tsv"):
        return _read_csv(data, encoding, delimiter), None
    raise ValueError(f"Unsupported file type {suffix!r}: use .xlsx, .xlsm or .csv (save .xls as .xlsx).")


def _read_excel(data: bytes, sheet: str | int | None) -> tuple[list[list[object]], str]:
    try:
        from openpyxl import load_workbook
    except ImportError as e:  # pragma: no cover - openpyxl is a declared dependency
        raise ImportError("Reading Excel files needs openpyxl: pip install 'pyABF[excel]'.") from e
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        if sheet is None:
            ws = next((w for w in wb.worksheets if w.max_row and w.max_row > 1), wb.worksheets[0])
        elif isinstance(sheet, int):
            ws = wb.worksheets[sheet]
        else:
            ws = wb[sheet]
    except (KeyError, IndexError):
        raise ValueError(f"Sheet {sheet!r} not found; sheets: {', '.join(wb.sheetnames)}.") from None
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    title = ws.title
    wb.close()
    return rows, title


def _read_csv(data: bytes, encoding: str | None, delimiter: str | None) -> list[list[object]]:
    if encoding:
        text = data.decode(encoding)
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252")
    if delimiter is None:
        sample = "\n".join(text.splitlines()[:20])
        delimiter = max(";,\t", key=sample.count)
    return [list(r) for r in csv.reader(io.StringIO(text), delimiter=delimiter)]


def find_header(rows: list[list[object]], max_scan: int = 30,
                names: dict[str, str] | None = None) -> tuple[int, ColumnMap]:
    """The 0-based index of the header row and its column map.

    The header is the first row among the first ``max_scan`` that names a
    date and an amount column. Rows above it (account name, period, ...)
    are ignored. ``names`` (``{field: header}``) overrides detection: the
    header row must then contain every name given.

    Raises:
        ValueError: If no such row is found, or ``names`` has an unknown field.
    """
    for fld in names or {}:
        if fld not in FIELDS:
            raise ValueError(f"Unknown field {fld!r}; use one of {', '.join(FIELDS)}.")
    for i, row in enumerate(rows[:max_scan]):
        cmap = ColumnMap.detect(row)
        if names:
            try:
                cmap = ColumnMap({**cmap.columns, **ColumnMap.from_names(row, names).columns})
            except ValueError:
                continue
        if cmap.is_complete:
            return i, cmap
    if names:
        raise ValueError(f"No header row with the columns {', '.join(map(repr, names.values()))} and a date "
                         f"and an amount column in the first {max_scan} rows.")
    raise ValueError("No header row with a date and an amount column (e.g. 'Dato' and 'Beløb') in the "
                     f"first {max_scan} rows. Name the columns with columns={{'date': ..., 'amount': ...}}.")


def read_transactions(source: str | Path | bytes, *, filename: str = "", sheet: str | int | None = None,
                      columns: dict[str, str] | None = None, encoding: str | None = None,
                      delimiter: str | None = None, invert_sign: bool = False) -> ImportResult:
    """Read the transactions of a bank export or a transaction sheet.

    Args:
        source: Path to an ``.xlsx``/``.xlsm``/``.csv`` file, or its bytes.
        filename: Name of the file when ``source`` is bytes.
        sheet: Excel sheet (name or index).
        columns: ``{field: header}`` to name the columns yourself, e.g.
            ``{"date": "Bogf. dato", "amount": "Beløb"}``; the other fields
            are still detected.
        invert_sign: For sheets where money out is positive.

    Rows without a date and amount are skipped and listed in
    :attr:`ImportResult.problems` unless the whole row is empty or it is a
    subtotal/opening-balance line (text such as "Saldo", "I alt", "Primo").
    """
    rows, sheet_name = read_rows(source, filename=filename, sheet=sheet, encoding=encoding, delimiter=delimiter)
    header_idx, cmap = find_header(rows, names=columns)

    def cell(row: list[object], fld: str) -> object:
        i = cmap[fld]
        return row[i] if i is not None and i < len(row) else None

    def text(row: list[object], fld: str) -> str:
        v = cell(row, fld)
        return "" if v is None else (str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)).strip()

    txs: list[Transaction] = []
    problems: list[RowProblem] = []
    for n, row in enumerate(rows[header_idx + 1:], start=header_idx + 2):
        if all(v is None or str(v).strip() == "" for v in row):
            continue
        label = text(row, "text").lower()
        raw_date = cell(row, "date")
        try:
            d = parse_date(raw_date)
        except ValueError:
            if raw_date in (None, "") and re.match(r"^(saldo|primo|ultimo|i alt|total|sum)\b", label):
                continue
            problems.append(RowProblem(n, f"Ugyldig dato / invalid date: {raw_date!r}", tuple(row)))
            continue
        try:
            amount = _amount(row, cmap, cell)
        except ValueError as e:
            problems.append(RowProblem(n, f"Ugyldigt beløb / invalid amount: {e}", tuple(row)))
            continue
        if invert_sign:
            amount = -amount
        balance = value_date = None
        if cell(row, "balance") not in (None, ""):
            try:
                balance = parse_amount(cell(row, "balance"))
            except ValueError:
                problems.append(RowProblem(n, f"Saldo kunne ikke læses / balance ignored: "
                                              f"{cell(row, 'balance')!r}", tuple(row)))
        if cell(row, "value_date") not in (None, ""):
            try:
                value_date = parse_date(cell(row, "value_date"))
            except ValueError:
                value_date = None
        txs.append(Transaction(
            date=d, amount=amount, text=text(row, "text"), counterparty=text(row, "counterparty"),
            reference=text(row, "reference"), balance=balance, value_date=value_date,
            external_id=text(row, "external_id"), account=text(row, "account") or None, row=n))
    return ImportResult(txs, problems, cmap, header_idx + 1, sheet_name)


def _amount(row: list[object], cmap: ColumnMap, cell) -> Decimal:
    if cmap["amount"] is not None:
        return parse_amount(cell(row, "amount"))
    money_in, money_out = cell(row, "amount_in"), cell(row, "amount_out")
    has_in = money_in not in (None, "")
    has_out = money_out not in (None, "")
    if not (has_in or has_out):
        raise ValueError("both in and out are empty")
    total = Decimal(0)
    if has_in:
        total += abs(parse_amount(money_in))
    if has_out:
        total -= abs(parse_amount(money_out))
    return total
