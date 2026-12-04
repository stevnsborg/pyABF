"""
render.py — Templates → Markdown → HTML → PDF.

The pipeline is the same for every document type:

1. ``render_markdown``: the document's Jinja2 template
   (``templates/<kind>.md.j2``) is filled in with the document's fields,
   the house style and the labels. The result is plain Markdown with the
   letterhead and footer between ``<!-- letterhead:start/end -->`` and
   ``<!-- footer:start/end -->`` markers.
2. ``markdown_to_html``: the Markdown body is converted to HTML and put
   into the shared layout (``templates/base.html.j2`` + ``base.css``). The
   marked letterhead and footer are replaced by the styled ones, so a
   Markdown file that was edited by hand still prints with the house design.
3. ``markdown_to_pdf``: the HTML is printed to PDF with WeasyPrint, or
   with headless Chromium (Playwright) if WeasyPrint is not available.

Requires the ``docs`` extra: ``pip install "pyABF[docs]"``.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import html as html_lib
import os
import re
import tempfile
from pathlib import Path
from typing import Any

try:
    import jinja2
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        'pyabf.documents needs Jinja2 and Markdown: pip install "pyABF[docs]"'
    ) from exc

from markupsafe import Markup

from .formatting import (format_date, format_money, format_number,
                         format_time)
from .style import HouseStyle

TEMPLATE_DIR = Path(__file__).parent / "templates"

_MARKED_BLOCK = re.compile(
    r"<!--\s*(letterhead|footer):start\s*-->.*?<!--\s*\1:end\s*-->\s*",
    re.S,
)
_H1 = re.compile(r"^#\s+(.+)$", re.M)


# ----------------------------------------------------------------------
# Jinja environment
# ----------------------------------------------------------------------

def _cell(value: Any) -> str:
    """Make a value safe for a Markdown table cell."""
    if value is None:
        return ""
    return str(value).replace("|", r"\|").replace("\n", "<br>")


def _environment(style: HouseStyle) -> jinja2.Environment:
    loaders: list[jinja2.BaseLoader] = []
    override = style.resolve(style.template_dir)
    if override is not None:
        loaders.append(jinja2.FileSystemLoader(str(override)))
    loaders.append(jinja2.FileSystemLoader(str(TEMPLATE_DIR)))
    env = jinja2.Environment(
        loader=jinja2.ChoiceLoader(loaders),
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
        undefined=jinja2.StrictUndefined,
        autoescape=False,
    )
    lang = style.language
    env.filters.update(
        money=lambda v, decimals=2: format_money(v, decimals, lang),
        num=lambda v, decimals=0: format_number(v, decimals, lang),
        date=lambda v, weekday=False: _lenient_date(v, lang, weekday),
        time=format_time,
        pct=lambda v, decimals=0: (format_number(v * 100, decimals, lang) + " %"
                                   if v is not None else ""),
        cell=_cell,
        qty=lambda v: format_number(v, 0 if float(v).is_integer() else 2, lang),
        html=lambda v: html_lib.escape(str(v)),
    )
    env.globals.update(fact_lines=_fact_lines, today=dt.date.today())
    return env


def _lenient_date(value: Any, language: str, weekday: bool) -> str:
    """Format dates and ISO strings; pass other text ("Snarest") through."""
    try:
        return format_date(value, language, weekday)
    except (TypeError, ValueError):
        return str(value)


def _fact_lines(pairs: Any) -> str:
    """``**Label:** value`` lines with hard breaks; empty values skipped."""
    return "  \n".join(f"**{k}:** {v}" for k, v in pairs
                       if v not in (None, "", []))


def _letterhead_lines(style: HouseStyle) -> list[str]:
    t = style.t
    first = f"**{style.name}**"
    if style.tagline:
        first += f" · {style.tagline}"
    second = " · ".join(
        [*style.address_lines] + ([f"{t['cvr']} {style.cvr}"] if style.cvr else []))
    return [line for line in (first, second, style.contact_line) if line]


def _base_context(style: HouseStyle) -> dict[str, Any]:
    return {
        "style": style,
        "t": style.t,
        "letterhead_lines": _letterhead_lines(style),
        "signature": style.signature or style.t["board"],
    }


# ----------------------------------------------------------------------
# Markdown
# ----------------------------------------------------------------------

def render_markdown(document: Any, style: HouseStyle | None = None) -> str:
    """Render a document (see :mod:`.models`) to Markdown."""
    style = style or HouseStyle()
    env = _environment(style)
    template = env.get_template(f"{document.kind}.md.j2")
    ctx = _base_context(style)
    ctx.update({f.name: getattr(document, f.name)
                for f in dataclasses.fields(document)})
    ctx["doc"] = document
    ctx.update(document.context(style))
    ctx["signature"] = (getattr(document, "signature", None)
                        or style.signature or style.t["board"])
    return _tidy(template.render(ctx))


def render_template(template: str | Path, data: dict[str, Any],
                    style: HouseStyle | None = None) -> str:
    """Render a custom Markdown template with the house style.

    ``template`` is a path to a ``.md.j2`` file or the template text. It
    can ``{% extends "base.md.j2" %}`` and fill ``{% block body %}`` to
    get the standard letterhead and footer. ``data`` becomes the template
    variables; ``style``, ``t`` (labels) and the filters ``money``,
    ``num``, ``date``, ``time``, ``pct`` and ``cell`` are always available.
    """
    style = style or HouseStyle()
    env = _environment(style)
    path = Path(template) if not str(template).lstrip().startswith(("{", "#", "<")) \
        and "\n" not in str(template) else None
    if path is not None and path.is_file():
        env.loader = jinja2.ChoiceLoader(
            [jinja2.FileSystemLoader(str(path.parent)), env.loader])
        tpl = env.get_template(path.name)
    else:
        tpl = env.from_string(str(template))
    ctx = _base_context(style)
    ctx.update(data)
    return _tidy(tpl.render(ctx))


def _tidy(text: str) -> str:
    """Collapse runs of blank lines and end with one newline."""
    text = re.sub(r"[ \t]+\n(?=\n)", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n"


# ----------------------------------------------------------------------
# HTML
# ----------------------------------------------------------------------

def _markdown_to_body(md_text: str) -> str:
    try:
        import markdown
    except ImportError as exc:  # pragma: no cover
        raise ImportError('pip install "pyABF[docs]" for Markdown support') from exc
    return markdown.markdown(
        md_text,
        extensions=["tables", "md_in_html", "attr_list", "sane_lists",
                    "smarty"],
        extension_configs={"smarty": {"smart_quotes": False}},
        output_format="html",
    )


def _css_string(text: str) -> str:
    """Quote text for a CSS ``content:`` value."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _tint(color: str, amount: float) -> str:
    """Mix a ``#rrggbb`` colour with white (``amount`` = share of white)."""
    c = color.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", c):
        return "#f3f4f6"
    rgb = [int(c[i:i + 2], 16) for i in (0, 2, 4)]
    mixed = [round(v + (255 - v) * amount) for v in rgb]
    return "#" + "".join(f"{v:02x}" for v in mixed)


