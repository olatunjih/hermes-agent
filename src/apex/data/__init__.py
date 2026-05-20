"""
Data Registry for APEX

In-memory data registry with TTL eviction, memory bounding, and concurrency safety.
This is the central place where market data, indicators, and analysis results are stored
with automatic lifecycle management.

Features:
- Memory-bounded storage with configurable limits
- LRU + TTL eviction policy
- Namespace isolation (by ticker, strategy, etc.)
- Thread-safe access
- Automatic staleness tracking
"""

from dataclasses import dataclass, field
from typing import Dict, Any, Optional, Generic, TypeVar, List
from datetime import datetime, timezone, timedelta
from collections import OrderedDict
import threading
import logging

logger = logging.getLogger(__name__)


T = TypeVar('T')


@dataclass
class DataEntry(Generic[T]):
    """A single entry in the data registry."""
    key: str
    value: T
    created_at: datetime
    expires_at: Optional[datetime]
    last_accessed: datetime
    access_count: int = 0
    size_bytes: int = 0  # Estimated size for memory tracking
    namespace: str = "default"
    metadata: Dict[str, Any] = field(default_factory=dict)
    
    def is_expired(self) -> bool:
        """Check if this entry has expired."""
        if self.expires_at is None:
            return False
        return datetime.now(timezone.utc) > self.expires_at
    
    def touch(self):
        """Update last accessed time and increment access count."""
        self.last_accessed = datetime.now(timezone.utc)
        self.access_count += 1


@dataclass
class RegistryStats:
    """Statistics about the data registry."""
    total_entries: int
    total_size_mb: float
    entries_by_namespace: Dict[str, int]
    oldest_entry_age_seconds: float
    newest_entry_age_seconds: float
    evictions_total: int
    evictions_by_reason: Dict[str, int]


