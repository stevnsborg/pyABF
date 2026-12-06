"""Reading bank exports, fingerprints, duplicates and categorisation rules."""

import io
from datetime import date, datetime
from decimal import Decimal

import pytest

from pyabf.bookkeeping import (
    DEFAULT_RULES,
    Categorizer,
    CategoryRule,
    ColumnMap,
    Transaction,
    assign_fingerprints,
    default_categorizer,
    normalize_text,
    parse_amount,
    parse_date,
    read_transactions,
    split_duplicates,
)
from pyabf.bookkeeping.importer import find_header, read_rows

openpyxl = pytest.importorskip("openpyxl")


def xlsx_bytes(rows, title="Ark1", extra_sheet=False):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = title
    for r in rows:
        ws.append(list(r))
    if extra_sheet:
        wb.create_sheet("Tom", 0)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# --- parsing -----------------------------------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("-1.234,56", "-1234.56"), ("1,234.56", "1234.56"), ("1.234", "1234"), ("1,234", "1234"),
    ("12,5", "12.50"), ("kr. 500", "500"), ("500 DKK", "500"), ("(250,00)", "-250"), ("1.234,56-", "-1234.56"),
    ("−100", "-100"), ("1\xa0000,00", "1000"), (12.5, "12.50"), (7, "7"), (Decimal("3.333"), "3.33"),
])
def test_parse_amount(raw, expected):
    assert parse_amount(raw) == Decimal(expected)


@pytest.mark.parametrize("raw", ["", None, "abc", True, "1,2,3.4.5"])
def test_parse_amount_rejects(raw):
    with pytest.raises(ValueError):
        parse_amount(raw)


@pytest.mark.parametrize("raw, expected", [
    ("31-01-2026", date(2026, 1, 31)), ("31.01.26", date(2026, 1, 31)), ("2026-01-31", date(2026, 1, 31)),
    ("31/01/2026", date(2026, 1, 31)), ("2026-01-31T10:00:00", date(2026, 1, 31)), ("20260131", date(2026, 1, 31)),
    (datetime(2026, 1, 31, 12), date(2026, 1, 31)), (date(2026, 1, 31), date(2026, 1, 31)),
    (46053, date(2026, 1, 31)),
])
def test_parse_date(raw, expected):
    assert parse_date(raw) == expected


@pytest.mark.parametrize("raw", ["", None, "31-31-2026", 5, "abc"])
def test_parse_date_rejects(raw):
    with pytest.raises(ValueError):
        parse_date(raw)


def test_normalize_text():
    assert normalize_text("  Betaling  til\tØrsted ") == "BETALING TIL ØRSTED"
    assert normalize_text(None) == ""


# --- fingerprints and duplicates --------------------------------------------------------------------

def tx(d, amount, text, **kw):
    return Transaction(d, Decimal(str(amount)), text, **kw)


def test_identical_lines_on_one_day_are_both_kept():
    a = assign_fingerprints([tx(date(2026, 1, 2), 500, "Boligafgift"), tx(date(2026, 1, 2), 500, "boligafgift ")])
    assert a[0].fingerprint != a[1].fingerprint
    again = assign_fingerprints([tx(date(2026, 1, 2), 500, "Boligafgift"), tx(date(2026, 1, 2), 500, "Boligafgift"),
                                 tx(date(2026, 1, 3), 500, "Boligafgift")])
    check = split_duplicates(again, existing=a)
    assert len(check.duplicates) == 2 and len(check.new) == 1


def test_bank_account_and_external_id_in_fingerprint():
    t = [tx(date(2026, 1, 2), 500, "X")]
    assert assign_fingerprints(t, "5300")[0].fingerprint != assign_fingerprints(t, "5310")[0].fingerprint
    a = assign_fingerprints([tx(date(2026, 1, 2), 500, "X", external_id="abc")])[0]
    b = assign_fingerprints([tx(date(2026, 1, 3), 501, "Y", external_id="abc")])[0]
    assert a.fingerprint == b.fingerprint


def test_duplicates_within_one_batch_and_known_fingerprints():
    t = assign_fingerprints([tx(date(2026, 1, 2), 500, "X")])
    check = split_duplicates(t + t, known_fingerprints=[])
    assert len(check.new) == 1 and len(check.duplicates) == 1
    assert split_duplicates(t, known_fingerprints=[t[0].fingerprint]).duplicates == t
    with pytest.raises(ValueError, match="fingerprints"):
        split_duplicates([tx(date(2026, 1, 2), 500, "X")])


def test_look_alikes():
    old = assign_fingerprints([tx(date(2026, 1, 2), -30000, "Totalkredit termin")])
    new = assign_fingerprints([tx(date(2026, 1, 4), -30000, "TOTALKREDIT TERMINSYDELSE"),
                               tx(date(2026, 1, 9), -30000, "Totalkredit x")])
    check = split_duplicates(new, existing=old)
    assert [(n.date, o.date) for n, o in check.look_alikes] == [(date(2026, 1, 4), date(2026, 1, 2))]
    assert split_duplicates(new, existing=old, look_alike_days=0).look_alikes == []


