"""Fail-closed per-leg execution lifecycle primitives.

This module is deliberately broker-agnostic. It does not submit, cancel, or
retry orders. Trader integration must persist each LegExecution and reconcile
UNKNOWN states against the broker before any further action.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import Enum
from math import isfinite
from typing import Optional


class LegState(str, Enum):
    NOT_SUBMITTED = "NOT_SUBMITTED"
    SUBMITTED = "SUBMITTED"
    OPEN = "OPEN"
    PARTIAL = "PARTIAL"
    CANCEL_PENDING = "CANCEL_PENDING"
    CLOSED = "CLOSED"
    UNKNOWN = "UNKNOWN"
    REJECTED = "REJECTED"


_ALLOWED_TRANSITIONS = {
    LegState.NOT_SUBMITTED: {LegState.SUBMITTED, LegState.REJECTED, LegState.UNKNOWN},
    LegState.SUBMITTED: {
        LegState.OPEN, LegState.PARTIAL, LegState.CANCEL_PENDING,
        LegState.CLOSED, LegState.UNKNOWN, LegState.REJECTED,
    },
    LegState.OPEN: {
        LegState.PARTIAL, LegState.CANCEL_PENDING, LegState.CLOSED,
        LegState.UNKNOWN,
    },
    LegState.PARTIAL: {
        LegState.PARTIAL, LegState.CANCEL_PENDING, LegState.CLOSED,
        LegState.UNKNOWN,
    },
    LegState.CANCEL_PENDING: {
        LegState.PARTIAL, LegState.CLOSED, LegState.UNKNOWN,
    },
    # UNKNOWN can only be resolved by broker evidence. It cannot be resubmitted.
    LegState.UNKNOWN: {
        LegState.OPEN, LegState.PARTIAL, LegState.CLOSED, LegState.REJECTED,
    },
    LegState.CLOSED: set(),
    LegState.REJECTED: set(),
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class LegExecution:
    """Persistable execution record for one option leg."""

    symbol: str
    side: str
    requested_quantity: int
    state: LegState = LegState.NOT_SUBMITTED
    filled_quantity: int = 0
    average_fill_price: Optional[float] = None
    order_id: Optional[str] = None
    broker_status: Optional[str] = None
    submitted_at: Optional[str] = None
    updated_at: str = ""
    last_error: Optional[str] = None

    def __post_init__(self) -> None:
        self.symbol = str(self.symbol).strip()
        self.side = str(self.side).strip().upper()
        if not self.symbol:
            raise ValueError("symbol is required")
        if self.side not in {"B", "S"}:
            raise ValueError("side must be 'B' or 'S'")
        if isinstance(self.requested_quantity, bool) or int(self.requested_quantity) <= 0:
            raise ValueError("requested_quantity must be a positive integer")
        if int(self.requested_quantity) != self.requested_quantity:
            raise ValueError("requested_quantity must be an integer")
        self.requested_quantity = int(self.requested_quantity)
        self.state = LegState(self.state)
        if self.updated_at == "":
            self.updated_at = _utc_now()
        self._validate_fill(self.filled_quantity, self.average_fill_price, require_price=self.state is not LegState.UNKNOWN)

    @staticmethod
    def _validate_fill(quantity: int, price: Optional[float], *, require_price: bool = True) -> None:
        if isinstance(quantity, bool) or int(quantity) != quantity or int(quantity) < 0:
            raise ValueError("filled_quantity must be a non-negative integer")
        if price is not None and (not isfinite(float(price)) or float(price) <= 0):
            raise ValueError("average_fill_price must be finite and positive when supplied")
        if require_price and int(quantity) > 0 and price is None:
            raise ValueError("average_fill_price is required when quantity is filled")

    @property
    def remaining_quantity(self) -> int:
        return self.requested_quantity - self.filled_quantity

    def transition(
        self,
        new_state: LegState | str,
        *,
        order_id: Optional[str] = None,
        broker_status: Optional[str] = None,
        filled_quantity: Optional[int] = None,
        average_fill_price: Optional[float] = None,
        error: Optional[str] = None,
        timestamp: Optional[str] = None,
    ) -> dict:
        """Apply broker evidence; reject illegal or quantity-regressing updates."""
        target = LegState(new_state)
        if target not in _ALLOWED_TRANSITIONS[self.state]:
            raise ValueError(
                f"illegal leg transition: {self.state.value} -> {target.value}"
            )

        next_order_id = str(order_id).strip() if order_id is not None else self.order_id
        if self.order_id and next_order_id and next_order_id != self.order_id:
            raise ValueError("broker order_id cannot change within one order lifecycle")
        next_filled = self.filled_quantity if filled_quantity is None else filled_quantity
        next_price = (
            self.average_fill_price
            if average_fill_price is None and next_filled == self.filled_quantity
            else average_fill_price
        )
        self._validate_fill(next_filled, next_price, require_price=target is not LegState.UNKNOWN)

        if int(next_filled) < self.filled_quantity:
            raise ValueError("filled_quantity cannot decrease")
        if int(next_filled) > self.requested_quantity:
            raise ValueError("filled_quantity exceeds requested_quantity")
        if target == LegState.SUBMITTED and not next_order_id:
            raise ValueError("SUBMITTED requires a confirmed broker order_id")
        if target in {LegState.OPEN, LegState.PARTIAL, LegState.CLOSED} and not next_order_id:
            raise ValueError(f"{target.value} requires a broker order_id")
        if target == LegState.PARTIAL and not (0 < int(next_filled) < self.requested_quantity):
            raise ValueError("PARTIAL requires a fill strictly between zero and requested quantity")
        if target == LegState.CLOSED and int(next_filled) != self.requested_quantity:
            raise ValueError("CLOSED requires the full requested quantity to be filled")
        if target == LegState.OPEN and int(next_filled) != 0:
            raise ValueError("OPEN requires zero filled quantity")
        if target == LegState.REJECTED and int(next_filled) != 0:
            raise ValueError("REJECTED cannot contain fills; use PARTIAL/CLOSED if any quantity filled")

        self.state = target
        self.order_id = next_order_id
        self.broker_status = broker_status
        self.filled_quantity = int(next_filled)
        self.average_fill_price = float(next_price) if next_price is not None else None
        self.last_error = str(error) if error else None
        self.updated_at = timestamp or _utc_now()
        if target == LegState.SUBMITTED and self.submitted_at is None:
            self.submitted_at = self.updated_at
        return self.to_dict()

    def to_dict(self) -> dict:
        result = asdict(self)
        result["state"] = self.state.value
        result["remaining_quantity"] = self.remaining_quantity
        return result

    @classmethod
    def from_dict(cls, data: dict) -> "LegExecution":
        values = dict(data)
        values.pop("remaining_quantity", None)
        return cls(**values)
