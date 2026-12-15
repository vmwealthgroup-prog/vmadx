from broker.kotak_neo import KotakAPIError, KotakNeo


class FakeQuoteClient:
    def __init__(self, response=None):
        self.response = response or [{"ltp": "25123.45"}]
        self.calls = []

    def quotes(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def test_index_ltp_uses_numeric_token_learned_from_authenticated_feed():
    kotak = KotakNeo({"consumer_key": "test-key"})
    client = FakeQuoteClient()
    kotak.client = client
    kotak.logged_in = True
    kotak._index_tokens["NIFTY"] = "26000"

    assert kotak.index_ltp("NIFTY") == 25123.45
    assert client.calls == [{
        "instrument_tokens": [{
            "instrument_token": "26000",
            "exchange_segment": "nse_cm",
        }],
        "quote_type": "ltp",
    }]


def test_index_ltp_fails_closed_when_feed_token_is_missing():
    kotak = KotakNeo({})
    client = FakeQuoteClient()
    kotak.client = client
    kotak.logged_in = True

    try:
        kotak.index_ltp("NIFTY")
    except KotakAPIError as exc:
        assert "waiting for a numeric instrument token" in str(exc)
    else:
        raise AssertionError("Expected missing index token to fail closed")

    assert client.calls == []


def test_index_ltp_rejects_non_numeric_feed_token_without_quote_request():
    kotak = KotakNeo({})
    client = FakeQuoteClient()
    kotak.client = client
    kotak.logged_in = True
    kotak._index_tokens["NIFTY"] = "NIFTY"

    try:
        kotak.index_ltp("NIFTY")
    except KotakAPIError as exc:
        assert "waiting for a numeric instrument token" in str(exc)
    else:
        raise AssertionError("Expected invalid index token to fail closed")

    assert client.calls == []