def test_transaction_properties():
    t = tx(date(2026, 1, 1), -5, "A", counterparty="B")
    assert t.direction == "out" and t.description == "A B"
    assert tx(date(2026, 1, 1), 0, "A").direction == "in"


# --- reading files -------------------------------------------------------------------------------------

def test_read_excel_with_preamble_and_balance():
    data = xlsx_bytes([("Kontoudtog 1234-5678",), (), ("Dato", "Tekst", "Beløb", "Saldo", "Rentedato", "Bilag"),
                       (datetime(2026, 1, 2), "Boligafgift", 4500, 104500, "02-01-2026", 17),
                       ("05-01-2026", "Tryg", "-24.000,00", "80.500,00", "bad", None),
                       (None, None, None, None), (None, "Saldo i alt", None, 80500),
                       ("06-01-2026", "Mangler beløb", None, None),
                       ("07-01-2026", "Skæv saldo", 100, "x")], title="Konto")
    r = read_transactions(data, filename="k.xlsx")
    assert r.sheet == "Konto" and r.header_row == 3
    assert [t.amount for t in r.transactions] == [Decimal("4500.00"), Decimal("-24000.00"), Decimal("100.00")]
    assert r.transactions[0].value_date == date(2026, 1, 2) and r.transactions[1].value_date is None
    assert r.transactions[0].reference == "17" and r.transactions[0].row == 4
    assert [p.row for p in r.problems] == [8, 9]
    assert "beløb" in r.problems[0].message and "balance" in r.problems[1].message
    assert r.date_range == (date(2026, 1, 2), date(2026, 1, 7))
    assert r.total_in == Decimal("4600.00") and r.total_out == Decimal("-24000.00")
    assert r.balance_breaks() == []


def test_read_excel_sheet_selection(tmp_path):
    data = xlsx_bytes([("Dato", "Beløb"), ("01-01-2026", 1)], extra_sheet=True)
    p = tmp_path / "x.xlsx"
    p.write_bytes(data)
    assert read_transactions(p).sheet == "Ark1"                 # first sheet with data
    assert read_transactions(p, sheet="Ark1").transactions[0].amount == 1
    assert read_transactions(p, sheet=1).sheet == "Ark1"
    with pytest.raises(ValueError, match="Sheet"):
        read_transactions(p, sheet="Nope")
    with pytest.raises(ValueError, match="Sheet"):
        read_transactions(p, sheet=5)


def test_balance_breaks_both_orders():
    rows = "Dato;Tekst;Beløb;Saldo\n01-01-2026;a;100;1100\n02-01-2026;b;-50;1050\n03-01-2026;c;10;1070\n"
    r = read_transactions(rows.encode(), filename="a.csv")
    assert [t.text for t in r.balance_breaks()] == ["c"]
    newest_first = "Dato;Tekst;Beløb;Saldo\n03-01-2026;c;10;1060\n02-01-2026;b;-50;1050\n01-01-2026;a;100;1100\n"
    assert read_transactions(newest_first.encode(), filename="a.csv").balance_breaks() == []
    assert read_transactions(b"Dato;Bel\xc3\xb8b\n01-01-2026;1\n", filename="a.csv").balance_breaks() == []


def test_read_csv_in_out_columns_and_encodings(tmp_path):
    text = "Bogføringsdato,Beskrivelse,Indbetaling,Udbetaling,Modtager\n" \
           "2026-01-02,Leje,\"1.000,00\",,Butik ApS\n2026-01-03,El,,\"250,00\",Ørsted\n2026-01-04,Tom,,,\n"
    p = tmp_path / "nordea.csv"
    p.write_bytes(text.encode("cp1252"))
    r = read_transactions(p)
    assert [t.amount for t in r.transactions] == [Decimal("1000.00"), Decimal("-250.00")]
    assert r.transactions[1].counterparty == "Ørsted"
    assert "both in and out are empty" in r.problems[0].message
    tab = "Dato\tTekst\tBeløb\n01-01-2026\tA\t5\n"
    assert read_transactions(tab.encode(), filename="t.tsv").transactions[0].amount == 5
    assert read_transactions(tab.encode("utf-16"), filename="t.txt", encoding="utf-16",
                             delimiter="\t").transactions[0].text == "A"


def test_both_in_and_out_on_one_row():
    r = read_transactions(b"Dato;Ind;Ud\n01-01-2026;100;30\n", filename="x.csv")
    assert r.transactions[0].amount == 70


