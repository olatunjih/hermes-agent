"""
APEX v3 — Tier 0 Foundation Implementation

AI Agent Trader: Self-Improving, Epistemically Honest, Behaviorally Aware Trading Intelligence

This module implements the foundational invariants that all other APEX components depend on.
Nothing in APEX functions correctly without these guarantees.
"""

from .decimal_arithmetic import (
    Decimal,
    ROUND_HALF_UP,
    get_decimal_context,
    to_decimal,
    quantize_price,
    quantize_percentage,
    quantize_monetary,
    NumericalTypeViolation,
)
from .idempotency import (
    IdempotentProcessor,
    IdempotencyKey,
    AlreadyProcessedError,
)
from .time_authority import (
    TimeAuthority,
    ClockDriftError,
    get_time_authority,
)
from .state_management import (
    StrategicMemory,
    StateSnapshot,
    ConcurrencyGuard,
    Position,
    PortfolioState,
)
from .error_taxonomy import (
    APEXError,
    ErrorCategory,
    ErrorSeverity,
    classify_error,
)

__all__ = [
    # Decimal Arithmetic
    "Decimal",
    "ROUND_HALF_UP",
    "get_decimal_context",
    "to_decimal",
    "quantize_price",
    "quantize_percentage",
    "quantize_monetary",
    "NumericalTypeViolation",
    # Idempotency
    "IdempotentProcessor",
    "IdempotencyKey",
    "AlreadyProcessedError",
    # Time Authority
    "TimeAuthority",
    "ClockDriftError",
    "get_time_authority",
    # State Management
    "StrategicMemory",
    "StateSnapshot",
    "ConcurrencyGuard",
    "Position",
    "PortfolioState",
    # Error Taxonomy
    "APEXError",
    "ErrorCategory",
    "ErrorSeverity",
    "classify_error",
]
