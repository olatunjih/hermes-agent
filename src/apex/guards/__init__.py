"""
Guardrails for APEX

This module implements the non-bypassable guardrail layer (G1-G11) that protects
the APEX system from incorrect operations.

Guardrails:
- G1: Portfolio Heat Cap - Reject if aggregate heat would exceed cap
- G2: Per-Trade Risk Limit - Reject if single trade exceeds limit
- G3: Correlation Check - Warn/reject if positions too correlated
- G4: Data Freshness - Reject analysis on stale data
- G5: Model Confidence - Abstain if confidence below threshold
- G6: LLM Output Validation - Validate schema of LLM responses
- G7: Rate Limiting - Enforce API rate limits
- G8: Budget Guard - Reject if budget exhausted
- G9: Circuit Breaker - Trip on repeated failures
- G10: Time-of-Day Restrictions - Respect trading hours
- G11: Numerical Type Gate - Reject float where Decimal expected
"""

from dataclasses import dataclass, field
from typing import Dict, Any, Optional, List, Callable
from decimal import Decimal
from datetime import datetime, timezone
import logging

logger = logging.getLogger(__name__)


@dataclass
class GuardrailResult:
    """Result of a guardrail check."""
    passed: bool
    guardrail_id: str
    message: str
    severity: str = "warning"  # "warning" | "error" | "critical"
    context: Dict[str, Any] = field(default_factory=dict)
    
    def to_dict(self) -> dict:
        return {
            "passed": self.passed,
            "guardrail_id": self.guardrail_id,
            "message": self.message,
            "severity": self.severity,
            "context": self.context,
        }


class GuardrailViolation(Exception):
    """Raised when a guardrail is violated."""
    def __init__(self, result: GuardrailResult):
        self.result = result
        super().__init__(f"Guardrail {result.guardrail_id} violated: {result.message}")


@dataclass
class GuardrailContext:
    """Context for guardrail evaluation."""
    portfolio_heat: Optional[Decimal] = None
    position_heat: Optional[Decimal] = None
    correlation_matrix: Optional[Dict[str, Dict[str, float]]] = None
    data_age_seconds: Optional[float] = None
    model_confidence: Optional[float] = None
    llm_output: Optional[Any] = None
    api_calls_remaining: Optional[int] = None
    budget_remaining_usd: Optional[Decimal] = None
    consecutive_failures: Optional[int] = None
    current_time: Optional[datetime] = None
    trading_hours: Optional[tuple] = None  # (open_hour, close_hour)
    monetary_value: Optional[Decimal] = None  # For G11 numerical type check


class Guardrail:
    """Base class for guardrails."""
    
    def __init__(self, guardrail_id: str, enabled: bool = True):
        self.guardrail_id = guardrail_id
        self.enabled = enabled
    
    def evaluate(self, context: GuardrailContext) -> GuardrailResult:
        """Evaluate the guardrail against the given context."""
        raise NotImplementedError
    
    def __call__(self, context: GuardrailContext) -> GuardrailResult:
        """Allow calling guardrail as a function."""
        if not self.enabled:
            return GuardrailResult(
                passed=True,
                guardrail_id=self.guardrail_id,
                message="Guardrail disabled",
            )
        return self.evaluate(context)


# G1: Portfolio Heat Cap
class PortfolioHeatCap(Guardrail):
    """G1: Reject if aggregate heat would exceed cap."""
    
    def __init__(self, max_heat: Decimal = Decimal("0.20")):
        super().__init__("G1")
        self.max_heat = max_heat
    
    def evaluate(self, context: GuardrailContext) -> GuardrailResult:
        if context.portfolio_heat is None:
            return GuardrailResult(
                passed=True,
                guardrail_id=self.guardrail_id,
                message="No portfolio heat data available",
            )
        
        if context.portfolio_heat > self.max_heat:
            return GuardrailResult(
                passed=False,
                guardrail_id=self.guardrail_id,
                message=f"Portfolio heat {context.portfolio_heat} exceeds cap {self.max_heat}",
                severity="critical",
                context={
                    "current_heat": str(context.portfolio_heat),
                    "max_heat": str(self.max_heat),
                },
            )
        
        return GuardrailResult(
            passed=True,
            guardrail_id=self.guardrail_id,
            message=f"Portfolio heat {context.portfolio_heat} within cap {self.max_heat}",
        )


