"""``pyabf-books``: bookkeeping for an andelsboligforening from the command line.

    pyabf-books init books/                         # books folder with chart, rules, budget
    pyabf-books preview statement.xlsx              # what would be read; saves nothing
    pyabf-books import statement.xlsx --books books/
    pyabf-books import statement.xlsx --api http://localhost:8000 --association-id 1 --bank-account-id 1
    pyabf-books uncategorized --books books/
    pyabf-books categorize --books books/           # re-apply rules.csv
    pyabf-books monthly --books books/ --month 2026-03 -o report-2026-03.md
    pyabf-books annual --books books/ --year 2026 --share-area 2450 -o annual-2026.xlsx
    pyabf-books guide [topic]                       # how-to guides
    pyabf-books rules                               # Danish rules and sources

Reports are written as Markdown (``.md``), Excel (``.xlsx``) or JSON
(``.json``) by the extension of ``-o``; without ``-o`` Markdown goes to
stdout.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
import uuid
from datetime import date, timedelta
from pathlib import Path

from .guidance import guide
from .importer import read_transactions
from .keyfigures import KeyFigureInputs
from .reports import annual_report, fmt_amount, monthly_report
from .store import LocalBooks, load_budget
from .transactions import assign_fingerprints


def _write(report, out: str | None, lang: str) -> None:
    if out is None:
        sys.stdout.write(report.to_markdown(lang))
        return
    path = Path(out)
    if path.suffix == ".xlsx":
        report.to_excel(path, lang)
    elif path.suffix == ".json":
        path.write_text(json.dumps(report.to_dict(), indent=2, default=str), encoding="utf-8")
    else:
        path.write_text(report.to_markdown(lang), encoding="utf-8")
    print(f"Wrote {path}", file=sys.stderr)


def _cmd_init(a: argparse.Namespace) -> int:
    books = LocalBooks.init(a.folder, a.year)
    print(f"Books folder ready: {books.folder}\n\n{guide('start')}")
    return 0


def _cmd_preview(a: argparse.Namespace) -> int:
    r = read_transactions(a.file, sheet=a.sheet, invert_sign=a.invert_sign)
    txs = assign_fingerprints(r.transactions)
    cols = ", ".join(f"{k}={v + 1}" for k, v in sorted(r.columns.columns.items(), key=lambda p: p[1]))
    print(f"Sheet: {r.sheet or '-'}; header on row {r.header_row}; columns (1-based): {cols}")
    print(f"{len(txs)} transactions" + (f" from {r.date_range[0]} to {r.date_range[1]}" if r.date_range else "")
          + f"; in {fmt_amount(float(r.total_in), 'en', 2)}, out {fmt_amount(float(r.total_out), 'en', 2)}.")
    for t in txs[:a.rows]:
        print(f"  row {t.row:>4}  {t.date}  {t.amount:>12}  {t.text[:50]}")
    for p in r.problems:
        print(f"  row {p.row}: {p.message}")
    for t in r.balance_breaks():
        print(f"  balance break at row {t.row} ({t.date} {t.amount}): a line may be missing.")
    return 1 if r.problems else 0


def _multipart(fields: dict[str, str], file_name: str, data: bytes) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{file_name}"\r\n'
                 "Content-Type: application/octet-stream\r\n\r\n".encode() + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _cmd_import(a: argparse.Namespace) -> int:
    if a.api:
        if a.association_id is None or a.bank_account_id is None:
            print("--api needs --association-id and --bank-account-id", file=sys.stderr)
            return 2
        fields = {"association_id": str(a.association_id), "bank_account_id": str(a.bank_account_id),
                  "dry_run": str(a.dry_run).lower(), "invert_sign": str(a.invert_sign).lower()}
        if a.sheet:
            fields["sheet"] = a.sheet
        body, ctype = _multipart(fields, Path(a.file).name, Path(a.file).read_bytes())
        req = urllib.request.Request(a.api.rstrip("/") + "/bank-imports", data=body, method="POST",
                                     headers={"Content-Type": ctype, "X-Actor-Id": a.actor_id,
                                              "X-Actor-Role": a.actor_role})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                result = json.load(resp)
        except urllib.error.HTTPError as e:
            print(f"The API refused the import ({e.code}): {e.read().decode(errors='replace')}", file=sys.stderr)
            return 1
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    if not a.books:
        print("Give --books FOLDER or --api URL", file=sys.stderr)
        return 2
    summary = LocalBooks(a.books).import_file(a.file, bank_account=a.bank_account, sheet=a.sheet,
                                              dry_run=a.dry_run, invert_sign=a.invert_sign)
    print(summary.format())
    return 1 if summary.problems else 0


def _cmd_uncategorized(a: argparse.Namespace) -> int:
    books = LocalBooks(a.books)
    txs = books.uncategorized()
    for t in txs:
        print(f"{t.date}  {t.amount:>12}  {t.text[:60]}  [{t.fingerprint[:8]}]")
    print(f"{len(txs)} lines without an account. Set 'account' in {books.folder / 'transactions.csv'} "
          "or add a rule to rules.csv and run 'pyabf-books categorize'.", file=sys.stderr)
    return 0


def _cmd_categorize(a: argparse.Namespace) -> int:
    books = LocalBooks(a.books)
    n = books.recategorize()
    print(f"{n} lines got an account; {len(books.uncategorized())} still need one.")
    return 0


def _counts(books: LocalBooks) -> int:
    return len(books.uncategorized())


def _cmd_monthly(a: argparse.Namespace) -> int:
    books = LocalBooks(a.books)
    year, month = (int(x) for x in a.month.split("-"))
    fy = year if month >= a.fiscal_start_month else year - 1
    budget = load_budget(a.budget) if a.budget else books.budget(fy)
    report = monthly_report(books.chart, books.postings(), year, month, budget=budget,
                            fiscal_start_month=a.fiscal_start_month, association=a.name,
                            threshold_pct=a.threshold, uncategorized=_counts(books))
    _write(report, a.output, a.lang)
    return 0


def _cmd_annual(a: argparse.Namespace) -> int:
    books = LocalBooks(a.books)
    start = date(a.year, a.fiscal_start_month, 1)
    end = date(a.year + 1, a.fiscal_start_month, 1) - timedelta(days=1)
    budget = load_budget(a.budget) if a.budget else books.budget(a.year)
    next_budget = load_budget(a.next_budget) if a.next_budget else books.budget(a.year + 1)
    inputs = None
    if a.share_area:
        inputs = KeyFigureInputs(a.share_area, total_area_m2=a.total_area,
                                 residential_let_area_m2=a.residential_let_area,
                                 commercial_let_area_m2=a.commercial_let_area, principle=a.principle,
                                 property_value=a.property_value, gf_reserves=a.reserves,
                                 maintenance_plan=a.maintenance_plan)
    report = annual_report(books.chart, books.postings(), start, end, budget=budget, next_budget=next_budget,
                           key_inputs=inputs, association=a.name, arrears=a.arrears,
                           vat_registered=a.vat_registered, uncategorized=_counts(books),
                           bank_statement_balance=a.bank_balance)
    _write(report, a.output, a.lang)
    return 0


def _cmd_guide(a: argparse.Namespace) -> int:
    try:
        sys.stdout.write(guide(a.topic))
    except KeyError as e:
        print(e.args[0], file=sys.stderr)
        return 2
    return 0


def _cmd_rules(a: argparse.Namespace) -> int:
    sys.stdout.write(guide("rules"))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pyabf-books", description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=guide())
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("init", help="create a books folder")
    s.add_argument("folder")
    s.add_argument("--year", type=int, help="year of the first budget file (default: this year)")
    s.set_defaults(func=_cmd_init)

    def file_opts(s: argparse.ArgumentParser) -> None:
        s.add_argument("file", help=".xlsx, .xlsm or .csv bank export")
        s.add_argument("--sheet", help="Excel sheet name (default: the first with data)")
        s.add_argument("--invert-sign", action="store_true", help="money out is positive in this file")

    s = sub.add_parser("preview", help="show what a file contains; saves nothing")
    file_opts(s)
    s.add_argument("--rows", type=int, default=10, help="transactions to show")
    s.set_defaults(func=_cmd_preview)

    s = sub.add_parser("import", help="import a bank export, skipping lines already imported")
    file_opts(s)
    s.add_argument("--books", help="books folder")
    s.add_argument("--bank-account", default="5300", help="ledger account of the bank account (books folder)")
    s.add_argument("--api", help="database API base URL, e.g. http://localhost:8000")
    s.add_argument("--association-id", type=int)
    s.add_argument("--bank-account-id", type=int, help="oa.bank_account id (API)")
    s.add_argument("--actor-id", default="pyabf-books")
    s.add_argument("--actor-role", default="board")
    s.add_argument("--dry-run", action="store_true", help="report what would happen; change nothing")
    s.set_defaults(func=_cmd_import)

    for name, func, helptext in (("uncategorized", _cmd_uncategorized, "list bank lines without an account"),
                                 ("categorize", _cmd_categorize, "apply rules.csv to lines without an account")):
        s = sub.add_parser(name, help=helptext)
        s.add_argument("--books", required=True)
        s.set_defaults(func=func)

    def report_opts(s: argparse.ArgumentParser) -> None:
        s.add_argument("--books", required=True)
        s.add_argument("--budget", help="budget CSV (default: budget-<year>.csv in the books folder)")
        s.add_argument("--fiscal-start-month", type=int, default=1)
        s.add_argument("--name", default="", help="association name for the heading")
        s.add_argument("--lang", choices=("da", "en"), default="da")
        s.add_argument("-o", "--output", help="output file: .md, .xlsx or .json")

    s = sub.add_parser("monthly", help="monthly spending report")
    report_opts(s)
    s.add_argument("--month", required=True, help="YYYY-MM")
    s.add_argument("--threshold", type=float, default=10.0, help="flag accounts off budget by this %%")
    s.set_defaults(func=_cmd_monthly)

    s = sub.add_parser("annual", help="annual report: results, balance sheet, budget, key figures, tax")
    report_opts(s)
    s.add_argument("--year", type=int, required=True, help="calendar year the fiscal year starts in")
    s.add_argument("--next-budget", help="next year's budget CSV (default: budget-<year+1>.csv)")
    s.add_argument("--share-area", type=float, help="andels-m² (needed for the key figures)")
    s.add_argument("--total-area", type=float, help="total BBR area, m²")
    s.add_argument("--residential-let-area", type=float, default=0.0)
    s.add_argument("--commercial-let-area", type=float, default=0.0)
    s.add_argument("--principle", default="valuarvurdering",
                   choices=("anskaffelsespris", "valuarvurdering", "offentlig_vurdering"))
    s.add_argument("--property-value", type=float, help="property value by the principle (default: book value)")
    s.add_argument("--reserves", type=float, help="reserves set by the general meeting (default: from the books)")
    s.add_argument("--maintenance-plan", action=argparse.BooleanOptionalAction, default=None)
    s.add_argument("--arrears", type=float, help="members' arrears at year end")
    s.add_argument("--bank-balance", type=float, help="combined closing balance on the bank statements")
    s.add_argument("--vat-registered", action="store_true")
    s.set_defaults(func=_cmd_annual)

    s = sub.add_parser("guide", help="how-to guides")
    s.add_argument("topic", nargs="?")
    s.set_defaults(func=_cmd_guide)

    s = sub.add_parser("rules", help="Danish rules that apply, with sources")
    s.set_defaults(func=_cmd_rules)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, FileNotFoundError, KeyError) as e:
        print(f"error: {e.args[0] if e.args else e}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
