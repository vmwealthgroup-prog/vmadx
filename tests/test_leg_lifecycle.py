import pytest

from engine.leg_lifecycle import LegExecution, LegState


def leg():
    return LegExecution("NIFTY26DEC25000CE", "B", 65)


def test_initial_leg_is_not_submitted_and_fully_open_quantity_remains():
    item = leg()
    assert item.state is LegState.NOT_SUBMITTED
    assert item.remaining_quantity == 65


def test_submission_requires_broker_order_id():
    with pytest.raises(ValueError, match="order_id"):
        leg().transition(LegState.SUBMITTED)


def test_partial_fill_tracks_only_confirmed_quantity():
    item = leg()
    item.transition(LegState.SUBMITTED, order_id="KOTAK-1")
    item.transition(
        LegState.PARTIAL,
        broker_status="open",
        filled_quantity=25,
        average_fill_price=101.5,
    )
    assert item.filled_quantity == 25
    assert item.remaining_quantity == 40


def test_fill_quantity_cannot_regress_or_exceed_request():
    item = leg()
    item.transition(LegState.SUBMITTED, order_id="KOTAK-2")
    item.transition(LegState.PARTIAL, filled_quantity=25, average_fill_price=100)
    with pytest.raises(ValueError, match="cannot decrease"):
        item.transition(LegState.PARTIAL, filled_quantity=20, average_fill_price=100)
    with pytest.raises(ValueError, match="exceeds"):
        item.transition(LegState.CLOSED, filled_quantity=66, average_fill_price=100)


def test_unknown_state_cannot_be_resubmitted():
    item = leg()
    item.transition(LegState.UNKNOWN, error="submission timed out")
    with pytest.raises(ValueError, match="illegal leg transition"):
        item.transition(LegState.SUBMITTED, order_id="retry-must-not-happen")


def test_unknown_can_only_be_resolved_by_broker_evidence():
    item = leg()
    item.transition(LegState.UNKNOWN, error="status lookup timed out")
    item.transition(
        LegState.PARTIAL,
        order_id="KOTAK-3",
        broker_status="partially filled",
        filled_quantity=10,
        average_fill_price=99.25,
    )
    assert item.state is LegState.PARTIAL
    assert item.remaining_quantity == 55


def test_cancel_pending_can_resolve_to_partial_or_closed():
    item = leg()
    item.transition(LegState.SUBMITTED, order_id="KOTAK-4")
    item.transition(LegState.CANCEL_PENDING, broker_status="cancel pending")
    item.transition(
        LegState.PARTIAL,
        broker_status="cancelled",
        filled_quantity=15,
        average_fill_price=100,
    )
    assert item.remaining_quantity == 50


def test_closed_requires_all_requested_quantity():
    item = leg()
    item.transition(LegState.SUBMITTED, order_id="KOTAK-5")
    with pytest.raises(ValueError, match="full requested quantity"):
        item.transition(
            LegState.CLOSED,
            filled_quantity=64,
            average_fill_price=100,
        )
    item.transition(
        LegState.CLOSED,
        filled_quantity=65,
        average_fill_price=100,
    )
    with pytest.raises(ValueError, match="illegal leg transition"):
        item.transition(LegState.OPEN)


def test_record_round_trip_preserves_execution_state():
    item = leg()
    item.transition(LegState.SUBMITTED, order_id="KOTAK-6", timestamp="2026-12-15T10:00:00+05:30")
    item.transition(
        LegState.PARTIAL,
        filled_quantity=30,
        average_fill_price=101.0,
        broker_status="partially filled",
    )
    restored = LegExecution.from_dict(item.to_dict())
    assert restored.to_dict() == item.to_dict()


@pytest.mark.parametrize("side", ["BUY", "SELL", "", "X"])
def test_invalid_side_is_rejected(side):
    with pytest.raises(ValueError, match="side"):
        LegExecution("NIFTY26DEC25000CE", side, 65)


@pytest.mark.parametrize("qty", [0, -1, 1.5, True])
def test_invalid_requested_quantity_is_rejected(qty):
    with pytest.raises(ValueError, match="requested_quantity"):
        LegExecution("NIFTY26DEC25000CE", "B", qty)


def test_fill_requires_a_valid_average_price():
    item = leg()
    item.transition(LegState.SUBMITTED, order_id="KOTAK-7")
    with pytest.raises(ValueError, match="average_fill_price"):
        item.transition(LegState.PARTIAL, filled_quantity=5)


def test_order_id_cannot_change_mid_lifecycle():
    item = leg()
    item.transition(LegState.SUBMITTED, order_id="KOTAK-8")
    with pytest.raises(ValueError, match="order_id cannot change"):
        item.transition(LegState.OPEN, order_id="KOTAK-9")


@pytest.mark.parametrize("price", [0, -1, float("nan"), float("inf")])
def test_non_positive_or_non_finite_fill_price_is_rejected(price):
    item = leg()
    item.transition(LegState.SUBMITTED, order_id="KOTAK-10")
    with pytest.raises(ValueError, match="finite and positive"):
        item.transition(
            LegState.PARTIAL,
            filled_quantity=1,
            average_fill_price=price,
        )


def test_unknown_state_can_preserve_reported_fill_without_average_price():
    item = leg()
    item.transition(LegState.SUBMITTED, order_id="KOTAK-UNKNOWN")
    item.transition(
        LegState.UNKNOWN,
        filled_quantity=20,
        broker_status="complete",
        error="average price missing from broker report",
    )
    assert item.filled_quantity == 20
    assert item.remaining_quantity == 45
    assert item.average_fill_price is None
