import datetime as dt
import io

from broker.kotak_scrip_master import IST, KotakScripMaster


class FakeScripClient:
    def __init__(self):
        self.calls = []

    def scrip_master(self, exchange_segment):
        self.calls.append(exchange_segment)
        return {
            "data": {
                "filesPaths": [
                    "https://lapi.kotaksecurities.com/wso2-scripmaster/2026-12-09/transformed/nse_fo.csv"
                ]
            }
        }


def test_scrip_master_download_is_segment_specific_and_cached_daily(
    tmp_path, monkeypatch
):
    payload = (
        "pExchSeg,pSymbolName,pInstType,pOptionType,iPermittedToTrade,"
        "pSymbol,pTrdSymbol,lExpiryDate\n"
        "nse_fo,NIFTY,FUTIDX,XX,1,12345,NIFTY26DECFUT,2026-12-31\n"
    ).encode("utf-8")
    requested_urls = []

    def fake_urlopen(url, timeout):
        requested_urls.append((url, timeout))
        return io.BytesIO(payload)

    monkeypatch.setattr(
        "broker.kotak_scrip_master.urllib.request.urlopen", fake_urlopen
    )
    client = FakeScripClient()
    master = KotakScripMaster(cache_dir=tmp_path)
    morning = dt.datetime(2026, 12, 9, 10, 0, tzinfo=IST)

    first = master.load_nse_fo(client, now=morning)
    second = master.load_nse_fo(
        client, now=dt.datetime(2026, 12, 9, 11, 0, tzinfo=IST)
    )

    assert first.loc[0, "pSymbol"] == "12345"
    assert second.equals(first)
    assert client.calls == ["nse_fo"]
    assert len(requested_urls) == 1
    assert requested_urls[0][1] == 30

    # A new adapter instance reuses the same day's on-disk cache.
    disk_cached = KotakScripMaster(cache_dir=tmp_path).load_nse_fo(
        client, now=morning
    )
    assert disk_cached.equals(first)
    assert client.calls == ["nse_fo"]

    # A new IST calendar day resolves a fresh Scrip Master URL and file.
    next_day = master.load_nse_fo(
        client, now=dt.datetime(2026, 12, 10, 10, 0, tzinfo=IST)
    )
    assert next_day.loc[0, "pSymbol"] == "12345"
    assert client.calls == ["nse_fo", "nse_fo"]
