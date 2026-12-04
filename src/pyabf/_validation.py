"""Small argument checks shared by the dataclasses (internal)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, get_args


def check_choice(name: str, value: Any, choices: Any) -> None:
    """Raise ``ValueError`` unless ``value`` is one of ``choices``.

    ``choices`` is an iterable or a ``Literal[...]`` type.
    """
    options = get_args(choices) or tuple(choices)
    if value not in options:
        raise ValueError(f"{name} must be one of {options}, got {value!r}.")


def check_range(name: str, value: float, low: float | None = None,
                high: float | None = None) -> None:
    """Raise ``ValueError`` unless ``low <= value <= high`` (bounds optional)."""
    if (low is not None and value < low) or (high is not None and value > high):
        bounds = " and ".join(
            f"{op} {b}" for op, b in ((">=", low), ("<=", high)) if b is not None)
        raise ValueError(f"{name} must be {bounds}, got {value!r}.")


def unique(name: str, values: Iterable[Any]) -> None:
    """Raise ``ValueError`` if ``values`` holds a duplicate."""
    seen: set[Any] = set()
    for v in values:
        if v in seen:
            raise ValueError(f"Duplicate {name}: {v!r}.")
        seen.add(v)
