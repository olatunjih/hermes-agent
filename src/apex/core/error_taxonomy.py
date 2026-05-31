"""
Error Taxonomy and Classification

This module implements the APEX error taxonomy, ensuring every error is classified
before reaching the caller. Raw exceptions never propagate to LLM context or API responses.

Error Categories:
- transient: Network timeouts, temporary failures (retry with exponential backoff)
- permanent: Invalid input, bad requests (no retry, return error to user)
- configuration: Missing keys, invalid config (alert admin, halt component)
- upstream_failure: Vendor down, service unavailable (retry with failover)
- rate_limit: Quota exceeded (throttle + queue, respect Retry-After)
- data_quality: Anomalous prices, bad data (flag + skip with warning)
- resource: OOM, disk full (shed load + alert)
- concurrency: Lock conflicts (retry with jitter)
- numerical_type: Float for money (raise immediately, never coerce)
- llm_provider: LLM failures (failover chain)
- budget_exhausted: Budget limits hit (queue for next period, notify)
"""

from dataclasses import dataclass, field
from typing import Dict, Any, Optional, List
from enum import Enum
from datetime import datetime, timezone
import uuid
import logging

logger = logging.getLogger(__name__)


class ErrorCategory(str, Enum):
    """Standardized error categories."""
    TRANSIENT = "transient"
    PERMANENT = "permanent"
    CONFIGURATION = "configuration"
    UPSTREAM_FAILURE = "upstream_failure"
    RATE_LIMIT = "rate_limit"
    DATA_QUALITY = "data_quality"
    RESOURCE = "resource"
    CONCURRENTCY = "concurrency"
    NUMERICAL_TYPE = "numerical_type"
    LLM_PROVIDER = "llm_provider"
    BUDGET_EXHAUSTED = "budget_exhausted"


class ErrorSeverity(str, Enum):
    """Error severity levels."""
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


@dataclass
class APEXError:
    """
    Standardized error representation for APEX.
    
    Every error in APEX should be wrapped in this structure before
    reaching callers, APIs, or LLM context.
    """
    code: str  # e.g., "DATA_FETCH_TIMEOUT", "SCHEMA_VALIDATION_FAILED"
    category: ErrorCategory
    severity: ErrorSeverity
    retryable: bool
    max_retries: int
    retry_delay_ms: int  # Initial delay; doubles on each retry (capped)
    user_visible: bool
    user_message: str  # Plain English; never exposes internals
    internal_message: str
    recovery_action: str
    trace_id: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    context: Dict[str, Any] = field(default_factory=dict)
    cause: Optional[Exception] = None
    
    def to_api_response(self) -> dict:
        """Convert to standard API error response format."""
        return {
            "status": "error",
            "error": {
                "code": self.code,
                "message": self.user_message,
                "detail": self.context,
                "trace_id": self.trace_id,
                "category": self.category.value,
                "severity": self.severity.value,
                "recovery_action": self.recovery_action if self.user_visible else None,
            },
            "data": None,
        }
    
    def to_dict(self) -> dict:
        """Convert to dictionary for logging/serialization."""
        return {
            "code": self.code,
            "category": self.category.value,
            "severity": self.severity.value,
            "retryable": self.retryable,
            "max_retries": self.max_retries,
            "retry_delay_ms": self.retry_delay_ms,
            "user_visible": self.user_visible,
            "user_message": self.user_message,
            "internal_message": self.internal_message,
            "recovery_action": self.recovery_action,
            "trace_id": self.trace_id,
            "timestamp": self.timestamp.isoformat(),
            "context": self.context,
        }
    
    @classmethod
    def from_exception(
        cls,
        exc: Exception,
        code: str = None,
        category: ErrorCategory = None,
        severity: ErrorSeverity = None,
        default_message: str = "An unexpected error occurred",
    ) -> 'APEXError':
        """
        Create an APEXError from a raw exception.
        
        This is the primary way to convert unhandled exceptions into
        classified APEX errors.
        
        Args:
            exc: The original exception
            code: Error code (inferred from exception type if not provided)
            category: Error category (inferred if not provided)
            severity: Error severity (inferred if not provided)
            default_message: Default user message if inference fails
            
        Returns:
            Classified APEXError
        """
        # Infer category from exception type
        if category is None:
            category = _infer_category(exc)
        
        # Infer severity from category
        if severity is None:
            severity = _infer_severity(category)
        
        # Generate trace ID
        trace_id = str(uuid.uuid4())[:8]
        
        # Create user-friendly message
        user_message = _get_user_message(exc, default_message)
        
        return cls(
            code=code or _infer_code(exc),
            category=category,
            severity=severity,
            retryable=_is_retryable(category),
            max_retries=_get_max_retries(category),
            retry_delay_ms=_get_initial_delay(category),
            user_visible=_is_user_visible(category),
            user_message=user_message,
            internal_message=str(exc),
            recovery_action=_get_recovery_action(category),
            trace_id=trace_id,
            cause=exc,
        )