def markdown_to_html(md_text: str, style: HouseStyle | None = None,
                     title: str | None = None) -> str:
    """Wrap Markdown in the house layout as a standalone HTML page.

    The letterhead and footer blocks in the Markdown (if any) are dropped
    and replaced by the styled versions from ``style``.
    """
    style = style or HouseStyle()
    body_md = _MARKED_BLOCK.sub("", md_text)
    if title is None:
        m = _H1.search(body_md)
        title = re.sub(r"[*_`]", "", m.group(1)).strip() if m else style.name
    env = _environment(style)
    env.autoescape = True
    css = (TEMPLATE_DIR / "base.css").read_text(encoding="utf-8")
    extra = style.resolve(style.extra_css)
    if extra is not None:
        css += "\n" + extra.read_text(encoding="utf-8")
    logo = style.resolve(style.logo)
    ctx = _base_context(style)
    ctx.update(
        title=title,
        body=Markup(_markdown_to_body(body_md)),
        css=Markup(css),
        logo_uri=logo.resolve().as_uri() if logo is not None else None,
        footer_css=Markup(_css_string(style.footer_line)),
        page_css=Markup(
            _css_string(f"{style.t['page']} ")),
        of_css=Markup(_css_string(f" {style.t['of']} ")),
        primary_tint=_tint(style.primary_color, 0.92),
        accent_tint=_tint(style.accent_color, 0.90),
    )
    return env.get_template("base.html.j2").render(ctx)


# ----------------------------------------------------------------------
# PDF
# ----------------------------------------------------------------------

PDF_BACKENDS = ("auto", "weasyprint", "chromium")


def html_to_pdf(html: str, path: str | Path, backend: str = "auto",
                base_url: str | None = None) -> Path:
    """Print an HTML page to PDF.

    Args:
        html: The page.
        path: Output file.
        backend: ``"weasyprint"``, ``"chromium"`` (Playwright) or
            ``"auto"`` (WeasyPrint, then Chromium). Set the environment
            variable ``PYABF_CHROMIUM`` to use an installed Chrome/Chromium
            binary instead of Playwright's own browser.
        base_url: Base for relative links and images.

    Raises:
        RuntimeError: If no backend is available.
    """
    if backend not in PDF_BACKENDS:
        raise ValueError(f"backend must be one of {PDF_BACKENDS}")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    errors = []

    if backend in ("auto", "weasyprint"):
        try:
            import weasyprint
        except (ImportError, OSError) as exc:   # OSError: missing Pango libs
            errors.append(f"weasyprint: {exc}")
            if backend == "weasyprint":
                raise RuntimeError(errors[-1]) from exc
        else:
            weasyprint.HTML(string=html, base_url=base_url or ".").write_pdf(
                str(path))
            return path

    if backend in ("auto", "chromium"):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            errors.append(f"chromium: {exc}")
            if backend == "chromium":
                raise RuntimeError(errors[-1]) from exc
        else:
            with tempfile.TemporaryDirectory() as tmp:
                page_file = Path(tmp) / "document.html"
                page_file.write_text(html, encoding="utf-8")
                with sync_playwright() as p:
                    exe = os.environ.get("PYABF_CHROMIUM") or None
                    browser = p.chromium.launch(executable_path=exe)
                    page = browser.new_page()
                    page.goto(page_file.as_uri())
                    page.pdf(path=str(path), prefer_css_page_size=True,
                             print_background=True)
                    browser.close()
            return path

    raise RuntimeError(
        "No PDF backend available. Install WeasyPrint "
        '(pip install "pyABF[pdf]") or Playwright with Chromium '
        "(pip install playwright && playwright install chromium). "
        + "; ".join(errors))


def markdown_to_pdf(markdown_or_path: str | Path, pdf_path: str | Path,
                    style: HouseStyle | None = None,
                    backend: str = "auto") -> Path:
    """Export Markdown (text or a ``.md`` file) to PDF in the house style.

    This is the function to use after a rendered Markdown file has been
    reviewed or edited by hand.
    """
    text = str(markdown_or_path)
    base_url = None
    if "\n" not in text and text.endswith(".md") and Path(text).is_file():
        base_url = str(Path(text).resolve().parent)
        text = Path(text).read_text(encoding="utf-8")
    html = markdown_to_html(text, style)
    return html_to_pdf(html, pdf_path, backend=backend, base_url=base_url)
