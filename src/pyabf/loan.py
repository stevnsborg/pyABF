"""Mortgage loans: annuity loans with interest-only periods, contribution and bond price.

A loan is modelled from "now": ``principal`` is the balance at the start of
the schedule and ``term_years`` / ``interest_only_years`` are the remaining
periods. For an existing loan, pass the outstanding balance and remaining
term.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass
class Loan:
    """A mortgage loan.

    Attributes:
        name: Name of the loan (e.g. ``"Loan 15"``).
        loan_type: Free-text label; does not change the calculation.
        principal: Outstanding balance at the start of the schedule (DKK).
        interest_rate: Annual nominal interest rate (0.015 = 1.5 %).
        contribution_rate: Annual contribution rate (bidragssats), charged
            on the balance with the interest.
        term_years: Remaining term in years (may be fractional).
        interest_only_years: Interest-only years at the start
            (afdragsfrihed); up to ``term_years``.
        payments_per_year: Payment periods per year (4 = quarterly).
        bond_price: Bond price in percent (kurs; 80.0 = 80).

    The ``interest`` column of the schedules includes the contribution.
    """

    name: str
    loan_type: str = "annuity"
    principal: float = 0.0
    interest_rate: float = 0.0
    contribution_rate: float = 0.0
    term_years: float = 25.0
    interest_only_years: float = 0.0
    payments_per_year: int = 4
    bond_price: float = 100.0

    def __post_init__(self) -> None:
        if self.payments_per_year <= 0:
            raise ValueError("payments_per_year must be positive.")
        if self.term_years < 0 or self.interest_only_years < 0:
            raise ValueError("term_years and interest_only_years must be >= 0.")
        if self.interest_only_years > self.term_years:
            raise ValueError("interest_only_years cannot exceed term_years.")

    @property
    def effective_period_rate(self) -> float:
        """(Interest + contribution) per period."""
        return (self.interest_rate + self.contribution_rate) / self.payments_per_year

    @property
    def total_periods(self) -> int:
        return round(self.term_years * self.payments_per_year)

    @property
    def interest_only_periods(self) -> int:
        return round(self.interest_only_years * self.payments_per_year)

    @property
    def amortizing_periods(self) -> int:
        return max(0, self.total_periods - self.interest_only_periods)

    @property
    def market_value(self) -> float:
        """Market value (kursværdi) of the principal at ``bond_price``."""
        return self.principal * self.bond_price / 100

    @property
    def annuity_payment(self) -> float:
        """Fixed payment per period (ydelse) in the amortizing phase.

        Computed on the full principal, which is unchanged during the
        interest-only phase; 0.0 for a loan that never amortizes.
        """
        n, r = self.amortizing_periods, self.effective_period_rate
        if n == 0:
            return 0.0
        if r == 0:
            return self.principal / n
        return self.principal * r / (1 - (1 + r) ** -n)

    def payment_schedule(self) -> pd.DataFrame:
        """Payment schedule, one row per period.

        Interest only in the interest-only phase, then a constant annuity;
        the last period clears any rounding residue.

        Returns:
            DataFrame with the columns ``loan``, ``period``,
            ``opening_balance``, ``interest``, ``principal_payment``,
            ``total_payment``, ``closing_balance``, ``bond_price`` and
            ``market_value``.
        """
        balance, annuity, rate = self.principal, self.annuity_payment, self.effective_period_rate
        rows = []
        for period in range(1, self.total_periods + 1):
            interest = balance * rate
            if period <= self.interest_only_periods:
                repaid = 0.0
            elif period == self.total_periods:
                repaid = balance
            else:
                repaid = min(annuity - interest, balance)
            rows.append((period, balance, interest, repaid, interest + repaid, balance - repaid))
            balance -= repaid
        df = pd.DataFrame(rows, columns=["period", "opening_balance", "interest",
                                         "principal_payment", "total_payment",
                                         "closing_balance"])
        df.insert(0, "loan", self.name)
        df["bond_price"] = self.bond_price
        df["market_value"] = df["closing_balance"] * self.bond_price / 100
        return df

    def annual_schedule(self) -> pd.DataFrame:
        """The payment schedule summed per year (balances at year end).

        Year 1 is periods ``1..payments_per_year``; a fractional last year
        is its own row.

        Returns:
            DataFrame with the columns ``loan``, ``year``, ``interest``,
            ``principal_payment``, ``total_payment``, ``closing_balance``
            and ``market_value``.
        """
        df = self.payment_schedule()
        df["year"] = (df["period"] - 1) // self.payments_per_year + 1
        annual = df.groupby("year", as_index=False).agg(
            interest=("interest", "sum"),
            principal_payment=("principal_payment", "sum"),
            total_payment=("total_payment", "sum"),
            closing_balance=("closing_balance", "last"),
            market_value=("market_value", "last"),
        )
        annual.insert(0, "loan", self.name)
        return annual

    def first_year(self) -> pd.Series:
        """The first year's row of :meth:`annual_schedule` (zeros if none)."""
        annual = self.annual_schedule()
        if annual.empty:
            return pd.Series(0.0, index=annual.columns[2:])
        return annual.iloc[0]

    def balance_after_years(self, years: int) -> float:
        """Outstanding balance after ``years`` whole years (DKK).

        Raises:
            ValueError: If ``years`` is negative or beyond the term.
        """
        if years < 0:
            raise ValueError("years must be >= 0.")
        if years == 0:
            return self.principal
        period = years * self.payments_per_year
        if period > self.total_periods:
            raise ValueError(f"Year {years} is outside the loan term ({self.term_years} years).")
        return float(self.payment_schedule()["closing_balance"].iloc[period - 1])

    def market_value_after_years(self, years: int) -> float:
        """Market value of the balance after ``years`` years (DKK)."""
        return self.balance_after_years(years) * self.bond_price / 100

    def total_interest(self) -> float:
        """Interest (incl. contribution) over the whole term (DKK)."""
        return float(self.payment_schedule()["interest"].sum())

    def total_payments(self) -> float:
        """Interest plus repayments over the whole term (DKK)."""
        return float(self.payment_schedule()["total_payment"].sum())