# Category inference mapping
_EXCEPTION_TO_CATEGORY = {
    # Transient errors
    TimeoutError: ErrorCategory.TRANSIENT,
    ConnectionError: ErrorCategory.TRANSIENT,
    # Resource errors
    MemoryError: ErrorCategory.RESOURCE,
    OSError: ErrorCategory.RESOURCE,
    # Numerical type errors
    TypeError: ErrorCategory.NUMERICAL_TYPE,  # Will be refined by context
}


def _infer_category(exc: Exception) -> ErrorCategory:
    """Infer error category from exception type."""
    exc_type = type(exc)
    
    # Direct mappings
    if exc_type in _EXCEPTION_TO_CATEGORY:
        return _EXCEPTION_TO_CATEGORY[exc_type]
    
    # Check inheritance
    for base_type, category in _EXCEPTION_TO_CATEGORY.items():
        if issubclass(exc_type, base_type):
            return category
    
    # Default to permanent for unknown errors
    return ErrorCategory.PERMANENT


def _infer_severity(category: ErrorCategory) -> ErrorSeverity:
    """Infer severity from category."""
    severity_map = {
        ErrorCategory.TRANSIENT: ErrorSeverity.LOW,
        ErrorCategory.PERMANENT: ErrorSeverity.MEDIUM,
        ErrorCategory.CONFIGURATION: ErrorSeverity.HIGH,
        ErrorCategory.UPSTREAM_FAILURE: ErrorSeverity.HIGH,
        ErrorCategory.RATE_LIMIT: ErrorSeverity.MEDIUM,
        ErrorCategory.DATA_QUALITY: ErrorSeverity.MEDIUM,
        ErrorCategory.RESOURCE: ErrorSeverity.CRITICAL,
        ErrorCategory.CONCURRENTCY: ErrorSeverity.MEDIUM,
        ErrorCategory.NUMERICAL_TYPE: ErrorSeverity.HIGH,
        ErrorCategory.LLM_PROVIDER: ErrorSeverity.HIGH,
        ErrorCategory.BUDGET_EXHAUSTED: ErrorSeverity.MEDIUM,
    }
    return severity_map.get(category, ErrorSeverity.MEDIUM)


def _infer_code(exc: Exception) -> str:
    """Infer error code from exception."""
    exc_type = type(exc).__name__
    # Convert exception name to error code format
    # e.g., "ConnectionError" → "CONNECTION_ERROR"
    import re
    code = re.sub(r'(?<!^)(?=[A-Z])', '_', exc_type).upper()
    return f"{code}_ERROR"


