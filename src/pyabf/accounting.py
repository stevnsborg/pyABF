"""Annual reports built from numbered notes (noter).

Note layouts differ between administrators, so :data:`DEFAULT_NOTES` is
only a starting point: pass your own ``{note_id: (name, is_expense)}`` to
:meth:`AnnualReport.from_defaults`.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class AccountEntry:
    """A note in the annual report, e.g. "Maintenance".

    Attributes:
        id: Note number (``"01"``).
        name: Name of the note.
        is_expense: Expense (True) or income (False) note.
        items: Line items ``{item_id: amount}`` (positive DKK).
    """

    id: str
    name: str = ""
    is_expense: bool = True
    items: dict[str, float] = field(default_factory=dict)

    @property
    def total(self) -> float:
        return sum(self.items.values())


#: A common 10-note layout, ``{note_id: (name, is_expense)}``.
DEFAULT_NOTES: dict[str, tuple[str, bool]] = {
    "01": ("Revenue", False),
    "02": ("Personnel expenses", True),
    "03": ("Insurance and subscriptions", True),
    "04": ("Taxes and utilities", True),
    "05": ("Cleaning", True),
    "06": ("Maintenance", True),
    "07": ("Restoration", True),
    "08": ("Administration", True),
    "09": ("Depreciation", True),
    "10": ("Financial expenses", True),
}


@dataclass
class AnnualReport:
    """The notes of one fiscal year and the result (income − expenses).

    Income and expense notes both hold positive amounts; ``is_expense``
    decides the side.
    """

    year: int
    notes: list[AccountEntry] = field(default_factory=list)

    @classmethod
    def from_defaults(cls, year: int,
                      notes: dict[str, tuple[str, bool]] | None = None) -> AnnualReport:
        """A report with one empty note per entry of ``notes`` (default :data:`DEFAULT_NOTES`)."""
        layout = DEFAULT_NOTES if notes is None else notes
        return cls(year, [AccountEntry(nid, name, is_expense)
                          for nid, (name, is_expense) in layout.items()])

    def add_note(self, note: AccountEntry) -> None:
        """Add a note.

        Raises:
            ValueError: If a note with the same id exists.
        """
        if self.find_note(note.id) is not None:
            raise ValueError(f"Note '{note.id}' already exists in the report.")
        self.notes.append(note)

    def find_note(self, note_id: str) -> AccountEntry | None:
        return next((n for n in self.notes if n.id == note_id), None)

    @property
    def total_income(self) -> float:
        return sum(n.total for n in self.notes if not n.is_expense)

    @property
    def total_expenses(self) -> float:
        return sum(n.total for n in self.notes if n.is_expense)

    @property
    def result(self) -> float:
        """Income minus expenses."""
        return self.total_income - self.total_expenses
