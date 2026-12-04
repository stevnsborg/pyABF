"""
formatting.py — Number, money and date formatting for documents.

Danish documents use ``.`` as the thousands separator and ``,`` as the
decimal mark (``1.234,50 kr.``); English ones the reverse
(``DKK 1,234.50``).
"""

from __future__ import annotations

import datetime as dt

DANISH_MONTHS = [
    "januar", "februar", "marts", "april", "maj", "juni",
    "juli", "august", "september", "oktober", "november", "december",
]
DANISH_WEEKDAYS = [
    "mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag",
]


def format_number(value: float | int | None, decimals: int = 0,
                  language: str = "da") -> str:
    """Format a number with thousands separators.

    >>> format_number(1234567.891, 2)
    '1.234.567,89'
    >>> format_number(1234567.891, 2, language="en")
    '1,234,567.89'
    >>> format_number(None)
    ''
    """
    if value is None:
        return ""
    text = f"{value:,.{decimals}f}"
    if language == "da":
        text = text.replace(",", "\0").replace(".", ",").replace("\0", ".")
    return text


def format_money(value: float | int | None, decimals: int = 2,
                 language: str = "da", currency: str = "DKK") -> str:
    """Format an amount of money.

    >>> format_money(1234.5)
    '1.234,50 kr.'
    >>> format_money(-80, decimals=0)
    '-80 kr.'
    >>> format_money(1234.5, language="en")
    'DKK 1,234.50'
    """
    if value is None:
        return ""
    number = format_number(value, decimals, language)
    if language == "da" and currency == "DKK":
        return f"{number} kr."
    return f"{currency} {number}"


def to_date(value: dt.date | str | None) -> dt.date | None:
    """Accept a date, a datetime or an ISO string (``2026-12-04``)."""
    if value is None or value == "":
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    return dt.date.fromisoformat(str(value))


def format_date(value: dt.date | str | None, language: str = "da",
                weekday: bool = False) -> str:
    """Format a date in long form.

    >>> format_date("2026-12-04")
    '4. december 2026'
    >>> format_date("2026-12-04", weekday=True)
    'fredag den 4. december 2026'
    >>> format_date("2026-12-04", language="en", weekday=True)
    'Friday 4 December 2026'
    """
    d = to_date(value)
    if d is None:
        return ""
    if language == "da":
        text = f"{d.day}. {DANISH_MONTHS[d.month - 1]} {d.year}"
        if weekday:
            text = f"{DANISH_WEEKDAYS[d.weekday()]} den {text}"
        return text
    text = f"{d.day} {d.strftime('%B')} {d.year}"
    if weekday:
        text = f"{d.strftime('%A')} {text}"
    return text


def format_time(value: dt.time | str | None) -> str:
    """Format a time as ``HH:MM`` (``"19:00"`` passes through)."""
    if value is None or value == "":
        return ""
    if isinstance(value, dt.time):
        return value.strftime("%H:%M")
    return str(value)


def to_time(value: dt.time | str | None) -> dt.time | None:
    """Accept a time or an ``HH:MM`` string."""
    if value is None or value == "":
        return None
    if isinstance(value, dt.time):
        return value
    return dt.time.fromisoformat(str(value))