def _get_user_message(exc: Exception, default: str) -> str:
    """Get a user-friendly error message."""
    # Don't expose internal details to users
    category = _infer_category(exc)
    
    user_messages = {
        ErrorCategory.TRANSIENT: "The request timed out. Please try again.",
        ErrorCategory.PERMANENT: "The request could not be processed. Please check your input.",
        ErrorCategory.CONFIGURATION: "A configuration error occurred. Please contact support.",
        ErrorCategory.UPSTREAM_FAILURE: "A service is temporarily unavailable. Please try again.",
        ErrorCategory.RATE_LIMIT: "Rate limit exceeded. Please wait before retrying.",
        ErrorCategory.DATA_QUALITY: "Invalid data received. Skipping this item.",
        ErrorCategory.RESOURCE: "System resources exhausted. Please try again later.",
        ErrorCategory.CONCURRENTCY: "Temporary conflict. Please retry.",
        ErrorCategory.NUMERICAL_TYPE: "Invalid numeric format. Please check your input.",
        ErrorCategory.LLM_PROVIDER: "AI service temporarily unavailable. Retrying...",
        ErrorCategory.BUDGET_EXHAUSTED: "Budget limit reached. Request queued for next period.",
    }
    
    return user_messages.get(category, default)


def _is_retryable(category: ErrorCategory) -> bool:
    """Determine if an error category is retryable."""
    retryable_categories = {
        ErrorCategory.TRANSIENT,
        ErrorCategory.UPSTREAM_FAILURE,
        ErrorCategory.RATE_LIMIT,
        ErrorCategory.CONCURRENTCY,
        ErrorCategory.LLM_PROVIDER,
    }
    return category in retryable_categories


def _get_max_retries(category: ErrorCategory) -> int:
    """Get maximum retries for an error category."""
    retry_limits = {
        ErrorCategory.TRANSIENT: 3,
        ErrorCategory.UPSTREAM_FAILURE: 5,
        ErrorCategory.RATE_LIMIT: 10,
        ErrorCategory.CONCURRENTCY: 3,
        ErrorCategory.LLM_PROVIDER: 3,
    }
    return retry_limits.get(category, 0)


def _get_initial_delay(category: ErrorCategory) -> int:
    """Get initial retry delay in milliseconds."""
    delays = {
        ErrorCategory.TRANSIENT: 100,
        ErrorCategory.UPSTREAM_FAILURE: 500,
        ErrorCategory.RATE_LIMIT: 1000,
        ErrorCategory.CONCURRENTCY: 50,
        ErrorCategory.LLM_PROVIDER: 200,
    }
    return delays.get(category, 100)


def _is_user_visible(category: ErrorCategory) -> bool:
    """Determine if error should be shown to users."""
    hidden_categories = {
        ErrorCategory.CONFIGURATION,
        ErrorCategory.RESOURCE,
    }
    return category not in hidden_categories


def _get_recovery_action(category: ErrorCategory) -> str:
    """Get recommended recovery action for an error category."""
    actions = {
        ErrorCategory.TRANSIENT: "Retry the request",
        ErrorCategory.PERMANENT: "Review and correct your input",
        ErrorCategory.CONFIGURATION: "Contact system administrator",
        ErrorCategory.UPSTREAM_FAILURE: "Wait for service recovery",
        ErrorCategory.RATE_LIMIT: "Reduce request frequency",
        ErrorCategory.DATA_QUALITY: "Verify data source integrity",
        ErrorCategory.RESOURCE: "Free up system resources",
        ErrorCategory.CONCURRENTCY: "Retry after a brief delay",
        ErrorCategory.NUMERICAL_TYPE: "Use correct numeric format",
        ErrorCategory.LLM_PROVIDER: "Automatic failover in progress",
        ErrorCategory.BUDGET_EXHAUSTED: "Wait for budget reset",
    }
    return actions.get(category, "Contact support if issue persists")


# Error classification registry
_error_classifiers: List[callable] = []


def register_classifier(classifier_fn: callable):
    """
    Register a custom error classifier function.
    
    Classifier functions take an exception and return (category, severity) tuple.
    They are called before default inference logic.
    
    Args:
        classifier_fn: Function(Exception) -> (ErrorCategory, ErrorSeverity)
    """
    _error_classifiers.append(classifier_fn)


