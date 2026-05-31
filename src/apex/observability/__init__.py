"""
Observability Stack for APEX

This module implements the three pillars of observability:
1. Structured JSON Logging
2. Prometheus Metrics
3. OpenTelemetry Traces

Plus:
- Cost tracking (LLM, API calls)
- Health endpoints
- Analytical debt dashboard integration
"""

import logging
import json
import sys
from datetime import datetime, timezone
from typing import Optional, Dict, Any, List
from dataclasses import dataclass, field
import threading
import time

# Try to import optional dependencies
try:
    from prometheus_client import Counter, Gauge, Histogram, start_http_server
    PROMETHEUS_AVAILABLE = True
except ImportError:
    PROMETHEUS_AVAILABLE = False

try:
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter
    OTEL_AVAILABLE = True
except ImportError:
    OTEL_AVAILABLE = False


@dataclass
class LogRecord:
    """Structured log record."""
    timestamp: str
    level: str
    logger: str
    message: str
    trace_id: Optional[str] = None
    span_id: Optional[str] = None
    context: Dict[str, Any] = field(default_factory=dict)
    
    def to_json(self) -> str:
        """Serialize to JSON line."""
        return json.dumps({
            "timestamp": self.timestamp,
            "level": self.level,
            "logger": self.logger,
            "message": self.message,
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            **self.context,
        }, default=str)


class StructuredFormatter(logging.Formatter):
    """JSON structured log formatter."""
    
    def __init__(self, include_context: bool = True):
        super().__init__()
        self.include_context = include_context
    
    def format(self, record: logging.LogRecord) -> str:
        """Format log record as JSON."""
        log_record = LogRecord(
            timestamp=datetime.now(timezone.utc).isoformat(),
            level=record.levelname,
            logger=record.name,
            message=record.getMessage(),
            context=getattr(record, 'context', {}),
        )
        
        # Add exception info if present
        if record.exc_info:
            log_record.context["exception"] = {
                "type": record.exc_info[0].__name__ if record.exc_info[0] else None,
                "message": str(record.exc_info[1]) if record.exc_info[1] else None,
            }
        
        return log_record.to_json()


def setup_logging(
    level: int = logging.INFO,
    json_format: bool = True,
    output_file: Optional[str] = None,
) -> logging.Logger:
    """
    Setup structured logging for APEX.
    
    Args:
        level: Logging level (default: INFO)
        json_format: Use JSON format (default: True)
        output_file: Output file path (default: stdout)
        
    Returns:
        Root logger instance
    """
    root_logger = logging.getLogger("apex")
    root_logger.setLevel(level)
    
    # Remove existing handlers
    root_logger.handlers.clear()
    
    # Create handler
    if output_file:
        handler = logging.FileHandler(output_file)
    else:
        handler = logging.StreamHandler(sys.stdout)
    
    handler.setLevel(level)
    
    # Set formatter
    if json_format:
        formatter = StructuredFormatter()
    else:
        formatter = logging.Formatter(
            "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
        )
    
    handler.setFormatter(formatter)
    root_logger.addHandler(handler)
    
    # Prevent propagation to root
    root_logger.propagate = False
    
    return root_logger


def get_logger(name: str) -> logging.Logger:
    """Get a logger instance with the given name."""
    return logging.getLogger(f"apex.{name}")


# Metrics definitions
@dataclass
class ApexMetrics:
    """Prometheus metrics for APEX."""
    
    # Request metrics
    requests_total: Optional['Counter'] = None
    request_duration: Optional['Histogram'] = None
    request_errors: Optional['Counter'] = None
    
    # LLM metrics
    llm_calls_total: Optional['Counter'] = None
    llm_tokens_total: Optional['Counter'] = None
    llm_cost_usd: Optional['Counter'] = None
    llm_latency: Optional['Histogram'] = None
    
    # Data metrics
    data_fetches_total: Optional['Counter'] = None
    data_freshness_seconds: Optional['Gauge'] = None
    
    # Portfolio metrics
    portfolio_heat: Optional['Gauge'] = None
    positions_count: Optional['Gauge'] = None
    realized_pnl: Optional['Gauge'] = None
    
    # System metrics
    memory_usage_mb: Optional['Gauge'] = None
    active_threads: Optional['Gauge'] = None
    
    # DLQ metrics
    dlq_size: Optional['Gauge'] = None
    
    _initialized = False
    
    def initialize(self, prefix: str = "apex"):
        """Initialize all metrics."""
        if not PROMETHEUS_AVAILABLE:
            logging.warning("Prometheus client not available, metrics disabled")
            return
        
        if self._initialized:
            return
        
        # Request metrics
        self.requests_total = Counter(
            f"{prefix}_requests_total",
            "Total number of requests",
            ["endpoint", "method", "status"]
        )
        
        self.request_duration = Histogram(
            f"{prefix}_request_duration_seconds",
            "Request duration in seconds",
            ["endpoint"],
            buckets=[0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0]
        )
        
        self.request_errors = Counter(
            f"{prefix}_request_errors_total",
            "Total number of request errors",
            ["endpoint", "error_type"]
        )
        
        # LLM metrics
        self.llm_calls_total = Counter(
            f"{prefix}_llm_calls_total",
            "Total number of LLM calls",
            ["provider", "model"]
        )
        
        self.llm_tokens_total = Counter(
            f"{prefix}_llm_tokens_total",
            "Total number of tokens processed",
            ["provider", "type"]  # type: prompt or completion
        )
        
        self.llm_cost_usd = Counter(
            f"{prefix}_llm_cost_usd",
            "Total LLM cost in USD",
            ["provider"]
        )
        
        self.llm_latency = Histogram(
            f"{prefix}_llm_latency_seconds",
            "LLM call latency in seconds",
            ["provider"],
            buckets=[0.1, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0]
        )
        
        # Data metrics
        self.data_fetches_total = Counter(
            f"{prefix}_data_fetches_total",
            "Total number of data fetches",
            ["vendor", "data_type"]
        )
        
        self.data_freshness_seconds = Gauge(
            f"{prefix}_data_freshness_seconds",
            "Age of most recent data in seconds",
            ["vendor"]
        )
        
        # Portfolio metrics
        self.portfolio_heat = Gauge(
            f"{prefix}_portfolio_heat",
            "Current portfolio heat (risk fraction)"
        )
        
        self.positions_count = Gauge(
            f"{prefix}_positions_count",
            "Number of open positions"
        )
        
        self.realized_pnl = Gauge(
            f"{prefix}_realized_pnl_usd",
            "Realized P&L in USD"
        )
        
        # System metrics
        self.memory_usage_mb = Gauge(
            f"{prefix}_memory_usage_mb",
            "Memory usage in MB"
        )
        
        self.active_threads = Gauge(
            f"{prefix}_active_threads",
            "Number of active threads"
        )
        
        # DLQ metrics
        self.dlq_size = Gauge(
            f"{prefix}_dlq_size",
            "Dead letter queue size"
        )
        
        self._initialized = True
        logging.info("APEX metrics initialized")
    
    def start_metrics_server(self, port: int = 9090):
        """Start Prometheus metrics HTTP server."""
        if not PROMETHEUS_AVAILABLE:
            return
        
        start_http_server(port)
        logging.info(f"Prometheus metrics server started on port {port}")


