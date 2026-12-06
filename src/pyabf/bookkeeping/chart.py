"""Chart of accounts (kontoplan) for an andelsboligforening.

Every account belongs to a report *group* (``"boligafgift"``,
``"likvider"``, ...). The groups decide where the account lands in the
income statement and balance sheet, which key figures it feeds and how it
is treated for VAT and corporate tax. :data:`DEFAULT_CHART` is a complete
starting point in the usual layout of Danish ABF annual accounts; replace
it with the administrator's chart via :meth:`ChartOfAccounts.from_csv`
when you have one.

Sign convention in the ledger: debit positive. Assets and expenses have
positive balances, income, liabilities and equity negative.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .._validation import check_choice

Kind = Literal["income", "expense", "asset", "liability", "equity"]
Section = Literal["operating_income", "operating_expense", "financial_income", "financial_expense",
                  "fixed_asset", "current_asset", "liquid_asset", "long_term_debt", "short_term_debt",
                  "equity"]
VatCode = Literal["exempt", "standard", "outside"]
TaxClass = Literal["member", "letting", "financial", "common", "none"]


@dataclass(frozen=True)
class Group:
    """A report group: a line in the annual accounts."""

    key: str
    name_da: str
    name_en: str
    section: Section

    def name(self, lang: str = "da") -> str:
        return self.name_da if lang == "da" else self.name_en


#: Report groups in the order they are presented.
GROUPS: dict[str, Group] = {g.key: g for g in [
    Group("boligafgift", "Boligafgift", "Member charges (boligafgift)", "operating_income"),
    Group("leje_bolig", "Lejeindtægter, boliger", "Rent, residential lettings", "operating_income"),
    Group("leje_erhverv", "Lejeindtægter, erhverv", "Rent, commercial lettings", "operating_income"),
    Group("andre_indtaegter", "Andre indtægter", "Other income", "operating_income"),
    Group("ejendomsskatter", "Ejendomsskatter og afgifter", "Property taxes and duties", "operating_expense"),
    Group("forsikringer", "Forsikringer og abonnementer", "Insurance and subscriptions", "operating_expense"),
    Group("forbrug", "Forbrug, fællesarealer", "Utilities, common areas", "operating_expense"),
    Group("administration", "Administration", "Administration", "operating_expense"),
    Group("drift", "Ejendomsdrift og renholdelse", "Caretaking and cleaning", "operating_expense"),
    Group("vedligehold_loebende", "Vedligeholdelse, løbende", "Maintenance, ongoing", "operating_expense"),
    Group("vedligehold_genopretning", "Vedligeholdelse, genopretning og renovering",
          "Maintenance, restoration and renovation", "operating_expense"),
    Group("gi", "Grundejernes Investeringsfond", "Property owners' investment fund (GI)", "operating_expense"),
    Group("afskrivninger", "Afskrivninger", "Depreciation", "operating_expense"),
    Group("renteindtaegter", "Renteindtægter", "Interest income", "financial_income"),
    Group("finansielle_udgifter", "Renter og bidrag, prioritetsgæld", "Mortgage interest and fees",
          "financial_expense"),
    Group("ejendom", "Ejendom", "Property", "fixed_asset"),
    Group("driftsmidler", "Driftsmidler og inventar", "Equipment", "fixed_asset"),
    Group("tilgodehavender", "Tilgodehavender", "Receivables", "current_asset"),
    Group("likvider", "Likvide beholdninger", "Cash at bank", "liquid_asset"),
    Group("prioritetsgaeld", "Prioritetsgæld", "Mortgage debt", "long_term_debt"),
    Group("kortfristet_gaeld", "Kortfristet gæld", "Short-term liabilities", "short_term_debt"),
    Group("andelsindskud", "Andelsindskud", "Members' contributions (andelsindskud)", "equity"),
    Group("reserver", "Reserver", "Reserves", "equity"),
    Group("overfoert_resultat", "Overført resultat", "Retained earnings", "equity"),
]}

_SECTION_KIND: dict[str, str] = {
    "operating_income": "income", "financial_income": "income",
    "operating_expense": "expense", "financial_expense": "expense",
    "fixed_asset": "asset", "current_asset": "asset", "liquid_asset": "asset",
    "long_term_debt": "liability", "short_term_debt": "liability", "equity": "equity",
}


@dataclass(frozen=True)
class Account:
    """One account.

    Attributes:
        number: Account number (``"2100"``).
        name: Name in Danish.
        group: Key of its report group in :data:`GROUPS`.
        vat: ``"exempt"`` (letting of real property, momslovens § 13, stk. 1,
            nr. 8), ``"standard"`` (25 % VAT), ``"outside"`` (no VAT, e.g.
            taxes, interest, balance-sheet accounts).
        tax: How the account counts for corporate tax (see
            :mod:`pyabf.bookkeeping.danish_rules`): ``"member"`` (member
            activity, not taxable), ``"letting"`` (letting to non-members,
            taxable), ``"financial"``, ``"common"`` (shared costs, split by
            area), ``"none"`` (balance sheet).
        name_en: Optional English name.
    """

    number: str
    name: str
    group: str
    vat: VatCode = "outside"
    tax: TaxClass = "common"
    name_en: str = ""

    def __post_init__(self) -> None:
        check_choice("group", self.group, GROUPS)
        check_choice("vat", self.vat, VatCode)
        check_choice("tax", self.tax, TaxClass)

    @property
    def kind(self) -> str:
        """``income``, ``expense``, ``asset``, ``liability`` or ``equity``."""
        return _SECTION_KIND[GROUPS[self.group].section]

    @property
    def section(self) -> str:
        return GROUPS[self.group].section

    def label(self, lang: str = "da") -> str:
        return self.name_en if lang != "da" and self.name_en else self.name


class ChartOfAccounts:
    """Accounts by number. Iterates in account-number order."""

    def __init__(self, accounts: Iterable[Account] = ()) -> None:
        self.accounts: dict[str, Account] = {}
        for a in accounts:
            self.add(a)

    def add(self, account: Account) -> None:
        """Add an account.

        Raises:
            ValueError: If the number is taken.
        """
        if account.number in self.accounts:
            raise ValueError(f"Duplicate account number: {account.number!r}.")
        self.accounts[account.number] = account

    def __iter__(self) -> Iterator[Account]:
        return iter(sorted(self.accounts.values(), key=lambda a: a.number))

    def __len__(self) -> int:
        return len(self.accounts)

    def __contains__(self, number: object) -> bool:
        return number in self.accounts

    def get(self, number: str) -> Account | None:
        return self.accounts.get(number)

    def __getitem__(self, number: str) -> Account:
        try:
            return self.accounts[number]
        except KeyError:
            raise KeyError(f"Account {number!r} is not in the chart of accounts.") from None

    def in_group(self, *groups: str) -> list[Account]:
        return [a for a in self if a.group in groups]

    def in_section(self, *sections: str) -> list[Account]:
        return [a for a in self if a.section in sections]

    def first_in_group(self, group: str) -> Account:
        """The lowest-numbered account of a group.

        Raises:
            KeyError: If the group has no account.
        """
        accounts = self.in_group(group)
        if not accounts:
            raise KeyError(f"The chart of accounts has no account in group {group!r}.")
        return accounts[0]

    # --- CSV -------------------------------------------------------------------------

    FIELDS = ("number", "name", "group", "vat", "tax", "name_en")

    def to_csv(self, path: str | Path) -> None:
        """Write the chart as CSV with the columns of :attr:`FIELDS`."""
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(self.FIELDS)
            for a in self:
                w.writerow([getattr(a, k) for k in self.FIELDS])

    @classmethod
    def from_csv(cls, path: str | Path) -> ChartOfAccounts:
        """Read a chart written by :meth:`to_csv` (``vat``, ``tax``, ``name_en`` optional).

        Raises:
            ValueError: For a missing column, unknown group or duplicate number.
        """
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            missing = {"number", "name", "group"} - set(reader.fieldnames or ())
            if missing:
                raise ValueError(f"{path}: missing column(s) {', '.join(sorted(missing))}.")
            return cls(Account(r["number"].strip(), r["name"].strip(), r["group"].strip(),
                               (r.get("vat") or "outside").strip(), (r.get("tax") or "common").strip(),
                               (r.get("name_en") or "").strip())
                       for r in reader if (r.get("number") or "").strip())


def _a(number: str, name: str, group: str, vat: str = "outside", tax: str = "common",
       name_en: str = "") -> Account:
    return Account(number, name, group, vat, tax, name_en)  # type: ignore[arg-type]


#: A starting chart in the usual layout of ABF annual accounts. Account
#: numbers: 1xxx income, 2xxx operating expenses, 4xxx financial items,
#: 5xxx assets, 6xxx liabilities, 7xxx equity.
DEFAULT_CHART = ChartOfAccounts([
    _a("1000", "Boligafgift", "boligafgift", "exempt", "member", "Member charges"),
    _a("1010", "Aconto varme og vand", "andre_indtaegter", "exempt", "member", "Heating and water on account"),
    _a("1100", "Lejeindtægter, boliger", "leje_bolig", "exempt", "letting", "Rent, residential"),
    _a("1110", "Lejeindtægter, erhverv", "leje_erhverv", "exempt", "letting", "Rent, commercial"),
    _a("1200", "Vaskeri", "andre_indtaegter", "exempt", "member", "Laundry"),
    _a("1210", "Gebyrer (overdragelse, fremleje, rykkere)", "andre_indtaegter", "exempt", "member", "Fees"),
    _a("1220", "Andre indtægter", "andre_indtaegter", "exempt", "common", "Other income"),
    _a("2000", "Grundskyld", "ejendomsskatter", tax="common", name_en="Land tax (grundskyld)"),
    _a("2010", "Dækningsafgift", "ejendomsskatter", tax="letting", name_en="Commercial property duty"),
    _a("2020", "Renovation", "ejendomsskatter", name_en="Waste collection"),
    _a("2030", "Vand og vandafledning", "ejendomsskatter", name_en="Water and sewerage"),
    _a("2100", "Forsikringer", "forsikringer", name_en="Insurance"),
    _a("2110", "Abonnementer og serviceaftaler", "forsikringer", "standard", name_en="Subscriptions and service"),
    _a("2200", "El, fællesarealer", "forbrug", "standard", name_en="Electricity, common areas"),
    _a("2210", "Varme", "forbrug", "standard", name_en="Heating"),
    _a("2300", "Administrationshonorar", "administration", "standard", name_en="Administrator's fee"),
    _a("2310", "Revision", "administration", "standard", name_en="Audit"),
    _a("2320", "Bestyrelse og generalforsamling", "administration", "standard", name_en="Board and meetings"),
    _a("2330", "Bankgebyrer", "administration", name_en="Bank charges"),
    _a("2340", "Kontingenter", "administration", name_en="Memberships"),
    _a("2350", "Kontor, IT og porto", "administration", "standard", name_en="Office, IT and postage"),
    _a("2360", "Advokat og rådgivning", "administration", "standard", name_en="Legal and advisory"),
    _a("2400", "Vicevært og ejendomsservice", "drift", "standard", name_en="Caretaker"),
    _a("2410", "Rengøring", "drift", "standard", name_en="Cleaning"),
    _a("2420", "Gård, have og snerydning", "drift", "standard", name_en="Grounds and snow clearing"),
    _a("2500", "Vedligeholdelse, løbende", "vedligehold_loebende", "standard", name_en="Maintenance, ongoing"),
    _a("2600", "Genopretning og renovering", "vedligehold_genopretning", "standard",
       name_en="Restoration and renovation"),
    _a("2700", "Bidrag til Grundejernes Investeringsfond", "gi", tax="letting", name_en="GI contribution"),
    _a("2800", "Afskrivninger", "afskrivninger", name_en="Depreciation"),
    _a("4000", "Renteindtægter", "renteindtaegter", tax="financial", name_en="Interest income"),
    _a("4100", "Renter, prioritetslån", "finansielle_udgifter", tax="financial", name_en="Mortgage interest"),
    _a("4110", "Bidrag, prioritetslån", "finansielle_udgifter", tax="financial", name_en="Mortgage fee (bidrag)"),
    _a("4120", "Kurstab og låneomkostninger", "finansielle_udgifter", tax="financial",
       name_en="Price loss and loan costs"),
    _a("4130", "Andre renteudgifter", "finansielle_udgifter", tax="financial", name_en="Other interest"),
    _a("5000", "Ejendom, kostpris", "ejendom", tax="none", name_en="Property at cost"),
    _a("5010", "Forbedringer", "ejendom", tax="none", name_en="Improvements"),
    _a("5100", "Driftsmidler og inventar", "driftsmidler", tax="none", name_en="Equipment"),
    _a("5200", "Restancer, andelshavere", "tilgodehavender", tax="none", name_en="Member arrears"),
    _a("5210", "Andre tilgodehavender", "tilgodehavender", tax="none", name_en="Other receivables"),
    _a("5220", "Forudbetalte omkostninger", "tilgodehavender", tax="none", name_en="Prepaid expenses"),
    _a("5300", "Bank, driftskonto", "likvider", tax="none", name_en="Bank, operating account"),
    _a("5310", "Bank, opsparing", "likvider", tax="none", name_en="Bank, savings"),
    _a("5400", "Indestående i Grundejernes Investeringsfond", "tilgodehavender", tax="none",
       name_en="Deposit in GI"),
    _a("6000", "Prioritetslån", "prioritetsgaeld", tax="none", name_en="Mortgage loans"),
    _a("6100", "Skyldige omkostninger", "kortfristet_gaeld", tax="none", name_en="Accrued expenses"),
    _a("6110", "Forudbetalt boligafgift", "kortfristet_gaeld", tax="none", name_en="Charges paid in advance"),
    _a("6120", "Deposita", "kortfristet_gaeld", tax="none", name_en="Deposits"),
    _a("6130", "Skyldig skat og moms", "kortfristet_gaeld", tax="none", name_en="Tax and VAT payable"),
    _a("6190", "Uafklarede posteringer", "kortfristet_gaeld", tax="none", name_en="Suspense account"),
    _a("7000", "Andelsindskud", "andelsindskud", tax="none", name_en="Members' contributions"),
    _a("7100", "Reserve til vedligeholdelse", "reserver", tax="none", name_en="Maintenance reserve"),
    _a("7110", "Reserve for opskrivning af ejendom", "reserver", tax="none", name_en="Revaluation reserve"),
    _a("7120", "Reserve, Grundejernes Investeringsfond (bunden)", "reserver", tax="none",
       name_en="GI reserve (restricted)"),
    _a("7900", "Overført resultat", "overfoert_resultat", tax="none", name_en="Retained earnings"),
])