def classify_error(
    exc: Exception,
    code: str = None,
    context: Dict[str, Any] = None,
) -> APEXError:
    """
    Classify an exception into a standardized APEXError.
    
    This is the main entry point for error classification. It runs registered
    classifiers first, then falls back to default inference.
    
    Args:
        exc: The exception to classify
        code: Override error code (optional)
        context: Additional context to include (optional)
        
    Returns:
        Classified APEXError
    """
    # Try custom classifiers first
    for classifier in _error_classifiers:
        try:
            result = classifier(exc)
            if result is not None:
                category, severity = result
                apex_error = APEXError.from_exception(
                    exc, code=code, category=category, severity=severity
                )
                if context:
                    apex_error.context.update(context)
                return apex_error
        except Exception as e:
            logger.warning(f"Classifier failed: {e}")
    
    # Fall back to default classification
    apex_error = APEXError.from_exception(exc, code=code)
    if context:
        apex_error.context.update(context)
    
    return apex_error


# Predefined error constructors for common scenarios

def transient_error(message: str, trace_id: str = None) -> APEXError:
    """Create a transient error."""
    return APEXError(
        code="TRANSIENT_ERROR",
        category=ErrorCategory.TRANSIENT,
        severity=ErrorSeverity.LOW,
        retryable=True,
        max_retries=3,
        retry_delay_ms=100,
        user_visible=True,
        user_message="The request timed out. Please try again.",
        internal_message=message,
        recovery_action="Retry the request",
        trace_id=trace_id or str(uuid.uuid4())[:8],
    )


def configuration_error(message: str, trace_id: str = None) -> APEXError:
    """Create a configuration error."""
    return APEXError(
        code="CONFIGURATION_ERROR",
        category=ErrorCategory.CONFIGURATION,
        severity=ErrorSeverity.HIGH,
        retryable=False,
        max_retries=0,
        retry_delay_ms=0,
        user_visible=False,
        user_message="A configuration error occurred. Please contact support.",
        internal_message=message,
        recovery_action="Contact system administrator",
        trace_id=trace_id or str(uuid.uuid4())[:8],
    )


def numerical_type_error(field_name: str, actual_value) -> APEXError:
    """Create a numerical type violation error."""
    return APEXError(
        code="NUMERICAL_TYPE_VIOLATION",
        category=ErrorCategory.NUMERICAL_TYPE,
        severity=ErrorSeverity.HIGH,
        retryable=False,
        max_retries=0,
        retry_delay_ms=0,
        user_visible=True,
        user_message=f"Invalid numeric format for field '{field_name}'.",
        internal_message=f"Field '{field_name}' received {type(actual_value).__name__}: {actual_value}",
        recovery_action="Use correct numeric format (Decimal for monetary values)",
        trace_id=str(uuid.uuid4())[:8],
        context={"field_name": field_name, "actual_type": type(actual_value).__name__},
    )


def rate_limit_error(retry_after_seconds: int, trace_id: str = None) -> APEXError:
    """Create a rate limit error."""
    return APEXError(
        code="RATE_LIMIT_EXCEEDED",
        category=ErrorCategory.RATE_LIMIT,
        severity=ErrorSeverity.MEDIUM,
        retryable=True,
        max_retries=10,
        retry_delay_ms=retry_after_seconds * 1000,
        user_visible=True,
        user_message=f"Rate limit exceeded. Please wait {retry_after_seconds} seconds.",
        internal_message=f"Rate limit exceeded, retry after {retry_after_seconds}s",
        recovery_action="Reduce request frequency",
        trace_id=trace_id or str(uuid.uuid4())[:8],
        context={"retry_after_seconds": retry_after_seconds},
    )


def budget_exhausted_error(budget_type: str, limit: str, current: str) -> APEXError:
    """Create a budget exhausted error."""
    return APEXError(
        code="BUDGET_EXHAUSTED",
        category=ErrorCategory.BUDGET_EXHAUSTED,
        severity=ErrorSeverity.MEDIUM,
        retryable=False,
        max_retries=0,
        retry_delay_ms=0,
        user_visible=True,
        user_message=f"{budget_type} budget exhausted. Request queued for next period.",
        internal_message=f"{budget_type} budget: {current} / {limit}",
        recovery_action="Wait for budget reset or increase limit",
        trace_id=str(uuid.uuid4())[:8],
        context={
            "budget_type": budget_type,
            "limit": limit,
            "current": current,
        },
    )