def test_invert_sign_and_named_columns():
    text = "Bogf. dato;Hvad;Kr;Konto\n01-01-2026;Forsikring;24000;2100\n"
    r = read_transactions(text.encode(), filename="x.csv", invert_sign=True,
                          columns={"date": "Bogf. dato", "amount": "Kr", "text": "Hvad"})
    t = r.transactions[0]
    assert (t.amount, t.text, t.account) == (Decimal("-24000.00"), "Forsikring", "2100")
    with pytest.raises(ValueError, match="Unknown field"):
        read_transactions(text.encode(), filename="x.csv", columns={"when": "Bogf. dato"})
    with pytest.raises(ValueError, match="'Dato\\?'"):
        read_transactions(text.encode(), filename="x.csv", columns={"date": "Dato?"})
    with pytest.raises(ValueError, match="not found"):
        from pyabf.bookkeeping import ColumnMap as CM
        CM.from_names(["a"], {"date": "b"})


def test_named_columns_must_include_date_and_amount():
    with pytest.raises(ValueError, match="date and an amount"):
        find_header([["Foo", "Bar"], ["01-01-2026", "1"]])
    text = "Hvornår;Kr\n01-01-2026;5\n"
    with pytest.raises(ValueError, match="No header"):
        read_transactions(text.encode(), filename="x.csv", columns={"text": "Kr"})
    r = read_transactions(text.encode(), filename="x.csv", columns={"date": "Hvornår", "amount": "Kr"})
    assert r.transactions[0].amount == 5


def test_columns_given_but_incomplete():
    text = "Dato;Beløb;Kr\n01-01-2026;1;2\n"
    r = read_transactions(text.encode(), filename="x.csv", columns={"amount": "Kr"})
    assert r.transactions[0].amount == 2


def test_unsupported_file_type(tmp_path):
    p = tmp_path / "x.pdf"
    p.write_bytes(b"%PDF")
    with pytest.raises(ValueError, match="Unsupported"):
        read_rows(p)


def test_column_map():
    cm = ColumnMap.detect(["Dato", "Dato", "Beløb", "Something"])
    assert cm["date"] == 0 and cm["amount"] == 2 and cm["text"] is None and cm.is_complete
    assert not ColumnMap.detect(["Dato", "Ind"]).is_complete
    assert ColumnMap.detect(["Dato", "Ind", "Ud"]).is_complete


def test_excel_float_reference_and_id_columns():
    data = xlsx_bytes([("Dato", "Beløb", "Bilag", "Id"), ("01-01-2026", 5, 12.0, "tx-1")])
    t = read_transactions(data, filename="x.xlsx").transactions[0]
    assert t.reference == "12" and t.external_id == "tx-1"


# --- rules --------------------------------------------------------------------------------------------

def test_rule_matching():
    rule = CategoryRule("forsikring", "2100", "out", Decimal("100"), Decimal("50000"))
    assert rule.matches(tx(date(2026, 1, 1), -24000, "Tryg Forsikring"))
    assert not rule.matches(tx(date(2026, 1, 1), 24000, "Tryg Forsikring"))
    assert not rule.matches(tx(date(2026, 1, 1), -50, "forsikring"))
    assert not rule.matches(tx(date(2026, 1, 1), -60000, "forsikring"))
    assert rule.matches(tx(date(2026, 1, 1), -200, "x", counterparty="Forsikring A/S"))
    with pytest.raises(ValueError, match="direction"):
        CategoryRule("x", "1", "both")
    with pytest.raises(ValueError, match="Invalid pattern"):
        CategoryRule("(", "1")


def test_categorizer_priority_and_existing_account():
    cat = Categorizer([CategoryRule("a", "2", priority=50), CategoryRule("a", "1", priority=10),
                       CategoryRule("b", "3")])
    out = cat.categorize([tx(date(2026, 1, 1), 1, "a"), tx(date(2026, 1, 1), 1, "c"),
                          tx(date(2026, 1, 1), 1, "b", account="9")])
    assert [t.account for t in out] == ["1", None, "9"]


def test_default_rules():
    cat = default_categorizer()
    cases = {"Totalkredit termin": ("6190", -30000), "Boligafgift 3.tv": ("1000", 4500),
             "Ørsted": ("2200", -900), "Tryg forsikring": ("2100", -24000), "Rente": ("4000", 3),
             "DEAS": ("2300", -5000), "Murer Hansen": ("2500", -9000)}
    for text, (account, amount) in cases.items():
        assert cat.match(tx(date(2026, 1, 1), amount, text)).account == account, text
    assert len(DEFAULT_RULES) > 15


def test_rules_csv_round_trip(tmp_path):
    p = tmp_path / "rules.csv"
    Categorizer([CategoryRule("x", "1", "in", Decimal("1"), Decimal("2"), 5, "n"), CategoryRule("y", "2")]).to_csv(p)
    back = Categorizer.from_csv(p)
    assert [(r.pattern, r.account, r.direction, r.min_amount, r.max_amount, r.priority) for r in back.rules] == [
        ("x", "1", "in", Decimal("1"), Decimal("2"), 5), ("y", "2", None, None, None, 100)]
    bad = tmp_path / "bad.csv"
    bad.write_text("regex,konto\nx,1\n")
    with pytest.raises(ValueError, match="pattern"):
        Categorizer.from_csv(bad)
