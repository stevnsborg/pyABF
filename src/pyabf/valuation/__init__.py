"""DCF property valuation (valuarvurdering).

Build a :class:`ValuationAssumptions`, then value it with
:class:`DCFModel`, vary it with :func:`run_sensitivity` and
:func:`run_monte_carlo`, or take inputs from a budget with
:class:`BudgetValuationMapping`::

    result = DCFModel(assumptions).compute()
    print(f"{result.total_value_rounded:,.0f} DKK")
"""

from .assumptions import (
    OPERATING_AMOUNT_FIELDS,
    CapitalReturnAssumptions,
    EconomicAssumptions,
    ImprovementAllowance,
    ModernizationPlan,
    OperatingCostAssumptions,
    PropertyDescription,
    RentAssumptions,
    ValuationAssumptions,
)
from .budget_inputs import BudgetValuationMapping
from .cash_flow import AnnualCashFlow, CashFlowProjection
from .dcf_model import DCFModel, ValuationResult
from .monte_carlo import (
    DEFAULT_N_SAMPLES,
    DEFAULT_PARAMETERS,
    DEFAULT_RATE_ABS_STD,
    DEFAULT_REL_STD,
    MonteCarloResult,
    ParameterDistribution,
    run_monte_carlo,
)
from .report import ValuationReport
from .sensitivity import SensitivityGrid, run_sensitivity

__all__ = [
    "DEFAULT_N_SAMPLES",
    "DEFAULT_PARAMETERS",
    "DEFAULT_RATE_ABS_STD",
    "DEFAULT_REL_STD",
    "OPERATING_AMOUNT_FIELDS",
    "AnnualCashFlow",
    "BudgetValuationMapping",
    "CapitalReturnAssumptions",
    "CashFlowProjection",
    "DCFModel",
    "EconomicAssumptions",
    "ImprovementAllowance",
    "ModernizationPlan",
    "MonteCarloResult",
    "OperatingCostAssumptions",
    "ParameterDistribution",
    "PropertyDescription",
    "RentAssumptions",
    "SensitivityGrid",
    "ValuationAssumptions",
    "ValuationReport",
    "ValuationResult",
    "run_monte_carlo",
    "run_sensitivity",
]
