"""
style.py — The house style shared by every document.

A :class:`HouseStyle` holds the sender (letterhead and footer details),
the design tokens (colours, font, page size) and the language. Every
document type is rendered through the same base layout with the same
style, so a notice, an agenda and an invoice look like they belong
together.

Keep one style file per association (``style.toml``) and pass it to
every render::

    style = HouseStyle.from_file("design/style.toml")
    Invoice(...).to_pdf("outbox/invoice.pdf", style)
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from .labels import get_labels


@dataclass
class HouseStyle:
    """Sender details and design tokens for all documents.

    Attributes:
        name: The association's name, shown in the letterhead.
        address_lines: Postal address, one line per item.
        cvr: CVR number (shown in the letterhead and on invoices).
        email, phone, website: Contact details for the letterhead.
        bank_reg, bank_account: Bank details printed on invoices.
        logo: Path to a logo image (PNG/SVG) for the HTML/PDF letterhead.
            Relative paths are resolved against the style file's folder.
        tagline: Optional line under the name (e.g. "Andelsboligforening").
        language: ``"da"`` (default) or ``"en"``.
        primary_color: Headings, name and rules.
        accent_color: Table headers and highlights.
        text_color, muted_color: Body text and secondary text.
        font_family: CSS font stack for body text.
        heading_font_family: CSS font stack for headings (defaults to body).
        font_size: Base font size in points.
        page_size: CSS page size (``"A4"``, ``"letter"``).
        margins_mm: Page margin in millimetres.
        signature: Default closing signature ("Bestyrelsen").
        footer_text: Extra text for the footer (e.g. "Ejendomsadministration:
            ..."). The footer always shows name, CVR and page numbers.
        extra_css: Path to a CSS file appended after the base CSS.
        template_dir: Folder with templates (``invoice.md.j2`` ...) that
            override the built-in ones.
        labels: Overrides for single labels (see :mod:`.labels`).
        base_dir: Folder used to resolve relative paths. Set by
            :meth:`from_file`.
    """

    name: str = "Foreningen"
    address_lines: list[str] = field(default_factory=list)
    cvr: str | None = None
    email: str | None = None
    phone: str | None = None
    website: str | None = None
    bank_reg: str | None = None
    bank_account: str | None = None
    logo: str | None = None
    tagline: str | None = None
    language: str = "da"
    primary_color: str = "#1f3a5f"
    accent_color: str = "#c8553d"
    text_color: str = "#222222"
    muted_color: str = "#6b7280"
    font_family: str = "Inter, 'Helvetica Neue', Arial, 'DejaVu Sans', sans-serif"
    heading_font_family: str | None = None
    font_size: float = 10.5
    page_size: str = "A4"
    margins_mm: float = 20
    signature: str | None = None
    footer_text: str | None = None
    extra_css: str | None = None
    template_dir: str | None = None
    labels: dict[str, str] = field(default_factory=dict)
    base_dir: str | None = None

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------

    @classmethod
    def from_dict(cls, data: dict[str, Any], base_dir: str | Path | None = None
                  ) -> "HouseStyle":
        """Build a style from a dict; unknown keys raise ``ValueError``."""
        data = dict(data)
        # Accept a [style] table or a flat file.
        if "style" in data and isinstance(data["style"], dict):
            data = {**data.pop("style"), **data}
        known = {f.name for f in fields(cls)}
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"Unknown style keys: {sorted(unknown)}")
        if isinstance(data.get("address_lines"), str):
            data["address_lines"] = [data["address_lines"]]
        if base_dir is not None:
            data.setdefault("base_dir", str(base_dir))
        return cls(**data)

    @classmethod
    def from_file(cls, path: str | Path) -> "HouseStyle":
        """Load a style from a ``.toml`` or ``.json`` file."""
        path = Path(path)
        data = _load_data_file(path)
        return cls.from_dict(data, base_dir=path.parent)

    @classmethod
    def from_cooperative(cls, coop: Any, **kwargs: Any) -> "HouseStyle":
        """A style with the cooperative's name; other fields from kwargs."""
        return cls(name=coop.name, **kwargs)

    # ------------------------------------------------------------------
    # Helpers used by the renderer
    # ------------------------------------------------------------------

    @property
    def t(self) -> dict[str, str]:
        """The labels for this style's language, with overrides."""
        return get_labels(self.language, self.labels)

    def resolve(self, path: str | None) -> Path | None:
        """Resolve a path from the style file against ``base_dir``."""
        if not path:
            return None
        p = Path(path).expanduser()
        if not p.is_absolute() and self.base_dir:
            p = Path(self.base_dir) / p
        return p

    @property
    def heading_font(self) -> str:
        return self.heading_font_family or self.font_family

    @property
    def contact_line(self) -> str:
        """``email · phone · website`` (whatever is set)."""
        return " · ".join(x for x in (self.email, self.phone, self.website) if x)

    @property
    def footer_line(self) -> str:
        """Name, address, CVR and the extra footer text on one line."""
        parts = [self.name, *self.address_lines]
        if self.cvr:
            parts.append(f"{self.t['cvr']} {self.cvr}")
        if self.footer_text:
            parts.append(self.footer_text)
        return " · ".join(parts)


def _load_data_file(path: Path) -> dict[str, Any]:
    """Read a ``.toml`` or ``.json`` file into a dict."""
    suffix = path.suffix.lower()
    if suffix == ".toml":
        with path.open("rb") as fh:
            return tomllib.load(fh)
    if suffix == ".json":
        return json.loads(path.read_text(encoding="utf-8"))
    raise ValueError(f"Unsupported file type {suffix!r}; use .toml or .json")
