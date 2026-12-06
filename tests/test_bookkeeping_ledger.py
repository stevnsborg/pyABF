"""Chart of accounts, the ledger and the books folder."""

from datetime import date
from decimal import Decimal

import pytest

from pyabf.bookkeeping import (
    DEFAULT_CHART,
    Account,
    ChartOfAccounts,
    JournalEntry,
    JournalLine,
    Ledger,
    LocalBooks,
    Transaction,
    assign_fingerprints,
    load_budget,
)

openpyxl = pytest.importorskip("openpyxl")


# --- chart --------------------------------------------------------------------------------------

def test_default_chart():
    assert DEFAULT_CHART["1000"].kind == "income" and DEFAULT_CHART["1000"].section == "operating_income"
    assert DEFAULT_CHART["6000"].kind == "liability" and DEFAULT_CHART["7900"].kind == "equity"
    assert DEFAULT_CHART["2100"].label("en") == "Insurance" and DEFAULT_CHART["2100"].label() == "Forsikringer"
    assert "1000" in DEFAULT_CHART and DEFAULT_CHART.get("9999") is None
    assert [a.number for a in DEFAULT_CHART.in_group("likvider")] == ["5300", "5310"]
    assert all(a.kind == "asset" for a in DEFAULT_CHART.in_section("liquid_asset"))
    with pytest.raises(KeyError, match="9999"):
        DEFAULT_CHART["9999"]


def test_chart_validation_and_csv(tmp_path):
    with pytest.raises(ValueError, match="group"):
        Account("1", "x", "nope")
    with pytest.raises(ValueError, match="vat"):
        Account("1", "x", "drift", vat="zero")  # type: ignore[arg-type]
    chart = ChartOfAccounts([Account("1", "a", "drift")])
    with pytest.raises(ValueError, match="Duplicate"):
        chart.add(Account("1", "b", "drift"))
    with pytest.raises(KeyError, match="likvider"):
        chart.first_in_group("likvider")
    p = tmp_path / "chart.csv"
    DEFAULT_CHART.to_csv(p)
    back = ChartOfAccounts.from_csv(p)
    assert len(back) == len(DEFAULT_CHART) and back["2100"] == DEFAULT_CHART["2100"]
    minimal = tmp_path / "min.csv"
    minimal.write_text("number,name,group\n10,Leje,boligafgift\n,,\n")
    assert ChartOfAccounts.from_csv(minimal)["10"].vat == "outside"
    bad = tmp_path / "bad.csv"
    bad.write_text("nr,name\n")
    with pytest.raises(ValueError, match="missing"):
        ChartOfAccounts.from_csv(bad)


# --- ledger -------------------------------------------------------------------------------------

def test_journal_entry_validation():
    with pytest.raises(ValueError, match="source"):
        JournalEntry(date(2026, 1, 1), "x", [], source="magic")
    with pytest.raises(ValueError, match="two lines"):
        JournalEntry(date(2026, 1, 1), "x", [JournalLine("1", Decimal(0))])
    with pytest.raises(ValueError, match="balance"):
        JournalEntry(date(2026, 1, 1), "x", [JournalLine("1", Decimal(1)), JournalLine("2", Decimal(-2))])
    e = JournalEntry(date(2026, 1, 1), "x", [JournalLine("1", Decimal(5)), JournalLine("2", Decimal(-5))])
    assert e.total_debit == 5


def test_ledger_flow():
    ledger = Ledger(DEFAULT_CHART)
    opening = ledger.open_balances(date(2026, 1, 1), {"5000": 1_000_000, "5300": 50_000, "6000": -600_000})
    assert opening.voucher == "2026-0001" and opening.lines[-1] == JournalLine("7900", Decimal("-450000.00"))
    t = assign_fingerprints([Transaction(date(2026, 1, 2), Decimal(4500), "Boligafgift", account="1000",
                                         reference="F1")])[0]
    e = ledger.post_transaction(t, "5300")
    assert e.text == "Boligafgift (F1)" and e.source == "bank"
    with pytest.raises(ValueError, match="already posted"):
        ledger.post_transaction(t, "5300")
    with pytest.raises(ValueError, match="no account"):
        ledger.post_transaction(Transaction(date(2026, 1, 3), Decimal(-1), "?"), "5300")
    termin = Transaction(date(2026, 3, 30), Decimal(-30000), "Totalkredit")
    ledger.post_transaction(termin, "5300", split=[("4100", 20000), ("4110", 2000), ("6000", 8000)])
    with pytest.raises(KeyError):
        ledger.post(date(2026, 1, 1), "x", [("9999", 1), ("5300", -1)])
    bal = ledger.balances(kinds=("income", "expense"))
    assert bal == {"1000": Decimal("-4500.00"), "4100": Decimal("20000.00"), "4110": Decimal("2000.00")}

    rev = ledger.reverse(e.voucher, date(2026, 1, 31))
    assert rev.reverses == e.voucher and "Tilbageførsel" in rev.text
    with pytest.raises(ValueError, match="already reversed"):
        ledger.reverse(e.voucher, date(2026, 1, 31))
    with pytest.raises(KeyError):
        ledger.reverse("nope", date(2026, 1, 31))
    assert ledger.balances(date(2026, 1, 1), date(2026, 1, 31), kinds=("income",)) == {"1000": Decimal("0.00")}

    closing = ledger.close_year(date(2026, 1, 1), date(2026, 12, 31))
    assert closing.source == "closing"
    assert all(v == 0 for v in ledger.balances(kinds=("income", "expense")).values())
    assert ledger.balances(kinds=("income", "expense"), include_closing=False)["4100"] == 20000
    with pytest.raises(ValueError, match="closed"):
        ledger.post(date(2026, 6, 1), "late", [("2500", 1), ("5300", -1)])
    assert Ledger(DEFAULT_CHART).close_year(date(2026, 1, 1), date(2026, 12, 31)) is None

    df = ledger.postings()
    assert list(df.columns) == ["date", "voucher", "account", "amount", "text", "source"]
    assert df["amount"].sum() == 0
    tb = ledger.trial_balance(end=date(2026, 12, 31))
    assert tb.loc[tb["account"] == "5300", "balance"].item() == 50_000 + 4500 - 30000 - 4500
    assert ledger.open_balances(date(2027, 1, 1), {"5300": 1, "5310": -1}).lines[-1].account == "5310"


