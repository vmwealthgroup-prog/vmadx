import datetime as dt

import pytest

import config
import engine.trader as trader_module
from engine.trader import IST, Trader


def qualifying_signal():
    return {
        "signal": "CE",
        "reason": "test crossover with ADX confirmation",
        "time": "2026-12-04 10:00:00+05:30",
        "price": 25000.0,
        "high": 25020.0,
        "low": 24980.0,
        "atr": 25.0,
        "bull_trend": True,
    }


def test_paper_entry_and_exit_create_completed_orders(tmp_path, monkeypatch):
    monkeypatch.setattr(trader_module, "TRADES_CSV", str(tmp_path / "trades.csv"))
    bot = Trader()

    bot.enter_position(qualifying_signal())

    assert bot.live is False
    assert bot.position is not None
    assert bot.position["mode"] == "PAPER"
    assert bot.position["order_no"].startswith("PAPER-")

    entry = bot.paper.order_status(bot.position["order_no"])
    assert entry["status"] == "complete"
    assert entry["filled_quantity"] == bot.position["qty"]

    result = bot.exit_position("test exit")
    assert result["ok"] is True
    assert bot.position is None
    assert len(bot.paper_trades) == 1
    assert bot.paper_trades[0]["mode"] == "PAPER"
    assert (tmp_path / "trades.csv").exists()


def test_tick_routes_qualifying_signal_to_paper_broker(monkeypatch):
    fixed_now = dt.datetime(2026, 12, 4, 10, 0, tzinfo=IST)
    monkeypatch.setattr(trader_module, "now_ist", lambda: fixed_now)
    bot = Trader()
    bot.kotak = type("FakeOptions", (), {
        "logged_in": True,
        "start_index_feed": lambda self, name: None,
        "find_option": lambda self, underlying, strike, opt_type, expiry="", min_days=0: {
            "trading_symbol": f"NIFTY{'10DEC26' if min_days <= 6 else '17DEC26'}{strike}{opt_type}",
            "token": str(strike), "lot_size": 65,
            "expiry_date": "2026-12-10" if min_days <= 6 else "2026-12-17"},
        "ltp": lambda self, token: 100.0 if str(token) == "26000" else 50.0
    })()
    bot.spot, bot.spot_obs_ts = 25000.0, __import__("time").time()
    monkeypatch.setattr(bot, "refresh_data", lambda: qualifying_signal())
    monkeypatch.setattr(bot, "update_spot", lambda **_kwargs: None)
    bot.four_set_eval = {"candle_time": qualifying_signal()["time"], "sets": {
        "A_CE": {"name":"Type A CE","option_type":"CE","adx_type":"A","entry_signal":True,
                 "exit_signal":False,"candle_time":qualifying_signal()["time"]}}}

    bot.tick(refresh_data=True)

    assert bot.position is None
    assert bot.strategy_positions["A_CE"]["mode"] == "PAPER"
    assert bot.strategy_positions["A_CE"]["buy_leg"]["open_qty"] == 325
    assert bot.strategy_positions["A_CE"]["sell_leg"]["open_qty"] == 325


def test_kotak_candle_error_is_reported_without_fallback(monkeypatch):
    bot = Trader()

    def fail_kotak(*_args, **_kwargs):
        raise RuntimeError("consumer key missing")

    monkeypatch.setattr(bot.kotak, "candles", fail_kotak)

    with pytest.raises(RuntimeError, match="Kotak candle feed unavailable"):
        bot._candles()

    assert bot.data_source == "KOTAK ERROR"
    assert "consumer key missing" in bot.data_note


def test_execution_defaults_to_paper_mode():
    bot = Trader()
    assert bot.live is False
    assert bot.broker() is bot.paper