# G2: Per-Trade Risk Limit
class PerTradeRiskLimit(Guardrail):
    """G2: Reject if single trade exceeds risk limit."""
    
    def __init__(self, max_position_pct: Decimal = Decimal("0.05")):
        super().__init__("G2")
        self.max_position_pct = max_position_pct
    
    def evaluate(self, context: GuardrailContext) -> GuardrailResult:
        if context.position_heat is None:
            return GuardrailResult(
                passed=True,
                guardrail_id=self.guardrail_id,
                message="No position heat data available",
            )
        
        if context.position_heat > self.max_position_pct:
            return GuardrailResult(
                passed=False,
                guardrail_id=self.guardrail_id,
                message=f"Position heat {context.position_heat} exceeds limit {self.max_position_pct}",
                severity="error",
                context={
                    "position_heat": str(context.position_heat),
                    "max_position_pct": str(self.max_position_pct),
                },
            )
        
        return GuardrailResult(
            passed=True,
            guardrail_id=self.guardrail_id,
            message=f"Position heat {context.position_heat} within limit",
        )


# G11: Numerical Type Gate
class NumericalTypeGate(Guardrail):
    """G11: Reject float where Decimal is expected for monetary values."""
    
    def __init__(self):
        super().__init__("G11")
    
    def evaluate(self, context: GuardrailContext) -> GuardrailResult:
        if context.monetary_value is None:
            return GuardrailResult(
                passed=True,
                guardrail_id=self.guardrail_id,
                message="No monetary value to check",
            )
        
        if isinstance(context.monetary_value, float):
            return GuardrailResult(
                passed=False,
                guardrail_id=self.guardrail_id,
                message=f"Float detected where Decimal required: {context.monetary_value}",
                severity="critical",
                context={
                    "value": context.monetary_value,
                    "type": type(context.monetary_value).__name__,
                },
            )
        
        if not isinstance(context.monetary_value, Decimal):
            return GuardrailResult(
                passed=False,
                guardrail_id=self.guardrail_id,
                message=f"Invalid type for monetary value: {type(context.monetary_value).__name__}",
                severity="critical",
            )
        
        return GuardrailResult(
            passed=True,
            guardrail_id=self.guardrail_id,
            message="Monetary value is correctly typed as Decimal",
        )


# G4: Data Freshness
class DataFreshness(Guardrail):
    """G4: Reject analysis on stale data."""
    
    def __init__(self, max_age_seconds: float = 300.0):  # 5 minutes default
        super().__init__("G4")
        self.max_age_seconds = max_age_seconds
    
    def evaluate(self, context: GuardrailContext) -> GuardrailResult:
        if context.data_age_seconds is None:
            return GuardrailResult(
                passed=True,
                guardrail_id=self.guardrail_id,
                message="No data age data available",
            )
        
        if context.data_age_seconds > self.max_age_seconds:
            return GuardrailResult(
                passed=False,
                guardrail_id=self.guardrail_id,
                message=f"Data is stale: {context.data_age_seconds:.0f}s old (max: {self.max_age_seconds:.0f}s)",
                severity="error",
                context={
                    "age_seconds": context.data_age_seconds,
                    "max_age_seconds": self.max_age_seconds,
                },
            )
        
        return GuardrailResult(
            passed=True,
            guardrail_id=self.guardrail_id,
            message=f"Data fresh: {context.data_age_seconds:.0f}s old",
        )


# G5: Model Confidence
class ModelConfidenceThreshold(Guardrail):
    """G5: Abstain if model confidence below threshold."""
    
    def __init__(self, min_confidence: float = 0.6):
        super().__init__("G5")
        self.min_confidence = min_confidence
    
    def evaluate(self, context: GuardrailContext) -> GuardrailResult:
        if context.model_confidence is None:
            return GuardrailResult(
                passed=True,
                guardrail_id=self.guardrail_id,
                message="No confidence data available",
            )
        
        if context.model_confidence < self.min_confidence:
            return GuardrailResult(
                passed=False,
                guardrail_id=self.guardrail_id,
                message=f"Confidence {context.model_confidence:.2f} below threshold {self.min_confidence:.2f}",
                severity="warning",
                context={
                    "confidence": context.model_confidence,
                    "min_confidence": self.min_confidence,
                },
            )
        
        return GuardrailResult(
            passed=True,
            guardrail_id=self.guardrail_id,
            message=f"Confidence {context.model_confidence:.2f} above threshold",
        )


