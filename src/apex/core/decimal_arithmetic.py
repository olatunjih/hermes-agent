"""
Decimal Arithmetic for All Monetary Values

This module enforces the use of Python's Decimal type for all monetary calculations
in APEX. Using float for money is strictly prohibited as it leads to silent precision
errors (e.g., 0.1 + 0.2 == 0.30000000000000004).

Numerical Policy:
- monetary_type: Decimal for prices, P&L, heat, commissions, sizing, notional
- monetary_precision: 28
- price_display_precision: 2
- percentage_precision: 6
- rounding_mode: ROUND_HALF_UP
- indicator_type: float64 for RSI, ATR, correlation (OK as float)
- confidence_type: float64 for confidence scores (OK as float)
- database_monetary_column: NUMERIC(28,10) - never FLOAT or DOUBLE
- json_monetary_serialization: string - preserve precision in transit
"""

from decimal import Decimal, ROUND_HALF_UP, getcontext, InvalidOperation
from typing import Union, TypeVar, overload
import threading

# Configure global decimal context
getcontext().prec = 28
getcontext().rounding = ROUND_HALF_UP

# Thread-local storage for context overrides
_local = threading.local()


class NumericalTypeViolation(Exception):
    """
    Raised when a float is provided where a Decimal is required for monetary values.
    
    This is Guardrail G11 in action - numerical type validation at tool boundaries.
    Silent coercion is never performed.
    """
    def __init__(self, field_name: str, expected_type: str, actual_value):
        self.field_name = field_name
        self.expected_type = expected_type
        self.actual_value = actual_value
        super().__init__(
            f"NumericalTypeViolation: Field '{field_name}' requires {expected_type}, "
            f"got {type(actual_value).__name__} with value {actual_value}"
        )


def get_decimal_context() -> 'decimal.Context':
    """Get the current decimal context."""
    from decimal import getcontext
    return getcontext()


@overload
def to_decimal(value: Decimal) -> Decimal: ...
@overload
def to_decimal(value: int) -> Decimal: ...
@overload
def to_decimal(value: str) -> Decimal: ...
@overload
def to_decimal(value: float, *, strict: bool = True) -> Decimal: ...


def to_decimal(value, *, strict: bool = True):
    """
    Convert a value to Decimal with strict type checking.
    
    Args:
        value: The value to convert (Decimal, int, str, or float)
        strict: If True, raise NumericalTypeViolation for float inputs.
                If False, convert float via string intermediate (use with caution).
    
    Returns:
        Decimal representation of the value
    
    Raises:
        NumericalTypeViolation: If strict=True and value is a float
        InvalidOperation: If value cannot be converted to Decimal
    
    Examples:
        >>> to_decimal('100.50')
        Decimal('100.50')
        
        >>> to_decimal(100)
        Decimal('100')
        
        >>> to_decimal(Decimal('100.50'))
        Decimal('100.50')
        
        >>> to_decimal(0.1, strict=True)
        NumericalTypeViolation: ...
        
        >>> to_decimal(0.1, strict=False)  # Use only when float source is unavoidable
        Decimal('0.1000000000000000055511151231257827021181583404541015625')
    """
    if isinstance(value, Decimal):
        return value
    
    if isinstance(value, int):
        return Decimal(value)
    
    if isinstance(value, str):
        try:
            return Decimal(value.strip())
        except InvalidOperation as e:
            raise InvalidOperation(f"Cannot convert '{value}' to Decimal") from e
    
    if isinstance(value, float):
        if strict:
            raise NumericalTypeViolation(
                field_name="unknown",
                expected_type="Decimal",
                actual_value=value
            )
        # Non-strict mode: convert via string to preserve exact float representation
        # This is still problematic but at least makes the imprecision explicit
        return Decimal(str(value))
    
    raise TypeError(f"Cannot convert {type(value).__name__} to Decimal")


