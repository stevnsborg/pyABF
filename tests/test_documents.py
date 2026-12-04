"""Tests for pyabf.documents."""

import doctest
import importlib
import re
from pathlib import Path

import pytest

pytest.importorskip("jinja2")
pytest.importorskip("markdown")

from pyabf import CooperativeUnit, HousingCooperative, Improvement
from pyabf.documents import (
    DOCUMENT_TYPES,
    ActionItem,
    Agenda,
    AgendaItem,
    Deduction,
    HouseStyle,
    Invoice,
    LineItem,
    Minutes,
    MinutesItem,
    Notice,
    Party,
    SalesNotice,
    cli,
    document_from_dict,
    load_document,
    markdown_to_html,
    render_template,
)
from pyabf.documents.render import TEMPLATE_DIR


@pytest.fixture
def style():
    return HouseStyle(name="A/B Test", address_lines=["Vej 1", "2100 Kbh Ø"],
                      cvr="12345678", email="b@test.dk",
                      bank_reg="1234", bank_account="0001234567")


@pytest.mark.parametrize("module", ["formatting", "models", "style"])
def test_doctests(module):
    mod = importlib.import_module(f"pyabf.documents.{module}")
    result = doctest.testmod(mod)
    assert result.failed == 0


def test_package_doctest():
    import pyabf.documents as pkg
    assert doctest.testmod(pkg).failed == 0


class TestInvoice:
    def _invoice(self, **kw):
        args = dict(number="2026-1", recipient=Party("Jens", unit="12"),
                    items=[LineItem("Nøgle", 2, 150, "stk.", vat_rate=0),
                           LineItem("Lokale", 1, 500, vat_rate=0.25)],
                    issue_date="2026-12-04")
        args.update(kw)
        return Invoice(**args)

    def test_totals_with_line_vat(self):
        inv = self._invoice()
        assert inv.subtotal == 800
        assert inv.vat_by_rate == {0.25: 125}
        assert inv.total == 925

    def test_default_vat_rate_is_25_percent(self):
        inv = self._invoice(items=[LineItem("Nøgle", 2, 150), LineItem("Lokale", 1, 500)])
        assert inv.vat_rate == 0.25
        assert inv.vat_total == pytest.approx(200)
        assert inv.total == pytest.approx(1000)

    def test_due_date(self):
        assert str(self._invoice(payment_days=8).due) == "2026-12-12"
        assert str(self._invoice(due_date="2027-01-02").due) == "2027-01-02"

    def test_markdown(self, style):
        md = self._invoice().to_markdown(style)
        assert "# Faktura 2026-1" in md
        assert "| Nøgle | 2 | stk. | 150,00 kr. |" in md
        assert "**Til betaling** | **925,00 kr.**" in md
        assert "Moms 25 %" in md
        assert "reg.nr. 1234, konto 0001234567" in md
        assert "ikke momsregistreret" not in md

    def test_no_vat_note_and_missing_bank_placeholder(self):
        md = self._invoice(items=[LineItem("Nøgle", 1, 100)], vat_rate=0).to_markdown(
            HouseStyle(name="X"))
        assert "ikke momsregistreret" in md
        assert "[[bank details]]" in md

    def test_pipe_in_description_is_escaped(self, style):
        md = self._invoice(items=[LineItem("A | B", 1, 1)]).to_markdown(style)
        assert r"A \| B" in md


