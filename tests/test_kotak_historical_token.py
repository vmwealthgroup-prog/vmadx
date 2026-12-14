import datetime as dt

import pandas as pd
import pytest

from broker.kotak_neo import KotakNeo, InvalidNeosymbolError


def future_frame(token="12345", expiry="2026-12-31"):
    return pd.DataFrame([{
        "pExchSeg": "nse_fo",
        "pSymbolName": "NIFTY",
        "pInstType": "FUTIDX",
        "pOptionType": "XX",
        "iPermittedToTrade": "1",
        "pSymbol": token,
        "pTrdSymbol": "NIFTY26DECFUT",
        "lExpiryDate": expiry,
    }])


class FakeMaster:
    def __init__(self, frame):
        self.frame = frame
        self.calls = 0

    def load_nse_fo(self, client):
        self.calls += 1
        return self.frame


def fake_candles(symbol, interval, from_date, to_date):
    assert symbol == "nse_fo|12345"
    return {
        "status": "success",
        "data": {
            "candles": [
                ["2026-12-07T09:15:00+0530", 24000, 24010, 23990, 24005],
            ]
        },
    }


def test_index_feed_token_is_never_used_for_historical_candles(monkeypatch):
    adapter = KotakNeo({})
    adapter._index_tokens["Nifty 50"] = "26000"
    adapter._kotak_scrip_master = FakeMaster(future_frame())
    monkeypatch.setattr(adapter, "data_client", lambda: object())
    monkeypatch.setattr(adapter, "_historical_request", fake_candles)

    candles = adapter.candles(
        {"kotak": "Nifty 50", "historical_neosymbol": ""},
        "5m",
    )

    assert not candles.empty
    assert adapter._historical_symbol_cache["Nifty 50"] == "nse_fo|12345"
    assert adapter._index_tokens["Nifty 50"] == "26000"


def test_explicit_historical_symbol_takes_precedence(monkeypatch):
    adapter = KotakNeo({})

    def fail_if_search_called():
        raise AssertionError("Automatic Scrip Master resolution must not run")

    adapter.data_client = fail_if_search_called
    requested = {}

    def fake_historical_request(**kwargs):
        requested.update(kwargs)
        return {
            "status": "success",
            "data": {"candles": [
                ["2026-12-07T09:15:00+0530", 24000, 24010, 23990, 24005],
            ]},
        }

    monkeypatch.setattr(adapter, "_historical_request", fake_historical_request)

    adapter.candles(
        {"kotak": "Nifty 50", "historical_neosymbol": "nse_fo|12345"},
        "5m",
    )

    assert requested["symbol"] == "nse_fo|12345"


def test_missing_mapping_automatically_resolves_nearest_future(monkeypatch):
    adapter = KotakNeo({})
    monkeypatch.setattr(adapter, "data_client", lambda: object())
    master = FakeMaster(future_frame())
    adapter._kotak_scrip_master = master

    assert adapter._resolve_historical_neosymbol("Nifty 50") == "nse_fo|12345"
    assert master.calls == 1


def test_auto_resolved_future_cache_refreshes_each_ist_day(monkeypatch):
    adapter = KotakNeo({})
    master = FakeMaster(future_frame(token="12345"))
    adapter._kotak_scrip_master = master
    monkeypatch.setattr(adapter, "data_client", lambda: object())
    day = [dt.date(2026, 12, 9)]
    monkeypatch.setattr(adapter, "_historical_cache_day", lambda: day[0])

    assert adapter._resolve_historical_neosymbol("NIFTY") == "nse_fo|12345"
    assert adapter._resolve_historical_neosymbol("NIFTY") == "nse_fo|12345"
    assert master.calls == 1

    master.frame = future_frame(token="67890")
    day[0] = dt.date(2026, 12, 10)

    assert adapter._resolve_historical_neosymbol("NIFTY") == "nse_fo|67890"
    assert master.calls == 2


def test_rejected_futures_mapping_is_not_reused(monkeypatch):
    adapter = KotakNeo({})
    adapter._kotak_scrip_master = FakeMaster(future_frame())
    monkeypatch.setattr(adapter, "data_client", lambda: object())

    monkeypatch.setattr(
        adapter,
        "_historical_request",
        lambda **kwargs: (
            (_ for _ in ()).throw(
                InvalidNeosymbolError(
                    f"Kotak rejected historical neosymbol={kwargs['symbol']!r}"
                )
            )
        ),
    )

    with pytest.raises(InvalidNeosymbolError):
        adapter.candles(
            {"kotak": "Nifty 50", "historical_neosymbol": ""},
            "5m",
        )

    with pytest.raises(InvalidNeosymbolError, match="No active"):
        adapter._resolve_historical_neosymbol("Nifty 50")

    assert "nse_fo|12345" in adapter._invalid_historical_symbols