def quantize_price(price: Decimal) -> Decimal:
    """
    Quantize a price to 2 decimal places using ROUND_HALF_UP.
    
    Args:
        price: The price to quantize
        
    Returns:
        Price rounded to 2 decimal places
        
    Examples:
        >>> quantize_price(Decimal('149.985'))
        Decimal('149.99')
        
        >>> quantize_price(Decimal('149.984'))
        Decimal('149.98')
    """
    if not isinstance(price, Decimal):
        raise NumericalTypeViolation("price", "Decimal", price)
    
    return price.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def quantize_percentage(pct: Decimal) -> Decimal:
    """
    Quantize a percentage to 6 decimal places using ROUND_HALF_UP.
    
    Args:
        pct: The percentage to quantize
        
    Returns:
        Percentage rounded to 6 decimal places
        
    Examples:
        >>> quantize_percentage(Decimal('0.02123456789'))
        Decimal('0.021235')
    """
    if not isinstance(pct, Decimal):
        raise NumericalTypeViolation("percentage", "Decimal", pct)
    
    return pct.quantize(Decimal('0.000001'), rounding=ROUND_HALF_UP)


def quantize_monetary(amount: Decimal) -> Decimal:
    """
    Quantize a monetary amount to standard precision (28 significant digits, 
    normalized representation).
    
    For display purposes, monetary values should typically be further quantized
    to 2 decimal places using quantize_price or a currency-specific quantizer.
    
    Args:
        amount: The monetary amount to quantize
        
    Returns:
        Normalized Decimal amount
    """
    if not isinstance(amount, Decimal):
        raise NumericalTypeViolation("monetary_amount", "Decimal", amount)
    
    # Normalize to remove trailing zeros while preserving precision
    return amount.normalize()


def safe_divide(numerator: Decimal, denominator: Decimal, default: Decimal = None) -> Decimal:
    """
    Safely divide two Decimal values, handling division by zero.
    
    Args:
        numerator: The numerator (must be Decimal)
        denominator: The denominator (must be Decimal)
        default: Value to return if denominator is zero (default: None, which raises)
        
    Returns:
        Result of division or default value
        
    Raises:
        NumericalTypeViolation: If either argument is not Decimal
        ZeroDivisionError: If denominator is zero and no default provided
    """
    if not isinstance(numerator, Decimal):
        raise NumericalTypeViolation("numerator", "Decimal", numerator)
    if not isinstance(denominator, Decimal):
        raise NumericalTypeViolation("denominator", "Decimal", denominator)
    
    if denominator == 0:
        if default is not None:
            return default
        raise ZeroDivisionError("Decimal division by zero")
    
    return numerator / denominator


def calculate_heat(realized_pnl: Decimal, portfolio_value: Decimal) -> Decimal:
    """
    Calculate portfolio heat as realized_pnl / portfolio_value.
    
    This is a common calculation that must use Decimal arithmetic.
    
    Args:
        realized_pnl: Realized profit/loss (Decimal)
        portfolio_value: Total portfolio value (Decimal)
        
    Returns:
        Heat ratio as Decimal (typically 0-1 range)
    """
    return safe_divide(realized_pnl, portfolio_value, default=Decimal('0'))


def validate_numerical_policy(value, field_name: str, policy_type: str = "monetary"):
    """
    Validate that a value conforms to the numerical policy.
    
    Args:
        value: The value to validate
        field_name: Name of the field for error messages
        policy_type: One of 'monetary', 'indicator', 'confidence'
        
    Returns:
        The validated value (possibly converted)
        
    Raises:
        NumericalTypeViolation: If value doesn't match policy
    """
    if policy_type == "monetary":
        if not isinstance(value, Decimal):
            raise NumericalTypeViolation(field_name, "Decimal", value)
        return value
    
    elif policy_type in ("indicator", "confidence"):
        # Indicators and confidence scores can be float
        if isinstance(value, (int, float)):
            return value
        if isinstance(value, Decimal):
            return float(value)
        raise TypeError(f"Field '{field_name}' expects numeric type, got {type(value).__name__}")
    
    else:
        raise ValueError(f"Unknown policy_type: {policy_type}")