class TestAgendaAndMinutes:
    def _agenda(self):
        return Agenda(
            meeting_type="general", date="2027-04-22", start_time="19:00",
            place="Fælleslokalet",
            items=[AgendaItem("Valg af dirigent", duration=5),
                   AgendaItem("Indkomne forslag", kind="decision", duration=30,
                              sub_items=[AgendaItem("Altaner"),
                                         AgendaItem("Husdyr")]),
                   AgendaItem("Eventuelt")])

    def test_numbering_and_times(self):
        rows = self._agenda().numbered_items()
        assert [r["start"] for r in rows] == ["19:00", "19:05", "19:35"]
        assert [s["number"] for s in rows[1]["sub_items"]] == ["2.1", "2.2"]

    def test_agenda_markdown(self, style):
        md = self._agenda().to_markdown(style)
        assert "# Dagsorden: Ordinær generalforsamling" in md
        assert "torsdag den 22. april 2027, 19:00" in md
        assert "### 2. Indkomne forslag" in md
        assert "**2.1** Altaner" in md
        assert md.rstrip().endswith("<!-- footer:end -->")
        assert "Bestyrelsen" in md and "None" not in md

    def test_minutes_from_agenda(self, style):
        m = Minutes.from_agenda(self._agenda(), chair="Ole")
        assert [i.title for i in m.items] == ["Valg af dirigent",
                                              "Indkomne forslag", "Eventuelt"]
        assert m.items[1].sub_items[1].title == "Husdyr"
        m.items[1].sub_items[0].decision = "Forslaget blev vedtaget."
        m.items[1].sub_items[0].votes_for = 30
        m.items[1].sub_items[0].votes_against = 4
        m.items[1].sub_items[0].majority = "2/3"
        m.actions = [ActionItem("Indhent tilbud", "Anna", "2027-05-01"),
                     ActionItem("Opdater husorden")]
        m.signatures = ["Ole, dirigent"]
        md = m.to_markdown(style)
        assert "# Referat: Ordinær generalforsamling" in md
        assert "**Dirigent:** Ole" in md
        assert "### 2.1 Altaner" in md
        assert "*Afstemning: 30 for, 4 imod (2/3)*" in md
        assert "| 1 | Indhent tilbud | Anna | 1. maj 2027 |" in md
        assert "| 2 | Opdater husorden | [[?]] | [[?]] |" in md
        assert "Ole, dirigent: ____" in md

    def test_english(self):
        md = Minutes(items=[MinutesItem("AOB")], date="2027-01-14").to_markdown(
            HouseStyle(language="en"))
        assert "# Minutes: Board meeting" in md
        assert "Thursday 14 January 2027" in md


class TestSalesNotice:
    def test_from_unit(self):
        unit = CooperativeUnit("Vej 1, st. tv.", area=60, rooms=2,
                               improvements=[Improvement("køkken", 2022, 80_000)])
        coop = HousingCooperative("A/B", [unit], owned_rate_per_sqm=600)
        coop.compute_and_update_shares(property_value=3_000_000)
        n = SalesNotice.from_unit(unit, "1", 2026, chattels=2_000)
        assert n.share_value == pytest.approx(3_000_000)
        assert n.improvements == pytest.approx(48_000)   # 80k × (1 - 4/10)
        assert n.total_price == pytest.approx(3_050_000)
        assert n.monthly_charge == pytest.approx(3_000)
        md = n.to_markdown()
        assert "**Samlet pris 3.050.000 kr.**" in md
        assert "| Løsøre | 2.000 kr. |" in md

    def test_from_unit_requires_share_value(self):
        with pytest.raises(ValueError):
            SalesNotice.from_unit(CooperativeUnit("Vej", 50, 2), "1", 2026)

    def test_deductions(self):
        n = document_from_dict({
            "kind": "sales_notice", "unit_number": "4", "address": "Vej 4",
            "share_value": 400_000, "improvements": 20_000,
            "valuation": "vurderingsrapport af 1. marts 2027",
            "deductions": [{"description": "Utæt bruseniche", "amount": 12_000,
                            "reference": "pkt. 3.1"},
                           {"description": "Revnet vask", "amount": 1_500}]})
        assert isinstance(n.deductions[0], Deduction)
        assert n.deduction_total == 13_500
        assert n.total_price == 406_500
        md = n.to_markdown()
        assert "| Fradrag: Utæt bruseniche (pkt. 3.1) | -12.000 kr. |" in md
        assert "**Samlet pris 406.500 kr.**" in md
        assert "Forbedringer, løsøre og fradrag ifølge vurderingsrapport af 1. marts 2027." in md

    def test_missing_price_placeholder_and_hidden_note(self):
        md = SalesNotice("3", "Vej 3", price_note="").to_markdown()
        assert "[[price?]]" in md
        assert "maksimale pris" not in md


