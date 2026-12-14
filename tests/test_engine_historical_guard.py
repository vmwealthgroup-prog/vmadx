from types import SimpleNamespace

import pytest

import config
from broker.kotak_neo import InvalidNeosymbolError
from engine.trader import Trader


def test_invalid_historical_symbol_disables_underlying(monkeypatch):
    trader = Trader.__new__(Trader)
    trader.settings = {"underlying": "NIFTY", "timeframe": "5m"}
    trader.live = False
    trader.running = False
    trader.position = None
    trader.kotak = SimpleNamespace(
        candles=lambda *args, **kwargs: (_ for _ in ()).throw(
            InvalidNeosymbolError("Kotak rejected nse_fo|12345")
        )
    )
    trader.data_source = "-"
    trader.data_note = ""

    underlying = config.UNDERLYINGS["NIFTY"]
    underlying.pop("candles_disabled", None)
    underlying.pop("candles_disabled_reason", None)

    with pytest.raises(InvalidNeosymbolError):
        trader._candles()

    assert underlying["candles_disabled"] is True
    assert "Kotak rejected nse_fo|12345" in underlying["candles_disabled_reason"]
    assert "Historical candle configuration error" in trader.data_note
    underlying.pop("candles_disabled", None)
    underlying.pop("candles_disabled_reason", None)


def test_start_preflight_disables_underlying_when_daily_validation_is_rejected():
    trader = Trader()
    underlying = config.UNDERLYINGS["NIFTY"]
    underlying.pop("candles_disabled", None)
    underlying.pop("candles_disabled_reason", None)

    def reject(*args, **kwargs):
        raise InvalidNeosymbolError("Kotak rejected the historical futures neosymbol")

    trader.kotak.validate_historical_symbol = reject
    result = trader.start()

    assert result["ok"] is False
    assert underlying["candles_disabled"] is True
    assert "Kotak rejected" in underlying["candles_disabled_reason"]
    underlying.pop("candles_disabled", None)
    underlying.pop("candles_disabled_reason", None)
