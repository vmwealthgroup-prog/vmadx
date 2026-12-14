import pandas as pd
import pytest

from broker.kotak_neo import KotakNeo


class FakeHistoricalClient:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def historical_data(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def test_kotak_historical_candles_parse_ist_and_deduplicate():
    client = FakeHistoricalClient({
        "status": "success",
        "data": {"candles": [
            ["2026-12-03T09:15:00+0530", 25000, 25020, 24990, 25010, 1000, 0],
            ["2026-12-03T09:20:00+0530", 25010, 25030, 25000, 25020, 1200, 0],
            ["2026-12-03T09:20:00+0530", 25010, 25030, 25000, 25021, 1200, 0],
        ]},
    })
    adapter = KotakNeo({"consumer_key": "test"})
    adapter.data_client = lambda: client

    df = adapter.candles(
        {"kotak": "Nifty 50", "historical_neosymbol": "nse_cm|1333"},
        "5m",
    )

    assert len(df) == 2
    assert str(df.index.tz) == "Asia/Kolkata"
    assert list(df.columns) == ["open", "high", "low", "close"]
    assert df.iloc[-1]["close"] == 25021
    assert client.calls[0]["neosymbol"] == "nse_cm|1333"


def test_kotak_historical_candle_api_error_is_reported():
    client = FakeHistoricalClient({
        "status": "ERROR",
        "fault": {"code": 422, "message": "Invalid neosymbol"},
    })
    adapter = KotakNeo({"consumer_key": "test"})
    adapter.data_client = lambda: client

    with pytest.raises(RuntimeError, match="Kotak rejected historical neosymbol"):
        adapter.candles(
            {"kotak": "Nifty 50", "historical_neosymbol": "nse_cm|1333"},
            "5m",
        )


def test_kotak_historical_symbol_auto_resolves_when_mapping_is_missing(monkeypatch):
    client = FakeHistoricalClient({
        "status": "success",
        "data": {"candles": [
            ["2026-12-03T09:15:00+0530", 25000, 25020, 24990, 25010, 1000, 0],
        ]},
    })
    adapter = KotakNeo({"consumer_key": "test"})
    adapter.data_client = lambda: client
    resolved = []
    monkeypatch.setattr(
        adapter,
        "_resolve_historical_neosymbol",
        lambda name: resolved.append(name) or "nse_fo|12345",
    )

    df = adapter.candles({"kotak": "Nifty 50"}, "5m")

    assert not df.empty
    assert resolved == ["Nifty 50"]
    assert client.calls[0]["neosymbol"] == "nse_fo|12345"

    with pytest.raises(RuntimeError, match="Expected a positive numeric instrument token"):
        adapter.candles(
            {"kotak": "Nifty 50", "historical_neosymbol": "nse_cm|Nifty 50"},
            "5m",
        )


def test_kotak_429_honors_retry_after_and_blocks_repeat_requests():
    client = FakeHistoricalClient({
        "status": "ERROR",
        "fault": {"code": 429, "message": "Rate limit exceeded"},
        "rateLimit": {"Retry-After": "120"},
    })
    adapter = KotakNeo({"consumer_key": "test"})
    adapter.data_client = lambda: client
    symbol = {"kotak": "Nifty 50", "historical_neosymbol": "nse_cm|1333"}

    with pytest.raises(RuntimeError, match="cooling down for 120s"):
        adapter.candles(symbol, "5m")
    with pytest.raises(RuntimeError, match="cooldown active"):
        adapter.candles(symbol, "5m")

    assert len(client.calls) == 1


def test_kotak_successful_historical_response_is_cached():
    client = FakeHistoricalClient({
        "status": "success",
        "data": {"candles": [
            ["2026-12-03T09:15:00+0530", 25000, 25020, 24990, 25010, 1000, 0],
        ]},
    })
    adapter = KotakNeo({"consumer_key": "test"})
    adapter.data_client = lambda: client
    symbol = {"kotak": "Nifty 50", "historical_neosymbol": "nse_cm|1333"}

    first = adapter.candles(symbol, "5m")
    second = adapter.candles(symbol, "5m")
    second.iloc[0, 0] = -1

    assert len(client.calls) == 1
    assert first.iloc[0, 0] == 25000