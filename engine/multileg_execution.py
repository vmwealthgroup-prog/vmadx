"""Fail-closed sequential coordinator for two-leg strategy-set entries.

This coordinator is intentionally not wired into Trader. It requires an
explicit opt-in and an injected broker, allowing deterministic fake-broker
integration tests. It never retries, auto-cancels, or auto-flattens. Any
partial/unknown outcome is persisted as requiring operator reconciliation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from math import isfinite
from typing import Callable

from broker.kotak_neo import OrderSubmissionUnknownError
from engine.leg_lifecycle import LegExecution, LegState


class ExecutionDisabled(RuntimeError):
    pass


class RecoveryRequired(RuntimeError):
    pass


@dataclass
class StrategySetExecution:
    key: str
    buy_leg: LegExecution
    sell_leg: LegExecution
    buy_limit_price: float
    sell_limit_price: float
    phase: str = "PREPARED"
    recovery_required: bool = False
    recovery_reason: str = ""
    events: list[dict] = field(default_factory=list)

    def __post_init__(self):
        for name in ("buy_limit_price", "sell_limit_price"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isfinite(float(value)) or float(value) <= 0:
                raise ValueError(f"{name} must be finite and positive")
            setattr(self, name, float(value))

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "buy_leg": self.buy_leg.to_dict(),
            "sell_leg": self.sell_leg.to_dict(),
            "buy_limit_price": self.buy_limit_price,
            "sell_limit_price": self.sell_limit_price,
            "phase": self.phase,
            "recovery_required": self.recovery_required,
            "recovery_reason": self.recovery_reason,
            "events": list(self.events),
        }


class MultiLegEntryCoordinator:
    """Submit BUY then SELL; continue only after confirmed full first-leg fill.

    Broker contract: place(symbol, qty, side, price, tag) -> order_no mapping
    and order_status(order_no, wait_seconds=...) -> normalized Kotak status dict.
    persist must durably save the complete execution snapshot or raise.
    """

    def __init__(self, broker, persist: Callable[[dict], None], *,
                 execution_enabled: bool = False, status_wait_seconds: float = 6.0):
        self.broker = broker
        self.persist = persist
        self.execution_enabled = execution_enabled
        self.status_wait_seconds = max(0.1, float(status_wait_seconds))

    def execute_entry(self, execution: StrategySetExecution) -> dict:
        if not self.execution_enabled:
            raise ExecutionDisabled("Multi-leg broker execution is disabled")
        if execution.phase != "PREPARED" or execution.recovery_required:
            raise RecoveryRequired("Execution is not in a clean PREPARED state")
        self._save(execution, "ENTRY_PREPARED")
        for name, leg, price in (("buy_leg", execution.buy_leg, execution.buy_limit_price),
                                 ("sell_leg", execution.sell_leg, execution.sell_limit_price)):
            self._submit_and_confirm(execution, name, leg, price)
            if leg.state is not LegState.CLOSED:
                if not execution.recovery_required:
                    self._require_recovery(execution,
                        f"{name} ended in {leg.state.value}; do not submit another leg")
                return execution.to_dict()
        execution.phase = "OPEN"
        self._save(execution, "ENTRY_BOTH_LEGS_CONFIRMED")
        return execution.to_dict()

    def _submit_and_confirm(self, execution, name, leg, limit_price):
        execution.phase = f"{name.upper()}_SUBMITTING"
        self._save(execution, "BEFORE_ORDER_SUBMISSION")
        try:
            response = self.broker.place(leg.symbol, leg.requested_quantity, leg.side,
                                         price=limit_price, tag=f"vmadx-{execution.key.lower()}")
        except Exception as exc:
            leg.transition(LegState.UNKNOWN, error=str(exc))
            self._require_recovery(execution, f"{name} submission outcome unknown: {exc}")
            return
        order_id = response.get("order_no") or response.get("nOrdNo") or response.get("order_id")
        if not order_id:
            leg.transition(LegState.UNKNOWN, error="Broker response contained no order ID")
            self._require_recovery(execution, f"{name} has no broker order ID")
            return
        leg.transition(LegState.SUBMITTED, order_id=str(order_id))
        self._save(execution, f"{name.upper()}_ORDER_ACKNOWLEDGED")
        try:
            status = self.broker.order_status(str(order_id), wait_seconds=self.status_wait_seconds)
        except Exception as exc:
            leg.transition(LegState.UNKNOWN, error=f"Order status lookup failed: {exc}")
            self._require_recovery(execution, f"{name} order status is unknown")
            return
        self._apply_status(leg, status)
        self._save(execution, f"{name.upper()}_STATUS_{leg.state.value}")
        if leg.state is not LegState.CLOSED:
            self._require_recovery(execution,
                f"{name} not fully filled (state={leg.state.value}, filled={leg.filled_quantity}/{leg.requested_quantity}); operator reconciliation required")

    @staticmethod
    def _apply_status(leg: LegExecution, status: dict):
        raw = str(status.get("status") or "unknown").strip().lower()
        filled = int(status.get("filled_quantity") or 0)
        price = status.get("avg_price")
        reason = status.get("reason") or ""
        order_id = leg.order_id
        if raw in {"complete", "completed", "traded"} and filled == leg.requested_quantity and price:
            leg.transition(LegState.CLOSED, order_id=order_id, broker_status=raw,
                            filled_quantity=filled, average_fill_price=float(price))
        elif raw == "rejected" and filled == 0:
            leg.transition(LegState.REJECTED, order_id=order_id, broker_status=raw, error=str(reason))
        elif raw in {"cancelled", "canceled"} and filled == 0:
            leg.transition(LegState.REJECTED, order_id=order_id, broker_status=raw, error=str(reason or "cancelled"))
        elif raw in {"open", "pending", "trigger pending", "validation pending"} and filled == 0:
            leg.transition(LegState.OPEN, order_id=order_id, broker_status=raw)
        elif 0 < filled < leg.requested_quantity and price:
            leg.transition(LegState.PARTIAL, order_id=order_id, broker_status=raw,
                            filled_quantity=filled, average_fill_price=float(price), error=str(reason))
        else:
            leg.transition(LegState.UNKNOWN, order_id=order_id, broker_status=raw,
                            filled_quantity=filled if 0 < filled <= leg.requested_quantity else leg.filled_quantity,
                            average_fill_price=float(price) if price else leg.average_fill_price,
                            error=f"Unrecognized or inconsistent broker status: {raw}")

    def _require_recovery(self, execution, reason):
        execution.phase = "RECOVERY_REQUIRED"
        execution.recovery_required = True
        execution.recovery_reason = str(reason)
        self._save(execution, "RECOVERY_REQUIRED")

    def _save(self, execution, event):
        execution.events.append({"event": event, "phase": execution.phase})
        self.persist(execution.to_dict())
