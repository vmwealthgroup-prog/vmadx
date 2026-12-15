import pytest
from broker.kotak_neo import OrderSubmissionUnknownError
from engine.leg_lifecycle import LegExecution, LegState
from engine.multileg_execution import ExecutionDisabled, MultiLegEntryCoordinator, StrategySetExecution

def make_execution():
    return StrategySetExecution("A_CE", LegExecution("NIFTY26DEC26000CE", "B", 65),
                                LegExecution("NIFTY02JAN25200CE", "S", 65), 101.0, 49.5)

class FakeBroker:
    def __init__(self, statuses=None, place_error=None, missing_order_id=False):
        self.statuses = list(statuses or [])
        self.place_error = place_error
        self.missing_order_id = missing_order_id
        self.calls = []
    def place(self, symbol, qty, side, price=None, tag=""):
        self.calls.append(("place", symbol, qty, side))
        if self.place_error: raise self.place_error
        if self.missing_order_id: return {}
        count = sum(1 for item in self.calls if item[0] == "place")
        return {"order_no": f"FAKE-{count}"}
    def order_status(self, order_no, wait_seconds=6.0):
        self.calls.append(("status", order_no))
        return self.statuses.pop(0)

def full():
    return {"status": "complete", "filled_quantity": 65, "avg_price": 100.0, "reason": ""}

def test_execution_disabled_by_default_and_never_calls_broker():
    broker = FakeBroker()
    with pytest.raises(ExecutionDisabled): MultiLegEntryCoordinator(broker, lambda _: None).execute_entry(make_execution())
    assert broker.calls == []

def test_two_legs_submit_sequentially_only_after_first_full_fill():
    broker = FakeBroker([full(), full()]); saved = []
    result = MultiLegEntryCoordinator(broker, saved.append, execution_enabled=True).execute_entry(make_execution())
    assert result["phase"] == "OPEN"
    assert result["buy_leg"]["state"] == LegState.CLOSED.value
    assert result["sell_leg"]["state"] == LegState.CLOSED.value
    assert [x[0] for x in broker.calls] == ["place", "status", "place", "status"]
    assert saved[0]["phase"] == "PREPARED" and saved[-1]["phase"] == "OPEN"

def test_first_leg_partial_fill_stops_before_second_leg():
    broker = FakeBroker([{"status":"partially filled","filled_quantity":20,"avg_price":101.0}])
    result = MultiLegEntryCoordinator(broker, lambda _: None, execution_enabled=True).execute_entry(make_execution())
    assert result["phase"] == "RECOVERY_REQUIRED" and result["buy_leg"]["state"] == LegState.PARTIAL.value
    assert len([x for x in broker.calls if x[0] == "place"]) == 1

def test_unknown_submission_outcome_never_resubmits_or_submits_second_leg():
    broker = FakeBroker(place_error=OrderSubmissionUnknownError("timeout after send"))
    result = MultiLegEntryCoordinator(broker, lambda _: None, execution_enabled=True).execute_entry(make_execution())
    assert result["buy_leg"]["state"] == LegState.UNKNOWN.value
    assert result["phase"] == "RECOVERY_REQUIRED"
    assert len([x for x in broker.calls if x[0] == "place"]) == 1

def test_missing_order_id_is_unknown_and_stops():
    broker = FakeBroker(missing_order_id=True)
    result = MultiLegEntryCoordinator(broker, lambda _: None, execution_enabled=True).execute_entry(make_execution())
    assert result["buy_leg"]["state"] == LegState.UNKNOWN.value
    assert len([x for x in broker.calls if x[0] == "place"]) == 1

def test_second_leg_rejection_flags_first_leg_as_exposed_for_operator_recovery():
    broker = FakeBroker([full(), {"status":"rejected","filled_quantity":0,"avg_price":None,"reason":"margin"}])
    result = MultiLegEntryCoordinator(broker, lambda _: None, execution_enabled=True).execute_entry(make_execution())
    assert result["buy_leg"]["state"] == LegState.CLOSED.value
    assert result["sell_leg"]["state"] == LegState.REJECTED.value
    assert result["recovery_required"] is True and "operator reconciliation" in result["recovery_reason"]
    assert result["recovery_reason"].startswith("sell_leg not fully filled")

def test_open_order_timeout_is_not_assumed_filled_or_cancelled():
    broker = FakeBroker([{"status":"open","filled_quantity":0,"avg_price":None,"reason":""}])
    result = MultiLegEntryCoordinator(broker, lambda _: None, execution_enabled=True).execute_entry(make_execution())
    assert result["buy_leg"]["state"] == LegState.OPEN.value and result["phase"] == "RECOVERY_REQUIRED"
    assert len([x for x in broker.calls if x[0] == "place"]) == 1

def test_persistence_failure_before_submission_prevents_broker_call():
    broker = FakeBroker()
    def fail(_): raise OSError("disk full")
    with pytest.raises(OSError, match="disk full"):
        MultiLegEntryCoordinator(broker, fail, execution_enabled=True).execute_entry(make_execution())
    assert broker.calls == []



def test_full_fill_without_average_price_is_unknown_and_quantity_is_retained():
    broker = FakeBroker([{"status":"complete","filled_quantity":65,"avg_price":None,"reason":""}])
    result = MultiLegEntryCoordinator(broker, lambda _: None, execution_enabled=True).execute_entry(make_execution())
    assert result["buy_leg"]["state"] == LegState.UNKNOWN.value
    assert result["buy_leg"]["filled_quantity"] == 65
    assert result["phase"] == "RECOVERY_REQUIRED"
    assert len([x for x in broker.calls if x[0] == "place"]) == 1