class TestNoticeAndTemplates:
    def test_notice_letter(self, style):
        n = Notice("Godkendelse af ombygning", body="Vi har godkendt ...",
                   recipient=Party("Mette", ["Vej 1, 3. th."], unit="9"),
                   facts={"Hvornår": "1. marts"}, signature="Anna Holm")
        md = n.to_markdown(style)
        assert "**Hvornår:** 1. marts" in md
        assert "Lejl. 9" in md
        assert md.count("Anna Holm") == 1

    def test_render_template_extends_base(self, style, tmp_path):
        tpl = tmp_path / "reminder.md.j2"
        tpl.write_text('{% extends "base.md.j2" %}{% block body %}'
                       "# Rykker\n\nDu skylder {{ amount | money }}.\n"
                       "{% endblock %}", encoding="utf-8")
        md = render_template(tpl, {"amount": 1234.5}, style)
        assert "Du skylder 1.234,50 kr." in md
        assert "<!-- letterhead:start -->" in md

    def test_template_dir_overrides_builtin(self, tmp_path):
        (tmp_path / "notice.md.j2").write_text("# Custom {{ title }}\n")
        md = Notice("X").to_markdown(HouseStyle(template_dir=str(tmp_path)))
        assert md == "# Custom X\n"

    def test_every_kind_has_template_and_example(self):
        for kind in DOCUMENT_TYPES:
            assert (TEMPLATE_DIR / f"{kind}.md.j2").is_file()
            assert cli._example_text(kind).startswith("kind =")


class TestHtml:
    def test_letterhead_replaced_and_styled(self, style):
        md = Notice("Hej", body="Tekst").to_markdown(style)
        html = markdown_to_html(md, style)
        assert "<title>Hej</title>" in html
        assert 'class="letterhead"' in html
        assert "letterhead:start" not in html
        assert "--primary: #1f3a5f" in html
        assert '"Side " counter(page) " af " counter(pages)' in html

    def test_hand_edited_markdown(self, style):
        html = markdown_to_html("# Plain\n\nNo markers here.", style)
        assert "<h1>Plain</h1>" in html and "A/B Test" in html


class TestLoading:
    def test_unknown_kind_and_field(self):
        with pytest.raises(ValueError, match="kind"):
            document_from_dict({"kind": "memo"})
        with pytest.raises(ValueError, match="unknown fields"):
            document_from_dict({"kind": "notice", "title": "x", "colour": 1})

    def test_style_unknown_key(self):
        with pytest.raises(ValueError):
            HouseStyle.from_dict({"nmae": "x"})

    def test_strings_become_items(self):
        doc = document_from_dict({"kind": "agenda",
                                  "items": ["Valg af dirigent", {"title": "B"}]})
        assert [i.title for i in doc.items] == ["Valg af dirigent", "B"]

    @pytest.mark.parametrize("kind", sorted(DOCUMENT_TYPES))
    def test_examples_render(self, kind, tmp_path):
        (tmp_path / "style.toml").write_text(cli._example_text("style"))
        data = tmp_path / f"{kind}.toml"
        data.write_text(cli._example_text(kind))
        doc, style = load_document(data)
        assert style is not None and style.name == "A/B Eksempelgården"
        md = doc.to_markdown(style)
        assert "A/B Eksempelgården" in md
        assert not re.search(r"\bNone\b", md)


class TestCli:
    def test_example_and_render(self, tmp_path, capsys):
        assert cli.main(["example", "style", "-o", str(tmp_path / "style.toml")]) == 0
        assert cli.main(["example", "minutes", "-o", str(tmp_path / "m.toml")]) == 0
        assert cli.main(["render", str(tmp_path / "m.toml"), "--html",
                         "-o", str(tmp_path / "out" / "referat")]) == 0
        assert (tmp_path / "out" / "referat.md").is_file()
        assert (tmp_path / "out" / "referat.html").is_file()
        err = capsys.readouterr().err
        assert "[[?]]" in err            # the example has an action without owner

    def test_example_refuses_overwrite(self, tmp_path):
        out = tmp_path / "x.toml"
        out.write_text("keep")
        assert cli.main(["example", "notice", "-o", str(out)]) == 1
        assert out.read_text() == "keep"

    def test_kinds(self, capsys):
        cli.main(["kinds"])
        assert "invoice" in capsys.readouterr().out


def test_pdf_export(style, tmp_path):
    pytest.importorskip("weasyprint")
    inv = Invoice("1", Party("Jens"), [LineItem("Nøgle", 1, 100)],
                  issue_date="2026-12-04")
    files = inv.save(tmp_path / "faktura", style, pdf=True)
    pdf = files["pdf"].read_bytes()
    assert pdf.startswith(b"%PDF")
    assert files["md"].read_text(encoding="utf-8").startswith("<!-- letterhead")
    # a reviewed .md file exports too
    assert cli.main(["pdf", str(files["md"]), "-o", str(tmp_path / "b.pdf")]) == 0
    assert (tmp_path / "b.pdf").read_bytes().startswith(b"%PDF")


