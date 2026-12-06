"""Categorise bank transactions with simple rules.

A rule is a regular expression on the transaction's text and counterparty,
optionally limited to money in or out and to an amount range. The first
matching rule (lowest ``priority``, then file order) gives the account.
Rules never overwrite an account the transaction already has.

:data:`DEFAULT_RULES` covers payees common to Danish housing
cooperatives and points at :data:`~pyabf.bookkeeping.chart.DEFAULT_CHART`.
Mortgage payments (*terminsydelser*) are sent to the suspense account
6190: a payment is interest, fee (bidrag) and repayment (afdrag), and it
must be split with the lender's statement before it is posted.
"""

from __future__ import annotations

import csv
import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path

from .transactions import Transaction


@dataclass
class CategoryRule:
    """Book transactions matching ``pattern`` to ``account``.

    Attributes:
        pattern: Regular expression, case-insensitive, searched in the text
            and counterparty.
        account: Account number.
        direction: ``"in"``, ``"out"`` or ``None`` (both).
        min_amount, max_amount: Bounds on the absolute amount, inclusive.
        priority: Lower runs first.
        note: Why the rule exists; shown in guidance output.
    """

    pattern: str
    account: str
    direction: str | None = None
    min_amount: Decimal | None = None
    max_amount: Decimal | None = None
    priority: int = 100
    note: str = ""
    _regex: re.Pattern = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.direction not in (None, "in", "out"):
            raise ValueError(f"direction must be 'in', 'out' or None, got {self.direction!r}.")
        try:
            self._regex = re.compile(self.pattern, re.IGNORECASE)
        except re.error as e:
            raise ValueError(f"Invalid pattern {self.pattern!r}: {e}.") from None

    def matches(self, tx: Transaction) -> bool:
        if self.direction is not None and tx.direction != self.direction:
            return False
        size = abs(tx.amount)
        if self.min_amount is not None and size < self.min_amount:
            return False
        if self.max_amount is not None and size > self.max_amount:
            return False
        return self._regex.search(tx.description) is not None


class Categorizer:
    """Applies rules in priority order."""

    def __init__(self, rules: Iterable[CategoryRule] = ()) -> None:
        indexed = list(enumerate(rules))
        self.rules = [r for _, r in sorted(indexed, key=lambda p: (p[1].priority, p[0]))]

    def match(self, tx: Transaction) -> CategoryRule | None:
        """The first rule that matches, or ``None``."""
        return next((r for r in self.rules if r.matches(tx)), None)

    def categorize(self, transactions: Iterable[Transaction]) -> list[Transaction]:
        """Copies of the transactions with ``account`` set where a rule matches.

        Transactions that already have an account keep it.
        """
        out = []
        for tx in transactions:
            rule = None if tx.account else self.match(tx)
            out.append(replace(tx, account=rule.account) if rule else tx)
        return out

    # --- CSV -------------------------------------------------------------------------

    FIELDS = ("pattern", "account", "direction", "min_amount", "max_amount", "priority", "note")

    @classmethod
    def from_csv(cls, path: str | Path) -> Categorizer:
        """Rules from a CSV with the columns of :attr:`FIELDS` (``pattern`` and ``account`` required)."""
        def dec(v: str | None) -> Decimal | None:
            return Decimal(v.replace(",", ".")) if v and v.strip() else None

        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            if not {"pattern", "account"} <= set(reader.fieldnames or ()):
                raise ValueError(f"{path}: the rules file needs the columns 'pattern' and 'account'.")
            return cls(CategoryRule(r["pattern"], r["account"].strip(), (r.get("direction") or "").strip() or None,
                                    dec(r.get("min_amount")), dec(r.get("max_amount")),
                                    int(r.get("priority") or 100), (r.get("note") or "").strip())
                       for r in reader if (r.get("pattern") or "").strip())

    def to_csv(self, path: str | Path) -> None:
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(self.FIELDS)
            for r in self.rules:
                w.writerow([r.pattern, r.account, r.direction or "", r.min_amount or "", r.max_amount or "",
                            r.priority, r.note])


