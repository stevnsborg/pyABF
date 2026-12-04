"""
cli.py — ``pyabf-doc``: render documents from data files.

    pyabf-doc kinds                                   # list document types
    pyabf-doc example invoice -o data/invoice.toml    # starter data file
    pyabf-doc example style -o design/style.toml      # starter house style
    pyabf-doc render data/invoice.toml --pdf          # → invoice.md (+ .pdf)
    pyabf-doc pdf outbox/invoice.md --style design/style.toml

``render`` writes the Markdown next to the data file unless ``-o`` gives
another path (without suffix or ending in ``.md``). Missing values show
as ``[[...]]`` in the output and are listed on stderr.
"""

from __future__ import annotations

import argparse
import re
import sys
from importlib import resources
from pathlib import Path

from .models import DOCUMENT_TYPES, load_document
from .render import PDF_BACKENDS, markdown_to_html, markdown_to_pdf
from .style import HouseStyle

_PLACEHOLDER = re.compile(r"\[\[[^\]]*\]\]")


def _example_text(name: str) -> str:
    return (resources.files("pyabf.documents") / "examples" / f"{name}.toml"
            ).read_text(encoding="utf-8")


def _report_placeholders(md_text: str) -> None:
    found = sorted(set(_PLACEHOLDER.findall(md_text)))
    if found:
        print("Placeholders to fill: " + ", ".join(found), file=sys.stderr)


def _cmd_kinds(args: argparse.Namespace) -> int:
    for kind, cls in DOCUMENT_TYPES.items():
        summary = (cls.__doc__ or "").strip().splitlines()[0]
        print(f"{kind:14} {summary}")
    return 0


def _cmd_example(args: argparse.Namespace) -> int:
    names = [*DOCUMENT_TYPES, "style"]
    if args.kind not in names:
        print(f"Unknown kind {args.kind!r}; choose from {names}", file=sys.stderr)
        return 2
    text = _example_text(args.kind)
    if args.output:
        out = Path(args.output)
        if out.exists() and not args.force:
            print(f"{out} exists; use --force to overwrite", file=sys.stderr)
            return 1
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(out)
    else:
        sys.stdout.write(text)
    return 0


def _style(args: argparse.Namespace, from_data: HouseStyle | None) -> HouseStyle | None:
    if getattr(args, "style", None):
        return HouseStyle.from_file(args.style)
    return from_data


def _cmd_render(args: argparse.Namespace) -> int:
    data_path = Path(args.data)
    document, data_style = load_document(data_path)
    style = _style(args, data_style)
    base = Path(args.output) if args.output else data_path.with_suffix("")
    if base.suffix.lower() == ".md":
        base = base.with_suffix("")
    written = document.save(base, style, pdf=args.pdf, backend=args.backend)
    if args.html:
        html_path = base.with_suffix(".html")
        html_path.write_text(markdown_to_html(written["md"].read_text(
            encoding="utf-8"), style), encoding="utf-8")
        written["html"] = html_path
    for path in written.values():
        print(path)
    _report_placeholders(written["md"].read_text(encoding="utf-8"))
    return 0


def _cmd_pdf(args: argparse.Namespace) -> int:
    md_path = Path(args.markdown)
    style = _style(args, None)
    md_text = md_path.read_text(encoding="utf-8")
    out = Path(args.output) if args.output else md_path.with_suffix(".pdf")
    if args.html:
        html_path = out.with_suffix(".html")
        html_path.write_text(markdown_to_html(md_text, style), encoding="utf-8")
        print(html_path)
    print(markdown_to_pdf(md_path, out, style, backend=args.backend))
    _report_placeholders(md_text)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pyabf-doc",
        description="Render invoices, agendas, minutes, sales notices and "
                    "notices in one house style (Markdown, HTML, PDF).")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("kinds", help="list document types")
    p.set_defaults(func=_cmd_kinds)

    p = sub.add_parser("example", help="print or write a starter data/style file")
    p.add_argument("kind", help="document kind or 'style'")
    p.add_argument("-o", "--output", help="write to this file instead of stdout")
    p.add_argument("--force", action="store_true", help="overwrite")
    p.set_defaults(func=_cmd_example)

    p = sub.add_parser("render", help="render a .toml/.json data file")
    p.add_argument("data", help="data file with a 'kind' key")
    p.add_argument("--style", help="house style file (overrides the data file's)")
    p.add_argument("-o", "--output", help="output path without suffix")
    p.add_argument("--pdf", action="store_true", help="also export PDF")
    p.add_argument("--html", action="store_true", help="also write HTML preview")
    p.add_argument("--backend", choices=PDF_BACKENDS, default="auto")
    p.set_defaults(func=_cmd_render)

    p = sub.add_parser("pdf", help="export a (reviewed) Markdown file to PDF")
    p.add_argument("markdown", help=".md file")
    p.add_argument("--style", help="house style file")
    p.add_argument("-o", "--output", help="PDF path (default: next to the .md)")
    p.add_argument("--html", action="store_true", help="also write HTML preview")
    p.add_argument("--backend", choices=PDF_BACKENDS, default="auto")
    p.set_defaults(func=_cmd_pdf)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, FileNotFoundError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
