"""Kotak NSE F&O scrip-master download, daily cache and futures selection."""
import datetime as dt
import io
import os
import urllib.request
from pathlib import Path

import pandas as pd

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
NSE_FO_EXPIRY_EPOCH_OFFSET = 315511200


def canonical_index(name):
    value = str(name or "").strip().upper().replace(" ", "").replace("_", "")
    aliases = {
        "NIFTY": "NIFTY", "NIFTY50": "NIFTY",
        "BANKNIFTY": "BANKNIFTY", "NIFTYBANK": "BANKNIFTY",
        "FINNIFTY": "FINNIFTY", "NIFTYFIN": "FINNIFTY",
        "MIDCPNIFTY": "MIDCPNIFTY", "NIFTYMIDSELECT": "MIDCPNIFTY",
    }
    return aliases.get(value, value)


def parse_nse_fo_expiry(value):
    text = str(value or "").strip()
    if not text or text in ("-1", "-1.0", "0", "0.0"):
        return None
    try:
        number = float(text)
        if number > 0:
            return dt.datetime.fromtimestamp(
                int(number) + NSE_FO_EXPIRY_EPOCH_OFFSET, tz=IST
            ).date()
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    for fmt in ("%Y-%m-%d", "%d%b%Y", "%d%B%Y", "%d-%b-%Y", "%d%b%y"):
        try:
            return dt.datetime.strptime(text.title(), fmt).date()
        except ValueError:
            continue
    return None


def resolve_nearest_nse_future(frame, index_name, today=None, rejected_symbols=None):
    """Return the nearest active NSE index-futures row, or None if unavailable."""
    canonical = canonical_index(index_name)
    today = today or dt.datetime.now(IST).date()
    rejected_symbols = set(rejected_symbols or ())
    if frame is None or frame.empty:
        return None

    data = frame.copy()
    data.columns = [str(column).strip() for column in data.columns]
    rows = []
    for row in data.to_dict("records"):
        exchange = str(row.get("pExchSeg", "")).strip().lower()
        symbol_name = canonical_index(row.get("pSymbolName", ""))
        instrument_type = str(row.get("pInstType", "")).strip().upper()
        option_type = str(row.get("pOptionType", "")).strip().upper()
        token = str(row.get("pSymbol", "")).strip()
        token = token[:-2] if token.endswith(".0") else token
        trading_symbol = str(row.get("pTrdSymbol", "")).strip()
        permitted = str(row.get("iPermittedToTrade", "")).strip().upper()

        if exchange != "nse_fo" or symbol_name != canonical:
            continue
        if instrument_type and instrument_type not in ("FUTIDX", "FUT"):
            continue
        if option_type and option_type not in ("XX", "FUT"):
            continue
        if instrument_type not in ("FUTIDX", "FUT") and option_type not in ("XX", "FUT"):
            continue
        # Historical candle eligibility is separate from live-order permission.
        # Kotak index futures may carry iPermittedToTrade="0" in the scrip master.
        # Accept only known flag values; fail closed for blank or unknown values.
        if permitted not in ("0", "1", "1.0", "Y", "YES", "TRUE"):
            continue
        if not token.isdigit() or int(token) <= 0 or not trading_symbol:
            continue

        expiry = parse_nse_fo_expiry(row.get("lExpiryDate", ""))
        if expiry is None:
            expiry = parse_nse_fo_expiry(row.get("pExpiryDate", ""))
        if expiry is None or expiry < today:
            continue

        neosymbol = f"nse_fo|{token}"
        if neosymbol in rejected_symbols:
            continue
        rows.append({
            "pSymbol": token,
            "pTrdSymbol": trading_symbol,
            "pExchSeg": exchange,
            "expiry": expiry,
        })

    if not rows:
        return None
    rows.sort(key=lambda item: (item["expiry"], item["pTrdSymbol"], item["pSymbol"]))
    return rows[0]


class KotakScripMaster:
    """Downloads the exact URL returned by Kotak and caches intraday/post-close files separately."""

    def __init__(self, cache_dir=None):
        self.cache_dir = Path(cache_dir or (
            Path.home() / ".vmadx2" / "kotak_scrip_master"
        ))
        self._memory = {}

    @staticmethod
    def _file_url(response):
        if isinstance(response, str):
            url = response.strip()
            if url:
                return url
        if isinstance(response, dict):
            data = response.get("data") if isinstance(response.get("data"), dict) else response
            paths = data.get("filesPaths", []) if isinstance(data, dict) else []
            for url in paths:
                if "nse_fo" in str(url).lower():
                    return str(url)
        if isinstance(response, (list, tuple)):
            for url in response:
                if "nse_fo" in str(url).lower():
                    return str(url)
        raise RuntimeError(
            f"Kotak Scrip Master did not return an nse_fo CSV URL: {str(response)[:300]}"
        )

    def load_nse_fo(self, client, force_refresh=False, now=None):
        now = now or dt.datetime.now(IST)
        today = now.date()
        after_close = now.time() >= dt.time(15, 35)
        cache_key = (today.isoformat(), after_close)
        if not force_refresh and cache_key in self._memory:
            return self._memory[cache_key].copy(deep=True)

        suffix = "postclose" if after_close else "intraday"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        cache_path = self.cache_dir / f"nse_fo_{today.isoformat()}_{suffix}.csv"

        if cache_path.exists() and not force_refresh:
            frame = pd.read_csv(cache_path, dtype=str, keep_default_na=False)
        else:
            url = self._file_url(client.scrip_master(exchange_segment="nse_fo"))
            if not url.lower().startswith("https://") or "nse_fo" not in url.lower():
                raise RuntimeError("Kotak returned an unexpected NSE F&O Scrip Master URL")
            with urllib.request.urlopen(url, timeout=30) as response:
                payload = response.read()
            if not payload:
                raise RuntimeError("Kotak NSE F&O Scrip Master CSV was empty")
            frame = pd.read_csv(io.BytesIO(payload), dtype=str, keep_default_na=False)
            temp_path = cache_path.with_suffix(".csv.tmp")
            frame.to_csv(temp_path, index=False)
            os.replace(temp_path, cache_path)

        frame.columns = [str(column).strip() for column in frame.columns]
        self._memory[cache_key] = frame.copy(deep=True)
        return frame
