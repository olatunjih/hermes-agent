"""
APEX v3 — AI Agent Trader

Self-Improving, Epistemically Honest, Behaviorally Aware Trading Intelligence

This is the root package for APEX, implementing the Tier 0 Foundation:
- Decimal arithmetic for all monetary values
- Exactly-once processing with idempotency
- Time authority and clock synchronization  
- State management and strategic memory
- Error taxonomy and classification
- Observability (logs, metrics, traces)
- Configuration validation
- Startup/shutdown sequences
- Memory management and process supervision
- Signal handling

Usage:
    from apex.core import (
        Decimal, to_decimal, quantize_price,
        IdempotentProcessor, IdempotencyKey,
        TimeAuthority, initialize_time_authority,
        StrategicMemory, Position,
        APEXError, classify_error,
    )
    
    from apex.observability import (
        setup_logging,
        get_logger,
        MetricsCollector,
        Tracer,
    )
"""

from . import core
from . import config
from . import guards
from . import data
from . import observability

__version__ = "3.0.0"
__all__ = [
    "core",
    "config", 
    "guards",
    "data",
    "observability",
    "__version__",
]