class TestRenderEdges:
    def test_cell_filter(self):
        assert render_template("{{ a | cell }}|{{ b | cell }}", {"a": None, "b": "x|y\nz"}) == "|x\\|y<br>z\n"

    def test_template_text_too_long_for_a_path(self):
        text = "{{ style.name }} " + "x" * 5000
        assert render_template(text, {}).startswith("Foreningen x")

    def test_date_filter_passes_text_through(self):
        assert render_template("{{ v | date }} / {{ w | date }}", {"v": "Snarest", "w": "2026-12-04"}) \
            == "Snarest / 4. december 2026\n"

    @pytest.mark.parametrize(("color", "expected"), [("#000", "#808080"), ("navy", "#f3f4f6")])
    def test_tint(self, color, expected):
        from pyabf.documents.render import _tint
        assert _tint(color, 0.5) == expected

    def test_html_title_logo_and_extra_css(self, tmp_path):
        (tmp_path / "extra.css").write_text("p { color: red; }", encoding="utf-8")
        (tmp_path / "logo.png").write_bytes(b"\x89PNG")
        style = HouseStyle(name="A/B Logo", extra_css="extra.css", logo="logo.png", base_dir=str(tmp_path))
        page = markdown_to_html("No heading here.", style)
        assert "<title>A/B Logo</title>" in page
        assert "p { color: red; }" in page
        assert (tmp_path / "logo.png").as_uri() in page

    def test_unknown_backend(self, tmp_path):
        from pyabf.documents import html_to_pdf
        with pytest.raises(ValueError, match="backend"):
            html_to_pdf("<p>x</p>", tmp_path / "x.pdf", backend="word")

    def test_no_backend_available(self, tmp_path, monkeypatch):
        import sys

        from pyabf.documents import html_to_pdf
        monkeypatch.setitem(sys.modules, "weasyprint", None)
        monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
        with pytest.raises(RuntimeError, match="No PDF backend"):
            html_to_pdf("<p>x</p>", tmp_path / "x.pdf")
        with pytest.raises(RuntimeError, match="weasyprint"):
            html_to_pdf("<p>x</p>", tmp_path / "x.pdf", backend="weasyprint")
        with pytest.raises(RuntimeError, match="chromium"):
            html_to_pdf("<p>x</p>", tmp_path / "x.pdf", backend="chromium")

    def test_chromium_backend(self, tmp_path, monkeypatch):
        import sys
        import types

        from pyabf.documents import html_to_pdf
        calls = {}

        class Page:
            def goto(self, uri):
                calls["html"] = Path(uri.removeprefix("file://")).read_text(encoding="utf-8")

            def pdf(self, path, **kw):
                Path(path).write_bytes(b"%PDF-fake")

        class Browser:
            def new_page(self):
                return Page()

            def close(self):
                calls["closed"] = True

        def launch(executable_path):
            calls["exe"] = executable_path
            return Browser()

        class Playwright:
            chromium = types.SimpleNamespace(launch=launch)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        module = types.ModuleType("playwright.sync_api")
        module.sync_playwright = Playwright
        monkeypatch.setitem(sys.modules, "playwright.sync_api", module)
        monkeypatch.setenv("PYABF_CHROMIUM", "/opt/chrome")
        out = html_to_pdf("<p>x</p>", tmp_path / "sub" / "x.pdf", backend="chromium")
        assert out.read_bytes() == b"%PDF-fake"
        assert calls == {"html": "<p>x</p>", "exe": "/opt/chrome", "closed": True}


class TestFormattingEdges:
    def test_empty_values(self):
        from pyabf.documents import format_money
        from pyabf.documents.formatting import format_time, to_date, to_time
        assert format_money(None) == ""
        assert to_date("") is None and to_time(None) is None
        assert format_time(None) == "" and format_time("19:00") == "19:00"

    def test_date_and_time_objects(self):
        import datetime as dt

        from pyabf.documents import format_date
        from pyabf.documents.formatting import format_time, to_date, to_time
        assert to_date(dt.datetime(2026, 12, 4, 10, 0)) == dt.date(2026, 12, 4)
        assert to_time(dt.time(19, 30)) == dt.time(19, 30)
        assert format_time(dt.time(9, 5)) == "09:05"
        assert format_date(None) == ""
        assert format_date("2026-12-04", language="en") == "4 December 2026"