class DataRegistry(Generic[T]):
    """
    In-memory data registry with TTL eviction and memory bounding.
    
    Usage:
        registry = DataRegistry(max_memory_mb=1024, default_ttl_seconds=300)
        
        # Store data
        registry.set("AAPL:price", Decimal('150.50'), namespace="market_data")
        
        # Retrieve data
        price = registry.get("AAPL:price")
        
        # Check stats
        stats = registry.get_stats()
    """
    
    def __init__(
        self,
        max_memory_mb: int = 2048,
        default_ttl_seconds: int = 300,
        memory_warning_pct: float = 0.80,
        memory_critical_pct: float = 0.95,
    ):
        self.max_memory_mb = max_memory_mb
        self.default_ttl_seconds = default_ttl_seconds
        self.memory_warning_pct = memory_warning_pct
        self.memory_critical_pct = memory_critical_pct
        
        self._entries: OrderedDict[str, DataEntry] = OrderedDict()
        self._lock = threading.RLock()
        self._current_memory_mb = 0.0
        self._evictions_total = 0
        self._evictions_by_reason: Dict[str, int] = {
            "ttl_expired": 0,
            "memory_pressure": 0,
            "manual": 0,
        }
        
        logger.info(f"DataRegistry initialized: max_memory={max_memory_mb}MB")
    
    def set(
        self,
        key: str,
        value: T,
        ttl_seconds: Optional[int] = None,
        namespace: str = "default",
        metadata: Dict[str, Any] = None,
        size_bytes: int = None,
    ) -> bool:
        """
        Store a value in the registry.
        
        Args:
            key: Unique key for the value
            value: The value to store
            ttl_seconds: Time-to-live in seconds (uses default if None)
            namespace: Namespace for grouping (e.g., ticker, strategy)
            metadata: Additional metadata
            size_bytes: Estimated size in bytes (calculated if None)
            
        Returns:
            True if stored successfully
        """
        now = datetime.now(timezone.utc)
        ttl = ttl_seconds if ttl_seconds is not None else self.default_ttl_seconds
        
        # Estimate size if not provided
        if size_bytes is None:
            import sys
            size_bytes = sys.getsizeof(value)
        
        # Create entry
        entry = DataEntry(
            key=key,
            value=value,
            created_at=now,
            expires_at=now + timedelta(seconds=ttl) if ttl > 0 else None,
            last_accessed=now,
            size_bytes=size_bytes,
            namespace=namespace,
            metadata=metadata or {},
        )
        
        with self._lock:
            # Check if key already exists
            if key in self._entries:
                old_entry = self._entries[key]
                self._current_memory_mb -= old_entry.size_bytes / (1024 * 1024)
            
            # Add new entry
            self._entries[key] = entry
            self._current_memory_mb += size_bytes / (1024 * 1024)
            
            # Move to end (most recently used)
            self._entries.move_to_end(key)
            
            # Check memory pressure
            self._handle_memory_pressure()
        
        return True
    
    def get(self, key: str, default: T = None) -> Optional[T]:
        """
        Retrieve a value from the registry.
        
        Args:
            key: The key to look up
            default: Default value if key not found
            
        Returns:
            The value, or default if not found/expired
        """
        with self._lock:
            if key not in self._entries:
                return default
            
            entry = self._entries[key]
            
            # Check expiration
            if entry.is_expired():
                self._remove_entry(key, reason="ttl_expired")
                return default
            
            # Update access stats
            entry.touch()
            
            # Move to end (most recently used)
            self._entries.move_to_end(key)
            
            return entry.value
    
    def delete(self, key: str) -> bool:
        """
        Delete a value from the registry.
        
        Args:
            key: The key to delete
            
        Returns:
            True if deleted, False if not found
        """
        with self._lock:
            return self._remove_entry(key, reason="manual")
    
    def clear_namespace(self, namespace: str) -> int:
        """
        Delete all entries in a namespace.
        
        Args:
            namespace: The namespace to clear
            
        Returns:
            Number of entries deleted
        """
        with self._lock:
            keys_to_delete = [
                k for k, v in self._entries.items()
                if v.namespace == namespace
            ]
            
            for key in keys_to_delete:
                self._remove_entry(key, reason="manual")
            
            return len(keys_to_delete)
    
    def get_stats(self) -> RegistryStats:
        """Get current registry statistics."""
        with self._lock:
            now = datetime.now(timezone.utc)
            
            entries_by_namespace: Dict[str, int] = {}
            ages = []
            
            for entry in self._entries.values():
                # Count by namespace
                ns = entry.namespace
                entries_by_namespace[ns] = entries_by_namespace.get(ns, 0) + 1
                
                # Track ages
                age = (now - entry.created_at).total_seconds()
                ages.append(age)
            
            return RegistryStats(
                total_entries=len(self._entries),
                total_size_mb=self._current_memory_mb,
                entries_by_namespace=entries_by_namespace,
                oldest_entry_age_seconds=max(ages) if ages else 0,
                newest_entry_age_seconds=min(ages) if ages else 0,
                evictions_total=self._evictions_total,
                evictions_by_reason=self._evictions_by_reason.copy(),
            )
    
    def cleanup_expired(self) -> int:
        """
        Remove all expired entries.
        
        Returns:
            Number of entries removed
        """
        with self._lock:
            expired_keys = [
                k for k, v in self._entries.items()
                if v.is_expired()
            ]
            
            for key in expired_keys:
                self._remove_entry(key, reason="ttl_expired")
            
            if expired_keys:
                logger.debug(f"Cleaned up {len(expired_keys)} expired entries")
            
            return len(expired_keys)
    
    def _remove_entry(self, key: str, reason: str) -> bool:
        """Remove an entry (caller must hold lock)."""
        if key not in self._entries:
            return False
        
        entry = self._entries.pop(key)
        self._current_memory_mb -= entry.size_bytes / (1024 * 1024)
        self._evictions_total += 1
        self._evictions_by_reason[reason] = self._evictions_by_reason.get(reason, 0) + 1
        
        return True
    
    def _handle_memory_pressure(self):
        """Handle memory pressure by evicting entries (caller must hold lock)."""
        memory_ratio = self._current_memory_mb / self.max_memory_mb
        
        # Warning level
        if memory_ratio >= self.memory_warning_pct:
            logger.warning(
                f"DataRegistry memory usage at {memory_ratio*100:.1f}% "
                f"({self._current_memory_mb:.1f}MB / {self.max_memory_mb}MB)"
            )
        
        # Critical level - start evicting
        if memory_ratio >= self.memory_critical_pct:
            logger.warning(
                f"DataRegistry memory critical ({memory_ratio*100:.1f}%), evicting entries"
            )
            
            # Evict oldest entries until we're below warning threshold
            target_memory = self.max_memory_mb * self.memory_warning_pct
            
            while self._current_memory_mb > target_memory and self._entries:
                # Get oldest entry (first item in OrderedDict)
                oldest_key = next(iter(self._entries))
                self._remove_entry(oldest_key, reason="memory_pressure")
    
    def get_namespaces(self) -> List[str]:
        """Get list of all namespaces."""
        with self._lock:
            return list(set(entry.namespace for entry in self._entries.values()))
    
    def get_keys(self, namespace: str = None) -> List[str]:
        """Get list of all keys, optionally filtered by namespace."""
        with self._lock:
            if namespace is None:
                return list(self._entries.keys())
            return [k for k, v in self._entries.items() if v.namespace == namespace]
    
    def contains(self, key: str) -> bool:
        """Check if a key exists and is not expired."""
        with self._lock:
            if key not in self._entries:
                return False
            
            entry = self._entries[key]
            if entry.is_expired():
                self._remove_entry(key, reason="ttl_expired")
                return False
            
            return True


# Global registry instance
_registry: Optional[DataRegistry] = None


def get_registry() -> DataRegistry:
    """Get the global data registry instance."""
    if _registry is None:
        raise RuntimeError("DataRegistry not initialized. Call initialize_registry() first.")
    return _registry


def initialize_registry(
    max_memory_mb: int = 2048,
    default_ttl_seconds: int = 300,
) -> DataRegistry:
    """Initialize the global data registry."""
    global _registry
    _registry = DataRegistry(
        max_memory_mb=max_memory_mb,
        default_ttl_seconds=default_ttl_seconds,
    )
    logger.info("Global DataRegistry initialized")
    return _registry
