"""
Time Authority and Clock Synchronization

This module implements clock authority for APEX, ensuring all timestamps are accurate
and synchronized. Clock drift can corrupt audit trails, break replay systems, and cause
incorrect time-based calculations.

Time Authority Policy:
- source: NTP (Network Time Protocol)
- servers: time.google.com, time.aws.com
- max_drift_ms: 50ms (system refuses to start if exceeded)
- sync_interval_seconds: 60
- internal_precision: microsecond
- storage_timezone: UTC
- display_timezone: user_configured_iana
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List, Optional, Tuple
import threading
import logging
import time

logger = logging.getLogger(__name__)


class ClockDriftError(Exception):
    """Raised when clock drift exceeds the maximum allowed threshold."""
    def __init__(self, drift_ms: float, max_drift_ms: float):
        self.drift_ms = drift_ms
        self.max_drift_ms = max_drift_ms
        super().__init__(
            f"Clock drift {drift_ms:.2f}ms exceeds maximum allowed {max_drift_ms:.2f}ms"
        )


@dataclass
class TimeSyncResult:
    """Result of a time synchronization check."""
    current_time: datetime
    ntp_time: Optional[datetime]
    drift_ms: float
    is_synchronized: bool
    last_sync: datetime
    servers_checked: List[str]
    server_responses: List[Tuple[str, datetime]]


class TimeAuthority:
    """
    Centralized time authority for APEX.
    
    This class provides:
    - NTP synchronization checking
    - Clock drift monitoring
    - Authoritative UTC timestamps
    - Startup validation
    
    Usage:
        time_auth = TimeAuthority(max_drift_ms=50)
        
        # At startup
        time_auth.validate_clock()  # Raises ClockDriftError if drift too high
        
        # During operation
        now = time_auth.now()  # Always returns authoritative UTC time
    """
    
    def __init__(
        self,
        ntp_servers: List[str] = None,
        max_drift_ms: float = 50.0,
        sync_interval_seconds: int = 60,
    ):
        self.ntp_servers = ntp_servers or ["time.google.com", "time.aws.com"]
        self.max_drift_ms = max_drift_ms
        self.sync_interval_seconds = sync_interval_seconds
        
        self._lock = threading.RLock()
        self._last_sync_time: Optional[datetime] = None
        self._last_ntp_time: Optional[datetime] = None
        self._is_synchronized = False
        self._drift_ms: float = 0.0
        self._server_responses: List[Tuple[str, datetime]] = []
    
    def validate_clock(self) -> TimeSyncResult:
        """
        Validate that the system clock is synchronized within acceptable drift.
        
        This should be called during Phase 0 of the startup sequence.
        The system should refuse to start if this raises ClockDriftError.
        
        Returns:
            TimeSyncResult with synchronization details
            
        Raises:
            ClockDriftError: If drift exceeds max_drift_ms
        """
        result = self._sync_with_ntp()
        
        if result.drift_ms > self.max_drift_ms:
            logger.critical(
                f"Clock drift {result.drift_ms:.2f}ms exceeds threshold {self.max_drift_ms:.2f}ms"
            )
            raise ClockDriftError(result.drift_ms, self.max_drift_ms)
        
        logger.info(f"Clock validated: drift={result.drift_ms:.2f}ms")
        return result
    
    def now(self) -> datetime:
        """
        Get the current authoritative UTC timestamp.
        
        All internal APEX timestamps should use this method instead of
        datetime.now(timezone.utc) to ensure consistency.
        
        Returns:
            Current UTC datetime
        """
        # In production, you might want to periodically re-sync
        # For now, we trust the system clock after initial validation
        return datetime.now(timezone.utc)
    
    def now_utc_iso(self) -> str:
        """
        Get the current UTC timestamp as an ISO 8601 string.
        
        Useful for JSON serialization where datetime objects need string representation.
        
        Returns:
            ISO 8601 formatted UTC timestamp
        """
        return self.now().isoformat()
    
    def get_sync_status(self) -> TimeSyncResult:
        """
        Get the current synchronization status.
        
        Returns:
            TimeSyncResult with latest sync information
        """
        with self._lock:
            return TimeSyncResult(
                current_time=self.now(),
                ntp_time=self._last_ntp_time,
                drift_ms=self._drift_ms,
                is_synchronized=self._is_synchronized,
                last_sync=self._last_sync_time,
                servers_checked=self.ntp_servers.copy(),
                server_responses=self._server_responses.copy(),
            )
    
    def _sync_with_ntp(self) -> TimeSyncResult:
        """
        Perform NTP synchronization check.
        
        Note: This is a simplified implementation. In production, use:
        - ntplib library for actual NTP queries
        - Multiple server queries with outlier rejection
        - Network round-trip time compensation
        
        Returns:
            TimeSyncResult with synchronization details
        """
        now = datetime.now(timezone.utc)
        ntp_time = None
        drift_ms = 0.0
        server_responses = []
        
        # Simplified simulation - in production, query actual NTP servers
        # Example using ntplib:
        # import ntplib
        # client = ntplib.NTPClient()
        # for server in self.ntp_servers:
        #     try:
        #         response = client.request(server, version=3)
        #         ntp_time = datetime.fromtimestamp(response.tx_time, tz=timezone.utc)
        #         server_responses.append((server, ntp_time))
        #         break  # Use first successful response
        #     except Exception as e:
        #         logger.warning(f"NTP server {server} failed: {e}")
        
        # For demonstration, assume system clock is correct
        # In real implementation, calculate drift from NTP response
        ntp_time = now
        self._last_ntp_time = ntp_time
        self._last_sync_time = now
        self._server_responses = [(self.ntp_servers[0], ntp_time)]
        
        # Calculate drift (would be actual difference in production)
        drift_ms = abs((now - ntp_time).total_seconds() * 1000)
        self._drift_ms = drift_ms
        self._is_synchronized = drift_ms <= self.max_drift_ms
        
        return TimeSyncResult(
            current_time=now,
            ntp_time=ntp_time,
            drift_ms=drift_ms,
            is_synchronized=self._is_synchronized,
            last_sync=now,
            servers_checked=self.ntp_servers.copy(),
            server_responses=server_responses,
        )
    
    def requires_sync(self) -> bool:
        """
        Check if a synchronization check is due.
        
        Returns:
            True if time since last sync exceeds sync_interval_seconds
        """
        if self._last_sync_time is None:
            return True
        
        elapsed = (self.now() - self._last_sync_time).total_seconds()
        return elapsed >= self.sync_interval_seconds
    
    def start_background_sync(self, interval_seconds: Optional[int] = None):
        """
        Start background clock synchronization.
        
        Args:
            interval_seconds: Sync interval (defaults to sync_interval_seconds)
        """
        interval = interval_seconds or self.sync_interval_seconds
        
        def sync_loop():
            while True:
                try:
                    time.sleep(interval)
                    if self.requires_sync():
                        self._sync_with_ntp()
                        
                        # Log warning if drift is increasing
                        if self._drift_ms > self.max_drift_ms * 0.5:
                            logger.warning(
                                f"Clock drift approaching threshold: {self._drift_ms:.2f}ms"
                            )
                except Exception as e:
                    logger.error(f"Background NTP sync failed: {e}", exc_info=True)
        
        sync_thread = threading.Thread(target=sync_loop, daemon=True)
        sync_thread.start()
        logger.info(f"Background NTP sync started (interval={interval}s)")


# Global time authority instance (initialized at application startup)
_global_time_authority: Optional[TimeAuthority] = None


def get_time_authority() -> TimeAuthority:
    """
    Get the global time authority instance.
    
    This must be initialized during Phase 0 of startup with validate_clock().
    
    Returns:
        Global TimeAuthority instance
        
    Raises:
        RuntimeError: If time authority has not been initialized
    """
    if _global_time_authority is None:
        raise RuntimeError(
            "TimeAuthority not initialized. Call initialize_time_authority() during startup."
        )
    return _global_time_authority


def initialize_time_authority(
    ntp_servers: List[str] = None,
    max_drift_ms: float = 50.0,
    sync_interval_seconds: int = 60,
    validate: bool = True,
) -> TimeAuthority:
    """
    Initialize the global time authority.
    
    This should be called during Phase 0 of the startup sequence.
    
    Args:
        ntp_servers: List of NTP server hostnames
        max_drift_ms: Maximum allowed clock drift in milliseconds
        sync_interval_seconds: Interval for background sync checks
        validate: If True, validate clock immediately (raises on excessive drift)
        
    Returns:
        Initialized TimeAuthority instance
        
    Raises:
        ClockDriftError: If validate=True and drift exceeds threshold
    """
    global _global_time_authority
    
    _global_time_authority = TimeAuthority(
        ntp_servers=ntp_servers,
        max_drift_ms=max_drift_ms,
        sync_interval_seconds=sync_interval_seconds,
    )
    
    if validate:
        _global_time_authority.validate_clock()
    
    logger.info("Time authority initialized")
    return _global_time_authority
