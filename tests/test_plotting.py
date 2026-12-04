"""Smoke tests for pyabf.plotting (skipped without matplotlib)."""

import pytest

matplotlib = pytest.importorskip("matplotlib")
matplotlib.use("Agg")

from pyabf import CooperativeUnit, HousingCooperative, Loan  # noqa: E402
from pyabf.plotting import (  # noqa: E402
    andel_areas,
    plot_share_value_cdf,
    plot_share_value_ranges,
)
from tests.test_monte_carlo import _assumptions  # noqa: E402


@pytest.fixture(scope="module")
def coop_and_mc():
    coop = HousingCooperative(
        name="Test",
        units=[CooperativeUnit("A", area=60, rooms=2), CooperativeUnit("B", area=80, rooms=3)],
        loans=[Loan("L", principal=1_000_000, bond_price=90)],
        valuation_assumptions=_assumptions(),
        share_price_buffer=500_000,
    )
    return coop, coop.run_monte_carlo(n_samples=100, seed=0)


def test_andel_areas(coop_and_mc):
    coop, _ = coop_and_mc
    assert andel_areas(coop) == {"A": 60, "B": 80}
    assert andel_areas([62]) == {"62 m²": 62}
    assert andel_areas({"x": 1}) == {"x": 1}


def test_ranges(coop_and_mc):
    coop, mc = coop_and_mc
    ax = plot_share_value_ranges(mc, coop)
    assert len(ax.get_yticks()) == 2
    matplotlib.pyplot.close("all")


def test_cdf(coop_and_mc):
    _, mc = coop_and_mc
    ax = plot_share_value_cdf(mc, [62], threshold=1_000_000)
    assert len(ax.lines) >= 1
    plot_share_value_cdf(mc, [50, 75])
    with pytest.raises(ValueError):
        plot_share_value_cdf(mc, [1, 2, 3, 4, 5])
    matplotlib.pyplot.close("all")


def test_formatting_helpers():
    import numpy as np

    from pyabf.plotting import _money_formatter, _scale_for
    assert _scale_for(np.array([2_500_000.0])) == (1e6, "M")
    assert _scale_for(np.array([2_500.0])) == (1e3, "k")
    assert _scale_for(np.array([25.0])) == (1.0, "")
    assert _scale_for(np.array([])) == (1.0, "")
    assert _money_formatter(1e6, "M")(2_500_000, None) == "2.5M"


def test_titles_existing_axes_and_errors(coop_and_mc):
    _, mc = coop_and_mc
    _, ax = matplotlib.pyplot.subplots()
    assert plot_share_value_ranges(mc, {"A": 60}, ax=ax, title="Ranges", label_median=False) is ax
    assert ax.get_title(loc="left") == "Ranges"
    assert plot_share_value_cdf(mc, [60], title="CDF").get_title(loc="left") == "CDF"
    with pytest.raises(ValueError, match="No andele"):
        plot_share_value_ranges(mc, [])
    with pytest.raises(ValueError, match="No andele"):
        plot_share_value_cdf(mc, [])
    matplotlib.pyplot.close("all")
