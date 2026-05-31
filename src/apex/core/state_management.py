"""
State Management and Strategic Memory

This module implements the state management system for APEX, including:
- StrategicMemory: Thread-safe portfolio state with concurrency guards
- StateSnapshot: Point-in-time state for checkpointing
- ConcurrencyGuard: Prevents race conditions in state mutations

Strategic Memory contains:
- Current positions (open trades)
- Portfolio heat (aggregate risk)
- Correlation matrix (position interdependencies)
- Realized P&L tracking
- Session state
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any, Set
from datetime import datetime, timezone
from decimal import Decimal
import threading
import logging
import copy

from .decimal_arithmetic import to_decimal, validate_numerical_policy

logger = logging.getLogger(__name__)


@dataclass
class Position:
    """Represents an open position in the portfolio."""
    position_id: str
    ticker: str
    direction: str  # "long" | "short"
    quantity: Decimal
    entry_price: Decimal
    current_price: Decimal
    unrealized_pnl: Decimal
    realized_pnl: Decimal
    stop_loss: Optional[Decimal]
    take_profit: Optional[Decimal]
    strategy_id: str
    opened_at: datetime
    updated_at: datetime
    metadata: Dict[str, Any] = field(default_factory=dict)
    
    def update_price(self, new_price: Decimal):
        """Update the current price and recalculate unrealized P&L."""
        validate_numerical_policy(new_price, "current_price", "monetary")
        self.current_price = new_price
        self.updated_at = datetime.now(timezone.utc)
        
        if self.direction == "long":
            self.unrealized_pnl = (new_price - self.entry_price) * self.quantity
        else:
            self.unrealized_pnl = (self.entry_price - new_price) * self.quantity
    
    @property
    def notional_value(self) -> Decimal:
        """Calculate the notional value of the position."""
        return abs(self.current_price * self.quantity)


@dataclass
class PortfolioState:
    """Aggregate portfolio state."""
    total_equity: Decimal
    available_cash: Decimal
    total_heat: Decimal  # Aggregate risk as fraction of portfolio
    positions_count: int
    unrealized_pnl: Decimal
    realized_pnl_session: Decimal
    realized_pnl_total: Decimal
    last_updated: datetime


@dataclass
class StateSnapshot:
    """
    Point-in-time snapshot of strategic memory state.
    
    Used for:
    - PIL warm-start after restart
    - Checkpointing during graceful shutdown
    - Debugging and forensics
    """
    snapshot_id: str
    timestamp: datetime
    portfolio_state: PortfolioState
    positions: Dict[str, Position]
    correlation_matrix: Dict[str, Dict[str, float]]
    session_metadata: Dict[str, Any]
    checksum: str  # For integrity verification
    
    @classmethod
    def compute_checksum(cls, data: dict) -> str:
        """Compute a checksum for snapshot integrity verification."""
        import hashlib
        import json
        # Create deterministic JSON representation
        canonical = json.dumps(data, sort_keys=True, default=str)
        return hashlib.sha256(canonical.encode()).hexdigest()[:16]


class ConcurrencyGuard:
    """
    Prevents race conditions during state mutations.
    
    Provides:
    - Read-write lock semantics
    - Reentrant locking for nested operations
    - Timeout-based deadlock prevention
    """
    
    def __init__(self, timeout_seconds: float = 5.0):
        self._lock = threading.RLock()
        self._readers = 0
        self._readers_cond = threading.Condition(self._lock)
        self._timeout_seconds = timeout_seconds
        self._write_lock_held = False
    
    def acquire_read(self, timeout: Optional[float] = None) -> bool:
        """Acquire a read lock (multiple readers allowed)."""
        timeout = timeout or self._timeout_seconds
        
        with self._readers_cond:
            end_time = datetime.now(timezone.utc).timestamp() + timeout
            
            while self._write_lock_held:
                remaining = end_time - datetime.now(timezone.utc).timestamp()
                if remaining <= 0:
                    logger.warning("Read lock acquisition timed out")
                    return False
                self._readers_cond.wait(timeout=remaining)
            
            self._readers += 1
            return True
    
    def release_read(self):
        """Release a read lock."""
        with self._readers_cond:
            self._readers -= 1
            if self._readers == 0:
                self._readers_cond.notify_all()
    
    def acquire_write(self, timeout: Optional[float] = None) -> bool:
        """Acquire an exclusive write lock."""
        timeout = timeout or self._timeout_seconds
        
        with self._readers_cond:
            end_time = datetime.now(timezone.utc).timestamp() + timeout
            
            while self._write_lock_held or self._readers > 0:
                remaining = end_time - datetime.now(timezone.utc).timestamp()
                if remaining <= 0:
                    logger.warning("Write lock acquisition timed out")
                    return False
                self._readers_cond.wait(timeout=remaining)
            
            self._write_lock_held = True
            return True
    
    def release_write(self):
        """Release the write lock."""
        with self._readers_cond:
            self._write_lock_held = False
            self._readers_cond.notify_all()
    
    def read_locked(self):
        """Context manager for read-locked operations."""
        return _ReadLockContext(self)
    
    def write_locked(self):
        """Context manager for write-locked operations."""
        return _WriteLockContext(self)


class _ReadLockContext:
    """Context manager for read locks."""
    def __init__(self, guard: ConcurrencyGuard):
        self._guard = guard
        self._acquired = False
    
    def __enter__(self):
        self._acquired = self._guard.acquire_read()
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._acquired:
            self._guard.release_read()
        return False


class _WriteLockContext:
    """Context manager for write locks."""
    def __init__(self, guard: ConcurrencyGuard):
        self._guard = guard
        self._acquired = False
    
    def __enter__(self):
        self._acquired = self._guard.acquire_write()
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._acquired:
            self._guard.release_write()
        return False


class StrategicMemory:
    """
    Thread-safe strategic memory for portfolio state management.
    
    This is the authoritative source for:
    - Open positions
    - Portfolio heat calculation
    - Correlation tracking
    - P&L accounting
    
    All monetary values use Decimal arithmetic (enforced by validation).
    All mutations are protected by concurrency guards.
    """
    
    def __init__(
        self,
        initial_equity: Decimal = None,
        max_heat: Decimal = None,
    ):
        self._guard = ConcurrencyGuard()
        
        # Portfolio state
        self._initial_equity = to_decimal(initial_equity) if initial_equity else Decimal('100000')
        self._max_heat = to_decimal(max_heat) if max_heat else Decimal('0.20')  # 20% max heat
        
        self._positions: Dict[str, Position] = {}
        self._correlation_matrix: Dict[str, Dict[str, float]] = {}
        self._realized_pnl_total = Decimal('0')
        self._realized_pnl_session = Decimal('0')
        
        self._session_start = datetime.now(timezone.utc)
        self._last_updated = self._session_start
        
        logger.info(f"StrategicMemory initialized with equity={self._initial_equity}")
    
    def get_portfolio_state(self) -> PortfolioState:
        """Get current aggregate portfolio state."""
        with self._guard.read_locked():
            total_unrealized = sum(
                pos.unrealized_pnl for pos in self._positions.values()
            )
            total_notional = sum(
                pos.notional_value for pos in self._positions.values()
            )
            
            # Heat = total notional / total equity
            total_heat = total_notional / self._initial_equity if self._initial_equity > 0 else Decimal('0')
            
            available_cash = self._initial_equity + self._realized_pnl_session + total_unrealized - total_notional
            
            return PortfolioState(
                total_equity=self._initial_equity + self._realized_pnl_total + total_unrealized,
                available_cash=available_cash,
                total_heat=total_heat,
                positions_count=len(self._positions),
                unrealized_pnl=total_unrealized,
                realized_pnl_session=self._realized_pnl_session,
                realized_pnl_total=self._realized_pnl_total,
                last_updated=self._last_updated,
            )
    
    def add_position(self, position: Position) -> bool:
        """
        Add a new position to the portfolio.
        
        Args:
            position: The position to add
            
        Returns:
            True if added successfully, False if position already exists
        """
        with self._guard.write_locked():
            if position.position_id in self._positions:
                logger.warning(f"Position {position.position_id} already exists")
                return False
            
            self._positions[position.position_id] = position
            self._last_updated = datetime.now(timezone.utc)
            logger.info(f"Added position {position.position_id}: {position.ticker}")
            return True
    
    def remove_position(self, position_id: str, realized_pnl: Decimal = None) -> Optional[Position]:
        """
        Remove a position from the portfolio.
        
        Args:
            position_id: ID of the position to remove
            realized_pnl: Realized P&L from closing the position
            
        Returns:
            The removed position, or None if not found
        """
        with self._guard.write_locked():
            if position_id not in self._positions:
                return None
            
            position = self._positions.pop(position_id)
            
            if realized_pnl is not None:
                validate_numerical_policy(realized_pnl, "realized_pnl", "monetary")
                self._realized_pnl_session += realized_pnl
                self._realized_pnl_total += realized_pnl
            
            self._last_updated = datetime.now(timezone.utc)
            logger.info(f"Removed position {position_id}, realized_pnl={realized_pnl}")
            return position
    
    def update_position_price(self, position_id: str, new_price: Decimal):
        """
        Update the current price for a position.
        
        Args:
            position_id: ID of the position to update
            new_price: New market price
        """
        validate_numerical_policy(new_price, "new_price", "monetary")
        
        with self._guard.write_locked():
            if position_id not in self._positions:
                logger.warning(f"Cannot update price for unknown position {position_id}")
                return
            
            self._positions[position_id].update_price(new_price)
            self._last_updated = datetime.now(timezone.utc)
    
    def get_position(self, position_id: str) -> Optional[Position]:
        """Get a specific position by ID."""
        with self._guard.read_locked():
            return self._positions.get(position_id)
    
    def get_all_positions(self) -> Dict[str, Position]:
        """Get all open positions (copy for thread safety)."""
        with self._guard.read_locked():
            return copy.deepcopy(self._positions)
    
    def can_add_position(self, required_heat: Decimal) -> bool:
        """
        Check if adding a position would exceed heat limits.
        
        Args:
            required_heat: Additional heat the position would add
            
        Returns:
            True if position can be added without exceeding heat limit
        """
        validate_numerical_policy(required_heat, "required_heat", "monetary")
        
        with self._guard.read_locked():
            current_state = self._get_portfolio_state_unlocked()
            projected_heat = current_state.total_heat + required_heat
            return projected_heat <= self._max_heat
    
    def _get_portfolio_state_unlocked(self) -> PortfolioState:
        """Get portfolio state without acquiring lock (caller must hold lock)."""
        total_unrealized = sum(
            pos.unrealized_pnl for pos in self._positions.values()
        )
        total_notional = sum(
            pos.notional_value for pos in self._positions.values()
        )
        
        total_heat = total_notional / self._initial_equity if self._initial_equity > 0 else Decimal('0')
        available_cash = self._initial_equity + self._realized_pnl_session + total_unrealized - total_notional
        
        return PortfolioState(
            total_equity=self._initial_equity + self._realized_pnl_total + total_unrealized,
            available_cash=available_cash,
            total_heat=total_heat,
            positions_count=len(self._positions),
            unrealized_pnl=total_unrealized,
            realized_pnl_session=self._realized_pnl_session,
            realized_pnl_total=self._realized_pnl_total,
            last_updated=self._last_updated,
        )
    
    def create_snapshot(self, snapshot_id: str, session_metadata: Dict[str, Any] = None) -> StateSnapshot:
        """
        Create a point-in-time snapshot of the current state.
        
        Used for checkpointing during shutdown or PIL warm-start.
        
        Args:
            snapshot_id: Unique identifier for the snapshot
            session_metadata: Additional metadata to include
            
        Returns:
            StateSnapshot with current state
        """
        with self._guard.read_locked():
            portfolio_state = self._get_portfolio_state_unlocked()
            positions_copy = copy.deepcopy(self._positions)
            correlation_copy = copy.deepcopy(self._correlation_matrix)
            
            snapshot_data = {
                'portfolio_state': {
                    'total_equity': str(portfolio_state.total_equity),
                    'total_heat': str(portfolio_state.total_heat),
                    'positions_count': portfolio_state.positions_count,
                },
                'positions_count': len(positions_copy),
            }
            
            return StateSnapshot(
                snapshot_id=snapshot_id,
                timestamp=datetime.now(timezone.utc),
                portfolio_state=portfolio_state,
                positions=positions_copy,
                correlation_matrix=correlation_copy,
                session_metadata=session_metadata or {},
                checksum=StateSnapshot.compute_checksum(snapshot_data),
            )
    
    def restore_from_snapshot(self, snapshot: StateSnapshot) -> bool:
        """
        Restore state from a snapshot.
        
        Used during startup for PIL warm-start.
        
        Args:
            snapshot: The snapshot to restore from
            
        Returns:
            True if restoration was successful
        """
        with self._guard.write_locked():
            try:
                # Verify checksum
                snapshot_data = {
                    'portfolio_state': {
                        'total_equity': str(snapshot.portfolio_state.total_equity),
                        'total_heat': str(snapshot.portfolio_state.total_heat),
                        'positions_count': snapshot.portfolio_state.positions_count,
                    },
                    'positions_count': len(snapshot.positions),
                }
                
                expected_checksum = StateSnapshot.compute_checksum(snapshot_data)
                if snapshot.checksum != expected_checksum:
                    logger.error(f"Snapshot checksum mismatch: expected {expected_checksum}, got {snapshot.checksum}")
                    return False
                
                # Restore state
                self._positions = copy.deepcopy(snapshot.positions)
                self._correlation_matrix = copy.deepcopy(snapshot.correlation_matrix)
                self._realized_pnl_session = snapshot.portfolio_state.realized_pnl_session
                self._realized_pnl_total = snapshot.portfolio_state.realized_pnl_total
                self._last_updated = snapshot.timestamp
                
                logger.info(f"Restored state from snapshot {snapshot.snapshot_id}")
                return True
                
            except Exception as e:
                logger.error(f"Failed to restore from snapshot: {e}", exc_info=True)
                return False
    
    def update_correlation(self, ticker1: str, ticker2: str, correlation: float):
        """Update correlation between two tickers."""
        with self._guard.write_locked():
            if ticker1 not in self._correlation_matrix:
                self._correlation_matrix[ticker1] = {}
            if ticker2 not in self._correlation_matrix:
                self._correlation_matrix[ticker2] = {}
            
            self._correlation_matrix[ticker1][ticker2] = correlation
            self._correlation_matrix[ticker2][ticker1] = correlation
    
    def get_correlation(self, ticker1: str, ticker2: str) -> Optional[float]:
        """Get correlation between two tickers."""
        with self._guard.read_locked():
            return self._correlation_matrix.get(ticker1, {}).get(ticker2)
