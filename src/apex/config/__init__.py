"""
Configuration Architecture for APEX

This module implements schema-validated, range-validated, and cross-field validated
configuration management.

Resolution Priority (Highest First):
1. Session overrides - per-request values
2. User configuration - account-level settings in database
3. Strategy configuration - strategy-specific parameters
4. Environment variables - deployment-level settings
5. Schema defaults - declared once; last resort only
"""

from dataclasses import dataclass, field
from typing import Dict, Any, Optional, List, Type, get_type_hints
from decimal import Decimal
import os
import logging

logger = logging.getLogger(__name__)


@dataclass
class ConfigField:
    """Definition of a configuration field."""
    name: str
    type: Type
    default: Any
    min_value: Optional[Any] = None
    max_value: Optional[Any] = None
    required: bool = False
    description: str = ""
    cross_field_constraints: List[str] = field(default_factory=list)


@dataclass
class ConfigSchema:
    """Schema definition for configuration validation."""
    name: str
    fields: Dict[str, ConfigField]
    validators: List[callable] = field(default_factory=list)


# Default configuration schemas
RISK_SCHEMA = ConfigSchema(
    name="risk",
    fields={
        "max_portfolio_heat": ConfigField(
            name="max_portfolio_heat",
            type=Decimal,
            default=Decimal("0.20"),  # 20%
            min_value=Decimal("0.01"),
            max_value=Decimal("1.00"),
            description="Maximum aggregate portfolio heat",
        ),
        "max_position_pct": ConfigField(
            name="max_position_pct",
            type=Decimal,
            default=Decimal("0.05"),  # 5%
            min_value=Decimal("0.001"),
            max_value=Decimal("0.50"),
            description="Maximum position size as % of portfolio",
        ),
        "stop_loss_pct": ConfigField(
            name="stop_loss_pct",
            type=Decimal,
            default=Decimal("0.02"),  # 2%
            min_value=Decimal("0.001"),
            max_value=Decimal("0.10"),
            description="Default stop loss percentage",
        ),
        "correlation_threshold": ConfigField(
            name="correlation_threshold",
            type=float,
            default=0.7,
            min_value=0.0,
            max_value=1.0,
            description="Maximum allowed correlation between positions",
        ),
    },
    validators=[
        lambda cfg: cfg["stop_loss_pct"] < cfg["max_position_pct"],  # Cross-field constraint
    ],
)


LLM_SCHEMA = ConfigSchema(
    name="llm",
    fields={
        "primary_provider": ConfigField(
            name="primary_provider",
            type=str,
            default="anthropic",
            required=True,
            description="Primary LLM provider",
        ),
        "primary_model": ConfigField(
            name="primary_model",
            type=str,
            default="claude-sonnet-4-6",
            description="Primary model to use",
        ),
        "fallback_provider": ConfigField(
            name="fallback_provider",
            type=str,
            default="anthropic",
            description="Fallback LLM provider",
        ),
        "fallback_model": ConfigField(
            name="fallback_model",
            type=str,
            default="claude-haiku-4-5",
            description="Fallback model to use",
        ),
        "circuit_breaker_failures": ConfigField(
            name="circuit_breaker_failures",
            type=int,
            default=3,
            min_value=1,
            max_value=10,
            description="Failures before circuit breaker trips",
        ),
        "circuit_breaker_cooldown_seconds": ConfigField(
            name="circuit_breaker_cooldown_seconds",
            type=int,
            default=60,
            min_value=10,
            max_value=300,
            description="Circuit breaker cooldown period",
        ),
    },
    validators=[],
)


DATABASE_SCHEMA = ConfigSchema(
    name="database",
    fields={
        "pool_min_connections": ConfigField(
            name="pool_min_connections",
            type=int,
            default=2,
            min_value=1,
            max_value=10,
        ),
        "pool_max_connections": ConfigField(
            name="pool_max_connections",
            type=int,
            default=20,
            min_value=5,
            max_value=100,
        ),
        "connection_max_age_seconds": ConfigField(
            name="connection_max_age_seconds",
            type=int,
            default=3600,
            min_value=300,
            max_value=86400,
        ),
        "statement_timeout_ms": ConfigField(
            name="statement_timeout_ms",
            type=int,
            default=5000,
            min_value=1000,
            max_value=60000,
        ),
    },
    validators=[],
)


class ConfigurationError(Exception):
    """Raised when configuration validation fails."""
    def __init__(self, field_name: str, message: str, value=None):
        self.field_name = field_name
        self.message = message
        self.value = value
        super().__init__(f"Configuration error for '{field_name}': {message}")


