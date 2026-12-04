"""Render a document's data with pyabf.documents (optional dependency)."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

FORMATS = {"md": "text/markdown; charset=utf-8", "html": "text/html; charset=utf-8",
           "pdf": "application/pdf"}


class RenderingUnavailable(RuntimeError):
    pass


def _pyabf():
    try:
        from pyabf import documents
    except ImportError as exc:
        raise RenderingUnavailable(
            'Rendering needs pyabf with the docs extra: pip install -e "..[docs]" '
            "(from database/), or pyABF[docs] from the repository") from exc
    return documents


def available() -> bool:
    try:
        _pyabf()
    except RenderingUnavailable:
        return False
    return True


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Merge override into base: dicts merge recursively, everything else (lists too) replaces."""
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def validate(kind: str, data: dict[str, Any], style: dict[str, Any]) -> None:
    """Raise ValueError if the data or style does not fit the pyabf document type."""
    docs = _pyabf()
    docs.document_from_dict({"kind": kind, **data})
    docs.HouseStyle.from_dict(style)


def render(kind: str, data: dict[str, Any], style: dict[str, Any], fmt: str = "pdf",
           backend: str = "auto") -> tuple[bytes, str]:
    """Return (content, media type) for the document in format md, html or pdf."""
    if fmt not in FORMATS:
        raise ValueError(f"format must be one of {sorted(FORMATS)}")
    docs = _pyabf()
    document = docs.document_from_dict({"kind": kind, **data})
    house = docs.HouseStyle.from_dict(style)
    markdown = document.to_markdown(house)
    if fmt == "md":
        return markdown.encode("utf-8"), FORMATS[fmt]
    if fmt == "html":
        return docs.markdown_to_html(markdown, house).encode("utf-8"), FORMATS[fmt]
    with tempfile.TemporaryDirectory() as tmp:
        path = docs.markdown_to_pdf(markdown, Path(tmp) / "document.pdf", house, backend=backend)
        return path.read_bytes(), FORMATS[fmt]