def _r(pattern: str, account: str, direction: str | None = None, priority: int = 100, note: str = "") -> CategoryRule:
    return CategoryRule(pattern, account, direction, priority=priority, note=note)


#: Starting rules for :data:`~pyabf.bookkeeping.chart.DEFAULT_CHART`. Copy
#: them with :meth:`Categorizer.to_csv` and adapt them to your bank's texts.
DEFAULT_RULES: list[CategoryRule] = [
    _r(r"TOTALKREDIT|NYKREDIT|REALKREDIT|BRF ?KREDIT|DLR ?KREDIT|JYSKE REALKREDIT|TERMIN", "6190", "out", 10,
       "Terminsydelse: split into interest (4100), fee (4110) and repayment (6000) from the lender's statement."),
    _r(r"BOLIGAFGIFT|BOLIGYDELSE|FÆLLESUDGIFT|ANDELSHAVER", "1000", "in", 20, "Member charges."),
    _r(r"HUSLEJE|LEJE\b|LEJEINDBETALING", "1100", "in", 30, "Rent from a residential letting (check: commercial?)."),
    _r(r"\bRENTE", "4000", "in", 40, "Interest received."),
    _r(r"\bRENTE", "4130", "out", 40, "Interest paid other than on mortgages."),
    _r(r"EJENDOMSSKAT|GRUNDSKYLD|KOMMUNE", "2000", "out", 50, "Property tax; split out dækningsafgift if any."),
    _r(r"FORSIKRING|TRYG|TOPDANMARK|CODAN|ALM\.? ?BRAND|GJENSIDIGE|IF SKADE|LB FORSIKRING", "2100", "out", 50),
    _r(r"HOFOR|VAND ?(SELSKAB|FORSYNING)|AFLEDNING|SPILDEVAND", "2030", "out", 50),
    _r(r"RENOVATION|AFFALD", "2020", "out", 50),
    _r(r"FJERNVARME|VARMEFORSYNING|NATURGAS|EVIDA", "2210", "out", 50),
    _r(r"ØRSTED|NORLYS|ANDEL ENERGI|EWII|RADIUS|CERIUS|\bEL\b|ELSELSKAB", "2200", "out", 60),
    _r(r"ADMINISTRATION|ADMINISTRATOR|DEAS|CEJ|NEWSEC|QSTAR|ADMINISTRATIONSHONORAR", "2300", "out", 60),
    _r(r"REVISION|REVISOR|BDO|PWC|DELOITTE|EY\b|KPMG|BEIERHOLM|REDMARK", "2310", "out", 60),
    _r(r"\bABF\b|ANDELSBOLIGFORENINGERNES FÆLLESREPRÆSENTATION|KONTINGENT", "2340", "out", 60),
    _r(r"GEBYR|BANKGEBYR|KONTOGEBYR|NEGATIV RENTE", "2330", "out", 70),
    _r(r"VICEVÆRT|EJENDOMSSERVICE|VICEVAERT", "2400", "out", 70),
    _r(r"RENGØRING|RENGORING|RENHOLD", "2410", "out", 70),
    _r(r"SNERYDNING|GARTNER|ANLÆGSGARTNER|HAVE", "2420", "out", 80),
    _r(r"GRUNDEJERNES INVESTERINGSFOND|\bGI\b", "2700", "out", 80),
    _r(r"VVS|BLIK|ELEKTRIKER|MURER|TØMRER|MALER|GLARMESTER|LÅSESMED|KLOAK|TAGDÆKKER|HÅNDVÆRK", "2500", "out", 90,
       "Repair work: move to 2600 if it is restoration/renovation from the maintenance plan."),
]


def default_categorizer() -> Categorizer:
    return Categorizer(DEFAULT_RULES)