class ConfigResolver:
    """
    Resolves configuration values with priority-based lookup.
    
    Priority (highest first):
    1. Session overrides
    2. User configuration
    3. Strategy configuration  
    4. Environment variables
    5. Schema defaults
    """
    
    def __init__(self):
        self._schemas: Dict[str, ConfigSchema] = {}
        self._session_overrides: Dict[str, Dict[str, Any]] = {}
        self._user_config: Dict[str, Dict[str, Any]] = {}
        self._strategy_config: Dict[str, Dict[str, Any]] = {}
        
        # Register default schemas
        self.register_schema(RISK_SCHEMA)
        self.register_schema(LLM_SCHEMA)
        self.register_schema(DATABASE_SCHEMA)
    
    def register_schema(self, schema: ConfigSchema):
        """Register a configuration schema."""
        self._schemas[schema.name] = schema
        logger.info(f"Registered config schema: {schema.name}")
    
    def set_session_override(self, schema_name: str, field_name: str, value: Any):
        """Set a session-level override."""
        if schema_name not in self._session_overrides:
            self._session_overrides[schema_name] = {}
        self._session_overrides[schema_name][field_name] = value
    
    def set_user_config(self, schema_name: str, field_name: str, value: Any):
        """Set user-level configuration."""
        if schema_name not in self._user_config:
            self._user_config[schema_name] = {}
        self._user_config[schema_name][field_name] = value
    
    def set_strategy_config(self, strategy_id: str, field_name: str, value: Any):
        """Set strategy-specific configuration."""
        if strategy_id not in self._strategy_config:
            self._strategy_config[strategy_id] = {}
        self._strategy_config[strategy_id][field_name] = value
    
    def resolve(self, schema_name: str, field_name: str, strategy_id: str = None) -> Any:
        """
        Resolve a configuration value using priority-based lookup.
        
        Args:
            schema_name: Name of the configuration schema
            field_name: Name of the field to resolve
            strategy_id: Optional strategy ID for strategy-specific config
            
        Returns:
            Resolved configuration value
            
        Raises:
            ConfigurationError: If field doesn't exist or validation fails
        """
        if schema_name not in self._schemas:
            raise ConfigurationError(schema_name, f"Unknown schema '{schema_name}'")
        
        schema = self._schemas[schema_name]
        if field_name not in schema.fields:
            raise ConfigurationError(field_name, f"Unknown field in schema '{schema_name}'")
        
        field_def = schema.fields[field_name]
        
        # Priority 1: Session override
        if schema_name in self._session_overrides:
            if field_name in self._session_overrides[schema_name]:
                return self._validate_and_convert(
                    self._session_overrides[schema_name][field_name],
                    field_def,
                )
        
        # Priority 2: User configuration
        if schema_name in self._user_config:
            if field_name in self._user_config[schema_name]:
                return self._validate_and_convert(
                    self._user_config[schema_name][field_name],
                    field_def,
                )
        
        # Priority 3: Strategy configuration
        if strategy_id and strategy_id in self._strategy_config:
            if field_name in self._strategy_config[strategy_id]:
                return self._validate_and_convert(
                    self._strategy_config[strategy_id][field_name],
                    field_def,
                )
        
        # Priority 4: Environment variable
        env_var_name = f"APEX_{schema_name.upper()}_{field_name.upper()}"
        if env_var_name in os.environ:
            return self._validate_and_convert(os.environ[env_var_name], field_def)
        
        # Priority 5: Schema default
        return field_def.default
    
    def _validate_and_convert(self, value: Any, field_def: ConfigField) -> Any:
        """Validate and convert a value to the expected type."""
        # Convert type
        try:
            if field_def.type == Decimal and isinstance(value, str):
                converted = Decimal(value)
            elif field_def.type == float and isinstance(value, (int, str)):
                converted = float(value)
            elif field_def.type == int and isinstance(value, (float, str)):
                converted = int(value)
            else:
                converted = value
        except (ValueError, TypeError) as e:
            raise ConfigurationError(
                field_def.name,
                f"Cannot convert to {field_def.type.__name__}: {e}",
                value,
            )
        
        # Range validation
        if field_def.min_value is not None and converted < field_def.min_value:
            raise ConfigurationError(
                field_def.name,
                f"Value {converted} below minimum {field_def.min_value}",
                converted,
            )
        
        if field_def.max_value is not None and converted > field_def.max_value:
            raise ConfigurationError(
                field_def.name,
                f"Value {converted} above maximum {field_def.max_value}",
                converted,
            )
        
        return converted
    
    def validate_all(self, schema_name: str, config: Dict[str, Any]) -> bool:
        """
        Validate all fields in a configuration dict against a schema.
        
        Args:
            schema_name: Name of the schema to validate against
            config: Configuration dictionary to validate
            
        Returns:
            True if valid
            
        Raises:
            ConfigurationError: If validation fails
        """
        if schema_name not in self._schemas:
            raise ConfigurationError(schema_name, f"Unknown schema")
        
        schema = self._schemas[schema_name]
        
        # Check required fields
        for field_name, field_def in schema.fields.items():
            if field_def.required and field_name not in config:
                raise ConfigurationError(
                    field_name,
                    f"Required field missing",
                )
        
        # Validate each field
        validated_config = {}
        for field_name, value in config.items():
            if field_name not in schema.fields:
                logger.warning(f"Unknown config field '{schema_name}.{field_name}'")
                continue
            
            field_def = schema.fields[field_name]
            validated_config[field_name] = self._validate_and_convert(value, field_def)
        
        # Run cross-field validators
        for validator in schema.validators:
            try:
                if not validator(validated_config):
                    raise ConfigurationError(
                        schema_name,
                        "Cross-field validation failed",
                        validated_config,
                    )
            except Exception as e:
                raise ConfigurationError(
                    schema_name,
                    f"Validator failed: {e}",
                    validated_config,
                )
        
        return True
    
    def get_all(self, schema_name: str, strategy_id: str = None) -> Dict[str, Any]:
        """Get all configuration values for a schema."""
        if schema_name not in self._schemas:
            raise ConfigurationError(schema_name, f"Unknown schema")
        
        schema = self._schemas[schema_name]
        result = {}
        
        for field_name in schema.fields:
            result[field_name] = self.resolve(schema_name, field_name, strategy_id)
        
        return result


# Global resolver instance
_resolver = ConfigResolver()


def get_resolver() -> ConfigResolver:
    """Get the global configuration resolver."""
    return _resolver


def resolve_config(schema_name: str, field_name: str, strategy_id: str = None) -> Any:
    """Resolve a configuration value."""
    return _resolver.resolve(schema_name, field_name, strategy_id)


def validate_config(schema_name: str, config: Dict[str, Any]) -> bool:
    """Validate a configuration dictionary."""
    return _resolver.validate_all(schema_name, config)