# Global metrics instance
_metrics = ApexMetrics()


def get_metrics() -> ApexMetrics:
    """Get the global metrics instance."""
    return _metrics


# Tracing support
class ApexTracer:
    """OpenTelemetry tracer wrapper."""
    
    def __init__(self):
        self._tracer = None
        self._initialized = False
    
    def initialize(self, service_name: str = "apex"):
        """Initialize tracing."""
        if not OTEL_AVAILABLE:
            logging.warning("OpenTelemetry not available, tracing disabled")
            return
        
        if self._initialized:
            return
        
        # Set up tracer provider
        provider = TracerProvider()
        processor = BatchSpanProcessor(ConsoleSpanExporter())
        provider.add_span_processor(processor)
        trace.set_tracer_provider(provider)
        
        self._tracer = trace.get_tracer(service_name)
        self._initialized = True
        logging.info("APEX tracing initialized")
    
    def get_tracer(self):
        """Get the tracer instance."""
        return self._tracer
    
    def start_span(self, name: str, **kwargs):
        """Start a new span."""
        if self._tracer is None:
            return None
        return self._tracer.start_as_current_span(name, **kwargs)


_tracer = ApexTracer()


def get_tracer() -> ApexTracer:
    """Get the global tracer instance."""
    return _tracer


# Cost tracking
@dataclass
class CostTracker:
    """Track API and LLM costs."""
    
    _lock = threading.Lock()
    _daily_llm_cost: float = 0.0
    _daily_api_calls: int = 0
    _session_start: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    
    daily_llm_budget_usd: float = 100.0
    daily_api_budget_calls: int = 10000
    
    def record_llm_cost(self, cost_usd: float, provider: str):
        """Record an LLM cost."""
        with self._lock:
            self._daily_llm_cost += cost_usd
            
            # Update metrics
            if PROMETHEUS_AVAILABLE and _metrics._initialized:
                _metrics.llm_cost_usd.labels(provider=provider).inc(cost_usd)
            
            # Check budget
            if self._daily_llm_cost > self.daily_llm_budget_usd:
                logging.warning(
                    f"Daily LLM budget exceeded: ${self._daily_llm_cost:.2f} / ${self.daily_llm_budget_usd:.2f}"
                )
    
    def record_api_call(self):
        """Record an API call."""
        with self._lock:
            self._daily_api_calls += 1
            
            # Check budget
            if self._daily_api_calls > self.daily_api_budget_calls:
                logging.warning(
                    f"Daily API budget exceeded: {self._daily_api_calls} / {self.daily_api_budget_calls}"
                )
    
    def get_daily_cost(self) -> float:
        """Get current daily LLM cost."""
        with self._lock:
            return self._daily_llm_cost
    
    def get_daily_api_calls(self) -> int:
        """Get current daily API call count."""
        with self._lock:
            return self._daily_api_calls
    
    def reset_daily(self):
        """Reset daily counters (call at midnight UTC)."""
        with self._lock:
            self._daily_llm_cost = 0.0
            self._daily_api_calls = 0
            self._session_start = datetime.now(timezone.utc)
            logging.info("Daily cost counters reset")


_cost_tracker = CostTracker()


def get_cost_tracker() -> CostTracker:
    """Get the global cost tracker instance."""
    return _cost_tracker


# Health check support
@dataclass
class HealthStatus:
    """Health check status."""
    status: str  # "healthy", "degraded", "unhealthy"
    checks: Dict[str, Dict[str, Any]]
    timestamp: str


def check_health() -> HealthStatus:
    """
    Perform health check.
    
    Returns:
        HealthStatus with overall status and individual check results
    """
    checks = {}
    all_healthy = True
    
    # Add basic checks
    checks["process"] = {"status": "healthy", "message": "Process is running"}
    
    # TODO: Add more health checks:
    # - Database connectivity
    # - Cache connectivity
    # - Data vendor connectivity
    # - LLM provider connectivity
    # - Clock synchronization
    
    overall_status = "healthy" if all_healthy else "degraded"
    
    return HealthStatus(
        status=overall_status,
        checks=checks,
        timestamp=datetime.now(timezone.utc).isoformat(),
    )