# --- books folder -----------------------------------------------------------------------------------

def xlsx(path, rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Dato", "Tekst", "Beløb", "Saldo"])
    for r in rows:
        ws.append(list(r))
    wb.save(path)


def test_local_books(tmp_path):
    with pytest.raises(FileNotFoundError):
        LocalBooks(tmp_path / "none")
    books = LocalBooks.init(tmp_path / "books", 2026)
    assert (books.folder / "budget-2026.csv").exists() and len(books.chart) == len(DEFAULT_CHART)
    assert books.transactions() == [] and len(books.journal()) == 0
    LocalBooks.init(tmp_path / "books")            # keeps existing files

    f = tmp_path / "jan.xlsx"
    xlsx(f, [("02-01-2026", "Boligafgift", 4500, 104500), ("02-01-2026", "Boligafgift", 4500, 109000),
             ("05-01-2026", "Ukendt", -100, 108900), ("xx", "bad", 1, None)])
    dry = books.import_file(f, dry_run=True)
    assert dry.dry_run and len(dry.new) == 3 and books.transactions() == []
    assert "would import" in dry.format()
    s1 = books.import_file(f)
    assert (len(s1.new), len(s1.duplicates), len(s1.problems), s1.categorized) == (3, 0, 1, 2)
    text = s1.format()
    assert "row 5" in text and "1 need one" in text
    s2 = books.import_file(f.read_bytes(), filename="jan-again.xlsx")
    assert (len(s2.new), len(s2.duplicates)) == (0, 3)
    assert s2.file == "jan-again.xlsx"
    with pytest.raises(ValueError, match="likvider"):
        books.import_file(f, bank_account="1000")

    assert [t.text for t in books.uncategorized()] == ["Ukendt"]
    (books.folder / "rules.csv").write_text("pattern,account\nukendt,2330\n", encoding="utf-8")
    assert books.recategorize() == 1 and books.uncategorized() == []
    assert books.recategorize() == 0

    with open(books.folder / "journal.csv", "a", encoding="utf-8") as fh:
        fh.write("2026-01-01,P1,5300,100000,Primo,opening\n2026-01-01,P1,7900,-100000,Primo,opening\n,,,,,\n")
    p = books.postings()
    assert p["amount"].sum() == 0 and set(p["source"]) == {"bank", "opening"}
    assert books.budget(2026) == {} and books.budget(1999) == {}


def test_local_books_errors(tmp_path):
    books = LocalBooks.init(tmp_path / "b", 2026)
    f = tmp_path / "x.csv"
    f.write_text("Dato;Tekst;Beløb;Konto;Saldo\n01-01-2026;A;5;9999;5\n02-01-2026;B;5;;12\n", encoding="utf-8")
    s = books.import_file(f)
    assert s.warnings and s.new[0].account is None
    assert "balance break" in s.format() and "9999" in s.format()

    j = books.folder / "journal.csv"
    j.write_text("date,voucher,account,amount,text\n2026-01-01,V1,5300,10,x\n2026-01-01,V1,7900,-5,x\n")
    with pytest.raises(ValueError, match="sum to 0"):
        books.postings()
    j.write_text("date,voucher,account,amount,text\n2026-01-01,,5300,10,x\n")
    with pytest.raises(ValueError, match="voucher"):
        books.journal()
    j.write_text("date,voucher,account,amount,text\nbad,V,5300,10,x\n")
    with pytest.raises(ValueError, match="line 2"):
        books.journal()
    j.write_text("date,voucher,account,amount,text\n2026-01-01,V,1234,10,x\n2026-01-01,V,5300,-10,x\n")
    with pytest.raises(ValueError, match="1234"):
        books.postings()
    j.unlink()
    assert len(books.postings()) == 0                               # nothing categorised, no journal
    rows = (books.folder / "transactions.csv").read_text().replace(",B,,,", ",B,,,4242", 1)
    (books.folder / "transactions.csv").write_text(rows)
    tx_rows = (books.folder / "transactions.csv").read_text().splitlines()
    tx_rows[1] = tx_rows[1].replace(",,x.csv", ",4242,x.csv") if ",,x.csv" in tx_rows[1] else tx_rows[1]
    (books.folder / "transactions.csv").write_text("\n".join(tx_rows) + "\n")
    with pytest.raises(ValueError, match="4242"):
        books.postings()
    (books.folder / "transactions.csv").unlink()
    (books.folder / "chart.csv").unlink()
    (books.folder / "rules.csv").unlink()
    assert books.transactions() == [] and len(books.chart) == len(DEFAULT_CHART) and books.categorizer.rules


def test_load_budget(tmp_path):
    p = tmp_path / "b.csv"
    p.write_text("account,amount\n1000,-540.000\n2100,60000\n2100,1000\n2200,0\n2300,\n,5\n", encoding="utf-8")
    assert load_budget(p) == {"1000": -540000.0, "2100": 61000.0}
    p.write_text("konto,beløb\n")
    with pytest.raises(ValueError, match="columns"):
        load_budget(p)