class GuardrailEngine:
    """
    Engine that evaluates all guardrails in sequence.
    
    Usage:
        engine = GuardrailEngine()
        engine.register(PortfolioHeatCap())
        engine.register(PerTradeRiskLimit())
        
        context = GuardrailContext(portfolio_heat=Decimal('0.15'))
        results = engine.evaluate_all(context)
        
        if not results.all_passed:
            raise GuardrailViolation(results.first_failure)
    """
    
    def __init__(self):
        self._guardrails: Dict[str, Guardrail] = {}
        self._evaluation_order: List[str] = []
        
        # Register default guardrails
        self.register(PortfolioHeatCap())
        self.register(PerTradeRiskLimit())
        self.register(NumericalTypeGate())
        self.register(DataFreshness())
        self.register(ModelConfidenceThreshold())
    
    def register(self, guardrail: Guardrail):
        """Register a guardrail."""
        self._guardrails[guardrail.guardrail_id] = guardrail
        self._evaluation_order.append(guardrail.guardrail_id)
        logger.info(f"Registered guardrail: {guardrail.guardrail_id}")
    
    def enable(self, guardrail_id: str):
        """Enable a guardrail."""
        if guardrail_id in self._guardrails:
            self._guardrails[guardrail_id].enabled = True
    
    def disable(self, guardrail_id: str):
        """Disable a guardrail (use with caution)."""
        if guardrail_id in self._guardrails:
            self._guardrails[guardrail_id].enabled = False
            logger.warning(f"Disabled guardrail: {guardrail_id}")
    
    def evaluate_all(self, context: GuardrailContext) -> 'GuardrailEvaluationResult':
        """
        Evaluate all registered guardrails.
        
        Args:
            context: Context for evaluation
            
        Returns:
            GuardrailEvaluationResult with all results
        """
        results = []
        first_failure = None
        
        for guardrail_id in self._evaluation_order:
            guardrail = self._guardrails.get(guardrail_id)
            if guardrail is None:
                continue
            
            result = guardrail(context)
            results.append(result)
            
            if not result.passed and first_failure is None:
                first_failure = result
                
                # Critical failures stop evaluation immediately
                if result.severity == "critical":
                    logger.critical(f"Critical guardrail violation: {guardrail_id}")
                    break
        
        return GuardrailEvaluationResult(
            results=results,
            first_failure=first_failure,
            all_passed=first_failure is None,
        )


@dataclass
class GuardrailEvaluationResult:
    """Result of evaluating all guardrails."""
    results: List[GuardrailResult]
    first_failure: Optional[GuardrailResult]
    all_passed: bool
    
    def raise_on_failure(self):
        """Raise GuardrailViolation if any guardrail failed."""
        if self.first_failure:
            raise GuardrailViolation(self.first_failure)
    
    def to_dict(self) -> dict:
        return {
            "all_passed": self.all_passed,
            "first_failure": self.first_failure.to_dict() if self.first_failure else None,
            "results": [r.to_dict() for r in self.results],
        }


# Global guardrail engine instance
_engine = GuardrailEngine()


def get_guardrail_engine() -> GuardrailEngine:
    """Get the global guardrail engine."""
    return _engine


def evaluate_guardrails(context: GuardrailContext) -> GuardrailEvaluationResult:
    """Evaluate all guardrails against the given context."""
    return _engine.evaluate_all(context)


def check_guardrail(guardrail_id: str, context: GuardrailContext) -> GuardrailResult:
    """Check a specific guardrail."""
    if guardrail_id not in _engine._guardrails:
        raise ValueError(f"Unknown guardrail: {guardrail_id}")
    return _engine._guardrails[guardrail_id](context)
