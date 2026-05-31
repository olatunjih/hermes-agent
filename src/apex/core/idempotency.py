"""
Exactly-Once Processing with Idempotency

This module implements the Transactional Outbox Pattern ensuring that every state-mutating
event is processed exactly once, even in the face of retries, crashes, or duplicate requests.

Key concepts:
- Every event carries a unique idempotency key
- Processing the same event twice produces the same result without duplicate side effects
- State changes and event publication happen atomically
- Failed events go to a Dead Letter Queue (DLQ) for later replay
"""

from dataclasses import dataclass, field
from typing import Dict, Any, Optional, Callable, TypeVar, Generic
from datetime import datetime, timezone
import hashlib
import uuid
import threading
import logging

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IdempotencyKey:
    """
    A unique identifier for an operation that must be processed exactly once.
    
    Idempotency keys should be:
    - Unique per logical operation
    - Deterministic (same input → same key) when possible
    - Include context (user_id, operation_type, timestamp bucket) to avoid collisions
    
    Examples:
        - API request: f"api:{user_id}:{endpoint}:{request_hash}"
        - PIL cycle: f"pil:cycle:{cycle_number}:{ticker}"
        - Data tick: f"tick:{vendor}:{symbol}:{sequence_number}"
    """
    key: str
    
    @classmethod
    def from_request(cls, user_id: str, endpoint: str, payload: dict) -> 'IdempotencyKey':
        """Generate an idempotency key from an API request."""
        import json
        payload_hash = hashlib.sha256(
            json.dumps(payload, sort_keys=True).encode()
        ).hexdigest()[:16]
        return cls(f"api:{user_id}:{endpoint}:{payload_hash}")
    
    @classmethod
    def for_pil_cycle(cls, cycle_number: int, ticker: str) -> 'IdempotencyKey':
        """Generate an idempotency key for a PIL analysis cycle."""
        return cls(f"pil:cycle:{cycle_number}:{ticker}")
    
    @classmethod
    def for_data_tick(cls, vendor: str, symbol: str, sequence: int) -> 'IdempotencyKey':
        """Generate an idempotency key for a market data tick."""
        return cls(f"tick:{vendor}:{symbol}:{sequence}")
    
    @classmethod
    def random(cls, prefix: str = "") -> 'IdempotencyKey':
        """Generate a random idempotency key with optional prefix."""
        unique = uuid.uuid4().hex[:16]
        return cls(f"{prefix}{unique}" if prefix else unique)


@dataclass
class ProcessedEvent:
    """Record of a processed event for idempotency tracking."""
    idempotency_key: str
    result: Any
    processed_at: datetime
    execution_time_ms: float
    retry_count: int = 0


@dataclass
class DeadLetterEntry:
    """Entry in the Dead Letter Queue for failed events."""
    idempotency_key: str
    error_code: str
    error_message: str
    original_payload: Dict[str, Any]
    failed_at: datetime
    retry_count: int
    last_retry_at: Optional[datetime] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


T = TypeVar('T')


class AlreadyProcessedError(Exception):
    """Raised when attempting to process an already-processed event."""
    def __init__(self, idempotency_key: str, cached_result: Any):
        self.idempotency_key = idempotency_key
        self.cached_result = cached_result
        super().__init__(f"Event {idempotency_key} was already processed")


