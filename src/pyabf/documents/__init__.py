"""
pyabf.documents — Templated documents in one house style.

Invoices, agendas, minutes, sales notices and general notices/letters are
dataclasses whose fields are the variable contents (unit number, price,
items, ...). They render through Jinja2 Markdown templates and one shared
layout, so every document has the same design:

    Document ──to_markdown()──▶ Markdown ──to_html()──▶ HTML ──to_pdf()──▶ PDF

The design (letterhead, colours, font, language) is a :class:`HouseStyle`,
usually loaded from the association's ``style.toml``.

    >>> from pyabf.documents import HouseStyle, Invoice, LineItem, Party
    >>> style = HouseStyle(name="A/B Example", cvr="12345678")
    >>> inv = Invoice("2026-001", Party("Jens Hansen", unit="12"),
    ...               [LineItem("Ekstra nøgle", 2, 150)], issue_date="2026-12-04")
    >>> "# Faktura 2026-001" in inv.to_markdown(style)
    True

Command line: ``pyabf-doc`` (or ``python -m pyabf.documents``).
Requires the ``docs`` extra (Jinja2, Markdown); PDF export needs
WeasyPrint (``pdf`` extra) or Playwright with Chromium.
"""

from .formatting import format_date, format_money, format_number
from .labels import LABELS, get_labels
from .models import (
    DOCUMENT_TYPES,
    ActionItem,
    Agenda,
    AgendaItem,
    Deduction,
    Document,
    Invoice,
    LineItem,
    Minutes,
    MinutesItem,
    Notice,
    Party,
    SalesNotice,
    document_from_dict,
    load_document,
)
from .render import (
    html_to_pdf,
    markdown_to_html,
    markdown_to_pdf,
    render_markdown,
    render_template,
)
from .style import HouseStyle

__all__ = [
    "HouseStyle",
    "Document",
    "Party",
    "Invoice",
    "LineItem",
    "Agenda",
    "AgendaItem",
    "Minutes",
    "MinutesItem",
    "ActionItem",
    "SalesNotice",
    "Deduction",
    "Notice",
    "DOCUMENT_TYPES",
    "document_from_dict",
    "load_document",
    "render_markdown",
    "render_template",
    "markdown_to_html",
    "markdown_to_pdf",
    "html_to_pdf",
    "format_money",
    "format_number",
    "format_date",
    "LABELS",
    "get_labels",
]