class TestStyleAndLoading:
    def test_style_table_and_single_address_line(self, tmp_path):
        style = HouseStyle.from_dict({"style": {"name": "A/B Tabel"}, "address_lines": "Vej 1"})
        assert style.name == "A/B Tabel" and style.address_lines == ["Vej 1"]
        assert style.resolve("") is None
        assert style.resolve("logo.png") == Path("logo.png")

    def test_from_cooperative(self):
        style = HouseStyle.from_cooperative(HousingCooperative(name="A/B Coop"), language="en")
        assert style.name == "A/B Coop" and style.t["invoice"] == "Invoice"

    def test_json_and_unsupported_files(self, tmp_path):
        (tmp_path / "style.json").write_text('{"name": "A/B Json"}', encoding="utf-8")
        assert HouseStyle.from_file(tmp_path / "style.json").name == "A/B Json"
        (tmp_path / "style.yaml").write_text("name: x", encoding="utf-8")
        with pytest.raises(ValueError, match="Unsupported"):
            HouseStyle.from_file(tmp_path / "style.yaml")

    @pytest.mark.parametrize("style_value", ['"style.toml"', '{ name = "A/B Inline" }'])
    def test_document_with_style(self, tmp_path, style_value):
        (tmp_path / "style.toml").write_text('name = "A/B Inline"\n', encoding="utf-8")
        (tmp_path / "notice.toml").write_text(
            f'kind = "notice"\ntitle = "Vand"\nstyle = {style_value}\n'
            '[recipient]\nname = "Jens"\n', encoding="utf-8")
        doc, style = load_document(tmp_path / "notice.toml")
        assert style.name == "A/B Inline" and doc.recipient == Party("Jens")

    def test_optional_dataclass_field_may_be_none(self):
        assert document_from_dict({"kind": "notice", "title": "x", "recipient": None}).recipient is None

    def test_document_to_html_and_pdf(self, style, tmp_path, monkeypatch):
        from pyabf.documents import render
        notice = Notice("Vandet lukkes", body="I morgen.")
        assert "<h1" in notice.to_html(style)
        written = []
        monkeypatch.setattr(render, "html_to_pdf",
                            lambda html, path, backend, base_url: written.append(Path(path)) or Path(path))
        assert notice.to_pdf(tmp_path / "n.pdf", style) == tmp_path / "n.pdf"
        files = notice.save(tmp_path / "n.md", style, pdf=True)
        assert files == {"md": tmp_path / "n.md", "pdf": tmp_path / "n.pdf"}


class TestCliEdges:
    def test_unknown_example(self, capsys):
        assert cli.main(["example", "nope"]) == 2
        assert "Unknown kind" in capsys.readouterr().err

    def test_example_to_stdout(self, capsys):
        assert cli.main(["example", "notice"]) == 0
        assert 'kind = "notice"' in capsys.readouterr().out

    def test_render_md_output_and_html(self, tmp_path, capsys):
        data = tmp_path / "n.toml"
        data.write_text('kind = "notice"\ntitle = "Vand"\n', encoding="utf-8")
        style = tmp_path / "style.toml"
        style.write_text('name = "A/B Cli"\n', encoding="utf-8")
        out = tmp_path / "out" / "brev.md"
        assert cli.main(["render", str(data), "-o", str(out), "--html", "--style", str(style)]) == 0
        assert "A/B Cli" in (tmp_path / "out" / "brev.html").read_text(encoding="utf-8")
        assert out.exists()

    def test_pdf_with_html_preview(self, tmp_path, monkeypatch, capsys):
        md = tmp_path / "n.md"
        md.write_text("# Hej\n", encoding="utf-8")
        monkeypatch.setattr(cli, "markdown_to_pdf", lambda src, out, style, backend: out)
        assert cli.main(["pdf", str(md), "--html"]) == 0
        assert (tmp_path / "n.html").exists()
        assert capsys.readouterr().out.split() == [str(tmp_path / "n.html"), str(tmp_path / "n.pdf")]

    def test_errors_are_reported(self, tmp_path, capsys):
        assert cli.main(["render", str(tmp_path / "missing.toml")]) == 1
        assert capsys.readouterr().err.startswith("error:")

    def test_module_entry_point(self, monkeypatch, capsys):
        import runpy
        import sys
        monkeypatch.setattr(sys, "argv", ["pyabf-doc", "kinds"])
        with pytest.raises(SystemExit) as exit_info:
            runpy.run_module("pyabf.documents", run_name="__main__")
        assert exit_info.value.code == 0
        assert "invoice" in capsys.readouterr().out