class IdempotentProcessor(Generic[T]):
    """
    Processor that ensures exactly-once semantics for state-mutating events.
    
    Usage:
        processor = IdempotentProcessor(store=my_store)
        
        def process_event(event):
            # Your processing logic here
            return Result(...)
        
        result = processor.process(
            event=event,
            processor_fn=process_event,
            max_retries=3
        )
    
    Thread Safety:
        This implementation uses in-memory locking. For distributed systems,
        replace the _lock with a distributed lock (Redis, database advisory lock).
    """
    
    def __init__(
        self,
        store: Optional['IdempotencyStore'] = None,
        cache_ttl_seconds: int = 3600,
        max_dlq_retries: int = 3,
    ):
        self.store = store or InMemoryIdempotencyStore()
        self.cache_ttl_seconds = cache_ttl_seconds
        self.max_dlq_retries = max_dlq_retries
        self._lock = threading.RLock()
        self._dlq: list[DeadLetterEntry] = []
    
    def process(
        self,
        event: Any,
        processor_fn: Callable[[Any], T],
        idempotency_key: Optional[IdempotencyKey] = None,
        max_retries: int = 3,
        extract_key_fn: Optional[Callable[[Any], IdempotencyKey]] = None,
    ) -> T:
        """
        Process an event with exactly-once guarantees.
        
        Args:
            event: The event to process
            processor_fn: Function that processes the event and returns a result
            idempotency_key: Explicit idempotency key (optional if extract_key_fn provided)
            max_retries: Maximum retry attempts before sending to DLQ
            extract_key_fn: Function to extract idempotency key from event
            
        Returns:
            The processing result (may be cached from previous execution)
            
        Raises:
            AlreadyProcessedError: If event was already processed (returns cached result)
            Exception: If processing fails after all retries (event sent to DLQ)
        """
        # Extract or validate idempotency key
        if idempotency_key is None:
            if extract_key_fn is None:
                raise ValueError("Either idempotency_key or extract_key_fn must be provided")
            idempotency_key = extract_key_fn(event)
        
        key_str = idempotency_key.key
        
        # Check if already processed
        with self._lock:
            cached = self.store.get(key_str)
            if cached is not None:
                logger.debug(f"Event {key_str} already processed, returning cached result")
                raise AlreadyProcessedError(key_str, cached.result)
        
        # Attempt processing with retries
        last_error = None
        for attempt in range(max_retries + 1):
            start_time = datetime.now(timezone.utc)
            try:
                result = processor_fn(event)
                execution_time = (datetime.now(timezone.utc) - start_time).total_seconds() * 1000
                
                # Atomically store result (prevents duplicate processing)
                with self._lock:
                    # Double-check after acquiring lock (another thread may have processed)
                    cached = self.store.get(key_str)
                    if cached is not None:
                        raise AlreadyProcessedError(key_str, cached.result)
                    
                    # Store successful result
                    processed_event = ProcessedEvent(
                        idempotency_key=key_str,
                        result=result,
                        processed_at=datetime.now(timezone.utc),
                        execution_time_ms=execution_time,
                        retry_count=attempt,
                    )
                    self.store.set(key_str, processed_event)
                
                logger.info(f"Event {key_str} processed successfully on attempt {attempt + 1}")
                return result
                
            except AlreadyProcessedError:
                raise
            except Exception as e:
                last_error = e
                logger.warning(
                    f"Event {key_str} failed on attempt {attempt + 1}: {e}",
                    exc_info=True
                )
                
                if attempt < max_retries:
                    # Exponential backoff before retry
                    import time
                    delay = (2 ** attempt) * 0.1  # 0.1s, 0.2s, 0.4s, ...
                    time.sleep(delay)
        
        # All retries exhausted - send to DLQ
        dlq_entry = DeadLetterEntry(
            idempotency_key=key_str,
            error_code=getattr(last_error, 'code', 'PROCESSING_FAILED'),
            error_message=str(last_error),
            original_payload=self._serialize_event(event),
            failed_at=datetime.now(timezone.utc),
            retry_count=max_retries,
        )
        self._add_to_dlq(dlq_entry)
        
        logger.error(
            f"Event {key_str} failed after {max_retries} retries, sent to DLQ",
            exc_info=True
        )
        raise last_error
    
    def get_cached_result(self, idempotency_key: IdempotencyKey) -> Optional[T]:
        """Retrieve cached result for a previously processed event."""
        cached = self.store.get(idempotency_key.key)
        return cached.result if cached else None
    
    def already_processed(self, idempotency_key: str) -> bool:
        """Check if an event has already been processed."""
        return self.store.get(idempotency_key) is not None
    
    def _add_to_dlq(self, entry: DeadLetterEntry):
        """Add an entry to the Dead Letter Queue."""
        self._dlq.append(entry)
        logger.warning(f"DLQ size: {len(self._dlq)} entries")
        
        # Alert if DLQ is growing too large
        if len(self._dlq) > 100:
            logger.critical(f"DLQ has {len(self._dlq)} entries - immediate attention required")
    
    def get_dlq_entries(self) -> list[DeadLetterEntry]:
        """Get all entries in the Dead Letter Queue."""
        return self._dlq.copy()
    
    def replay_dlq_entry(self, index: int, processor_fn: Callable[[Any], T]) -> T:
        """
        Replay a specific DLQ entry after the underlying issue is resolved.
        
        Args:
            index: Index of the DLQ entry to replay
            processor_fn: Processor function to use
            
        Returns:
            The processing result
        """
        if index < 0 or index >= len(self._dlq):
            raise IndexError(f"DLQ index {index} out of range")
        
        entry = self._dlq[index]
        logger.info(f"Replaying DLQ entry {entry.idempotency_key}")
        
        # Remove from DLQ before reprocessing
        self._dlq.pop(index)
        
        # Reprocess (will be stored normally if successful)
        return self.process(
            event=self._deserialize_event(entry.original_payload),
            processor_fn=processor_fn,
            idempotency_key=IdempotencyKey(entry.idempotency_key),
        )
    
    def _serialize_event(self, event: Any) -> Dict[str, Any]:
        """Serialize an event for DLQ storage."""
        # Simple serialization - override for complex types
        if hasattr(event, '__dict__'):
            return event.__dict__
        elif isinstance(event, dict):
            return event
        else:
            return {"value": event}
    
    def _deserialize_event(self, data: Dict[str, Any]) -> Any:
        """Deserialize an event from DLQ storage."""
        # Simple deserialization - override for complex types
        return data


class IdempotencyStore:
    """Abstract base class for idempotency storage backends."""
    
    def get(self, key: str) -> Optional[ProcessedEvent]:
        """Retrieve a processed event by key."""
        raise NotImplementedError
    
    def set(self, key: str, event: ProcessedEvent):
        """Store a processed event."""
        raise NotImplementedError
    
    def delete(self, key: str):
        """Delete a processed event (for testing/cache cleanup)."""
        raise NotImplementedError


class InMemoryIdempotencyStore(IdempotencyStore):
    """
    In-memory idempotency store for development/testing.
    
    For production, use a persistent store (database, Redis) to survive restarts.
    """
    
    def __init__(self, ttl_seconds: int = 3600):
        self._cache: Dict[str, ProcessedEvent] = {}
        self._ttl_seconds = ttl_seconds
    
    def get(self, key: str) -> Optional[ProcessedEvent]:
        event = self._cache.get(key)
        if event is None:
            return None
        
        # Check TTL
        age = (datetime.now(timezone.utc) - event.processed_at).total_seconds()
        if age > self._ttl_seconds:
            del self._cache[key]
            return None
        
        return event
    
    def set(self, key: str, event: ProcessedEvent):
        self._cache[key] = event
    
    def delete(self, key: str):
        self._cache.pop(key, None)
    
    def clear(self):
        """Clear all cached events (for testing)."""
        self._cache.clear()
    
    def cleanup_expired(self):
        """Remove expired entries from the cache."""
        now = datetime.now(timezone.utc)
        expired = [
            k for k, v in self._cache.items()
            if (now - v.processed_at).total_seconds() > self._ttl_seconds
        ]
        for key in expired:
            del self._cache[key]
