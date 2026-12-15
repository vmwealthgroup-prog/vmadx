"""
Thin, defensive wrapper around the official Kotak Neo SDK (neo_api_client).

Install:
    pip install kotakneoapi

Official SDK:
    https://github.com/Kotak-Neo/kotak-neo-python

Important:
- Live WebSocket index tokens are kept separate from historical-data tokens.
- Historical neosymbols must be explicitly configured or resolved from Kotak's
  scrip master. Search results are candidates, never silent execution mappings.
- Kotak 422 "Invalid neosymbol" invalidates the cached mapping immediately.
"""

import datetime as dt
import logging
import math
import time
import threading
from collections import deque

import pandas as pd

log = logging.getLogger("kotak")


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------

def _first(d: dict, *keys, default=None):
    for key in keys:
        if isinstance(d, dict) and d.get(key) not in (None, ""):
            return d[key]
    return default


def _rows(resp):
    """Normalize Kotak SDK list responses without hiding broker-side errors."""
    if isinstance(resp, list):
        return resp

    if not isinstance(resp, dict):
        return []

    status = str(
        _first(resp, "stat", "status", "Status", default="")
    ).strip().lower()

    if status in ("not_ok", "error", "failed", "failure"):
        detail = _first(
            resp,
            "emsg",
            "Error Message",
            "Error",
            "error",
            "message",
            default="Kotak API returned an unsuccessful response",
        )
        raise KotakAPIError(f"Kotak API error: {detail}")

    error = _first(
        resp, "Error Message", "Error", "error_message", "error"
    )
    if error not in (None, "", False):
        raise KotakAPIError(f"Kotak API error: {error}")

    for key in (
        "data",
        "message",
        "result",
        "orders",
        "orderBook",
        "order_book",
        "positions",
        "positionBook",
        "position_book",
        "records",
    ):
        value = resp.get(key)

        if isinstance(value, list):
            return value

        if isinstance(value, dict):
            rows = _rows(value)
            if rows:
                return rows

    single_record_keys = (
        "nOrdNo",
        "order_id",
        "pSymbol",
        "trading_symbol",
    )

    if any(key in resp for key in single_record_keys):
        return [resp]

    return []


def _int_or_none(value):
    try:
        return int(float(value)) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def parse_expiry(value):
    """Parse expiry values such as 25DEC2026, 25Dec2026, or 2026-12-25."""
    text = str(value or "").strip()

    if not text:
        return None

    formats = (
        "%d%b%Y",
        "%d%B%Y",
        "%Y-%m-%d",
        "%d-%b-%Y",
        "%d%b%y",
    )

    for fmt in formats:
        try:
            return dt.datetime.strptime(text.title(), fmt).date()
        except ValueError:
            continue

    return None


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class KotakAPIError(RuntimeError):
    """Generic Kotak API failure."""


class OrderSubmissionUnknownError(KotakAPIError):
    """Kotak may have accepted an order, but no reliable order ID was obtained."""


class InvalidNeosymbolError(RuntimeError):
    """Kotak rejected a neosymbol or it could not be safely resolved."""


class ExpiryRuleError(RuntimeError):
    """Expiry could not be determined or violates the minimum-days rule."""


class PositionParseError(RuntimeError):
    """Kotak positions response could not be understood."""


# ---------------------------------------------------------------------------
# Position parsing
# ---------------------------------------------------------------------------

def net_positions(rows, intraday_only: bool = True) -> dict:
    """
    Map {TRADING_SYMBOL_UPPER: net_qty} from Kotak position rows.

    Net quantity is calculated as buy quantity minus sell quantity.
    If a row cannot be understood, raise rather than guessing.
    """
    output = {}

    for row in rows or []:
        if not isinstance(row, dict):
            raise PositionParseError(
                f"Unexpected position row type: {type(row).__name__}"
            )

        symbol = _first(
            row,
            "trdSym",
            "pTrdSymbol",
            "trading_symbol",
            "sym",
        )

        if not symbol:
            raise PositionParseError(
                f"Position row without a symbol: {str(row)[:200]}"
            )

        product = str(
            _first(row, "prod", "product", default="")
        ).strip().upper()

        if intraday_only and product and product not in ("MIS", "INTRADAY"):
            continue

        buy_fields = ("flBuyQty", "cfBuyQty", "buyQty")
        sell_fields = ("flSellQty", "cfSellQty", "sellQty")

        buys = [_int_or_none(row.get(field)) for field in buy_fields]
        sells = [_int_or_none(row.get(field)) for field in sell_fields]

        if all(value is None for value in buys + sells):
            raise PositionParseError(
                f"Position row without quantity fields: {str(row)[:200]}"
            )

        net_quantity = sum(value or 0 for value in buys)
        net_quantity -= sum(value or 0 for value in sells)

        key = str(symbol).strip().upper()
        output[key] = output.get(key, 0) + net_quantity

    return output


# ---------------------------------------------------------------------------
# Kotak Neo wrapper
# ---------------------------------------------------------------------------

class KotakNeo:
    KOTAK_INTERVAL = {
        "1m": ("1min", 5),
        "5m": ("5min", 20),
        "15m": ("15min", 45),
        "30m": ("30min", 80),
        "60m": ("60min", 80),
        "1d": ("D", 170),
    }

    VALID_HISTORICAL_SEGMENTS = {
        "nse_cm",
        "nse_fo",
        "bse_cm",
        "bse_fo",
    }

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.client = None
        self.logged_in = False
        self.last_error = ""

        self._data_client = None
        self._data_key = None

        self._sym_cache = {}

        self._historical_lock = threading.RLock()
        self._historical_last_request = 0.0
        self._historical_cooldown_until = 0.0
        self._historical_cache = {}
        self._historical_symbol_cache = {}
        self._historical_symbol_cache_date = {}
        self._invalid_historical_symbols = set()

        self._historical_min_interval_sec = 1.0
        self._historical_cache_ttl_sec = 30.0

        self._feed_thread = None
        self._feed_stop = None
        self._feed_name = None

        self.feed_status = "OFF"
        self.feed_error = ""

        self.latest_index_price = None
        self.latest_index_time = None
        self.latest_index_ts = None  # time.time() of the last index tick (staleness checks)

        # Tokens learned from the authenticated live index feed.
        # These are for live streaming only; never use them automatically
        # for historical candle requests.
        self._index_tokens = {}

        self._profile_lock = threading.Lock()
        self._profile_samples = {
            "ws_tick_handler_ms": deque(maxlen=500),
            "ws_tick_interval_ms": deque(maxlen=500),
            "ltp_ms": deque(maxlen=500),
            "order_submit_ms": deque(maxlen=500),
            "order_confirm_ms": deque(maxlen=500),
            "cancel_ms": deque(maxlen=500),
        }
        self._profile_last_ws_tick = None

    # -----------------------------------------------------------------------
    # Profiling
    # -----------------------------------------------------------------------

    def _profile_add(self, name: str, duration_ms: float):
        with self._profile_lock:
            samples = self._profile_samples.get(name)

            if samples is not None:
                samples.append(float(duration_ms))

    def _profile_record(self, name: str, started: float):
        self._profile_add(
            name,
            (time.perf_counter() - started) * 1000.0,
        )

    def profile_snapshot(self) -> dict:
        with self._profile_lock:
            snapshots = {
                name: list(values)
                for name, values in self._profile_samples.items()
            }

        result = {}

        for name, values in snapshots.items():
            if not values:
                result[name] = {
                    "count": 0,
                    "last_ms": None,
                    "p50_ms": None,
                    "p95_ms": None,
                    "p99_ms": None,
                    "max_ms": None,
                }
                continue

            ordered = sorted(values)

            def percentile(p):
                index = min(
                    len(ordered) - 1,
                    max(0, math.ceil(p * len(ordered)) - 1),
                )
                return round(ordered[index], 3)

            result[name] = {
                "count": len(values),
                "last_ms": round(values[-1], 3),
                "p50_ms": percentile(0.50),
                "p95_ms": percentile(0.95),
                "p99_ms": percentile(0.99),
                "max_ms": round(ordered[-1], 3),
            }

        return result

    # -----------------------------------------------------------------------
    # Live index feed
    # -----------------------------------------------------------------------

    def _remember_index_token(self, name: str, message):
        """Remember live-feed tokens for streaming only, never historical candles."""
        if isinstance(message, dict):
            instrument_token = message.get("instrument_token")
        else:
            instrument_token = getattr(message, "instrument_token", None)

        token_text = str(instrument_token or "").strip()
        if token_text.isdigit() and int(token_text) > 0:
            self._index_tokens[name] = token_text

    def start_index_feed(self, name: str):
        """Start Kotak's authenticated SFeed index stream."""
        if not (self.client and self.logged_in):
            self.feed_status = "LOGIN REQUIRED"
            return

        if (
            self._feed_thread
            and self._feed_thread.is_alive()
            and self._feed_name == name
        ):
            return

        self.stop_index_feed()

        import asyncio

        stop_event = threading.Event()
        self._feed_stop = stop_event
        self._feed_name = name
        self.feed_status = "CONNECTING"
        self.feed_error = ""

        def worker():
            async def consume():
                from neo_api_client.websocket.feed import WsToken

                while not stop_event.is_set():
                    try:
                        async with self.client.create_websocket() as ws:
                            await ws.subscribe_index(
                                [WsToken("nse_cm", name)]
                            )

                            self.feed_status = "CONNECTED"
                            self.feed_error = ""

                            async for message in ws:
                                if stop_event.is_set():
                                    break

                                tick_started = time.perf_counter()
                                self._remember_index_token(name, message)

                                value = (
                                    message.get("last_traded_price")
                                    if isinstance(message, dict)
                                    else getattr(message, "last_traded_price", None)
                                )
                                if value not in (None, ""):
                                    self.latest_index_price = float(value)
                                    self.latest_index_ts = time.time()

                                    self.latest_index_time = (
                                        dt.datetime.now(
                                            dt.timezone(
                                                dt.timedelta(
                                                    hours=5,
                                                    minutes=30,
                                                )
                                            )
                                        ).strftime("%H:%M:%S")
                                    )

                                    tick_now = time.perf_counter()
                                    self._profile_record(
                                        "ws_tick_handler_ms",
                                        tick_started,
                                    )

                                    with self._profile_lock:
                                        previous_tick = (
                                            self._profile_last_ws_tick
                                        )
                                        self._profile_last_ws_tick = tick_now

                                        if previous_tick is not None:
                                            self._profile_samples[
                                                "ws_tick_interval_ms"
                                            ].append(
                                                (
                                                    tick_now - previous_tick
                                                ) * 1000.0
                                            )

                    except Exception as exc:
                        if not stop_event.is_set():
                            self.feed_error = str(exc)
                            self.feed_status = "RECONNECTING"
                            log.warning(
                                "Kotak index feed error: %s", exc
                            )

                    if not stop_event.is_set():
                        await asyncio.sleep(2)

                self.feed_status = "OFF"

            try:
                asyncio.run(consume())
            except Exception as exc:
                self.feed_error = str(exc)
                self.feed_status = "ERROR"
                log.exception("Kotak index feed stopped")

        self._feed_thread = threading.Thread(
            target=worker,
            name="kotak-index-feed",
            daemon=True,
        )
        self._feed_thread.start()

    def stop_index_feed(self):
        if self._feed_stop:
            self._feed_stop.set()

        if self._feed_thread and self._feed_thread.is_alive():
            self._feed_thread.join(timeout=1)

        self._feed_thread = None
        self._feed_name = None
        self.feed_status = "OFF"

    def index_quote(self):
        if self.latest_index_price is None:
            return None

        return {
            "price": self.latest_index_price,
            "time": self.latest_index_time,
            "ts": self.latest_index_ts,
            "status": self.feed_status,
            "error": self.feed_error,
        }

    # -----------------------------------------------------------------------
    # Market data
    # -----------------------------------------------------------------------

    def data_client(self):
        key = self.cfg.get("consumer_key", "")

        if not key:
            raise RuntimeError(
                "KOTAK_CONSUMER_KEY not set. Save it in the dashboard."
            )

        if self.client and self.logged_in:
            return self.client

        if self._data_client is None or self._data_key != key:
            from neo_api_client import NeoAPI

            self._data_client = NeoAPI(
                environment=self.cfg.get("environment", "prod"),
                access_token=None,
                neo_fin_key=None,
                consumer_key=key,
            )
            self._data_key = key

        return self._data_client

    def index_ltp(self, name: str) -> float | None:
        """
        Fetch an index LTP using the numeric token observed on Kotak's
        authenticated SFeed stream. Index display names such as "NIFTY"
        are valid WebSocket subscription names, not REST quote tokens.

        This token is used only for live quotes. Historical candles continue
        to use their independent NSE F&O Scrip Master resolution.
        """
        token = str(self._index_tokens.get(name, "")).strip()
        if not token.isdigit() or int(token) <= 0:
            raise KotakAPIError(
                f"Kotak index quote unavailable for {name}: waiting for a "
                "numeric instrument token from the authenticated SFeed. "
                "Log in and wait for the first index tick."
            )

        response = self.data_client().quotes(
            instrument_tokens=[
                {
                    "instrument_token": token,
                    "exchange_segment": "nse_cm",
                }
            ],
            quote_type="ltp",
        )

        rows = _rows(response)

        if not rows and isinstance(response, dict):
            rows = [response]

        for row in rows:
            value = _first(row, "ltp", "iv", "lp")

            if value not in (None, ""):
                return float(value)

        raise KotakAPIError(
            f"Kotak quote failed for {name} (token {token}): "
            f"{str(response)[:200]}"
        )

    # -----------------------------------------------------------------------
    # Historical candles
    # -----------------------------------------------------------------------

    @staticmethod
    def _retry_after_seconds(source) -> float:
        candidates = []

        if isinstance(source, dict):
            rate_limit = source.get("rateLimit")

            if isinstance(rate_limit, dict):
                candidates.append(
                    rate_limit.get("Retry-After")
                    or rate_limit.get("retry-after")
                )

        response = getattr(source, "response", None)
        headers = (
            getattr(response, "headers", None)
            or getattr(source, "headers", None)
        )

        if headers:
            candidates.append(
                headers.get("Retry-After")
                or headers.get("retry-after")
            )

        for value in candidates:
            try:
                return max(1.0, min(float(value), 900.0))
            except (TypeError, ValueError):
                continue

        return 60.0

    @staticmethod
    def _is_rate_limited(source) -> bool:
        if getattr(source, "status_code", None) == 429:
            return True

        if isinstance(source, dict):
            fault = source.get("fault")

            if isinstance(fault, dict):
                if str(fault.get("code", "")) == "429":
                    return True

        message = str(source).lower()

        return (
            "429" in message
            and ("rate" in message or "too many" in message)
        )

    @staticmethod
    def _is_invalid_neosymbol(source) -> bool:
        if not isinstance(source, dict):
            return False

        fault = source.get("fault")

        if not isinstance(fault, dict):
            return False

        return (
            str(fault.get("code", "")) == "422"
            and "invalid neosymbol" in str(fault.get("message", "")).lower()
        )

    def _validate_historical_neosymbol(self, symbol: str) -> str:
        symbol = str(symbol or "").strip()

        if "|" not in symbol:
            raise InvalidNeosymbolError(
                f"Invalid Kotak historical neosymbol: {symbol!r}. "
                "Expected format: exchange_segment|instrument_token"
            )

        segment, _, token = symbol.partition("|")

        if segment not in self.VALID_HISTORICAL_SEGMENTS:
            raise InvalidNeosymbolError(
                f"Invalid Kotak exchange segment in {symbol!r}. "
                f"Allowed: {sorted(self.VALID_HISTORICAL_SEGMENTS)}"
            )

        if not token.isdigit() or int(token) <= 0:
            raise InvalidNeosymbolError(
                f"Invalid Kotak instrument token in {symbol!r}. "
                "Expected a positive numeric instrument token."
            )

        return symbol

    def _historical_request(
        self,
        symbol: str,
        interval: str,
        from_date: str,
        to_date: str,
    ):
        """
        Make one serialized Kotak historical-data request.

        Raises InvalidNeosymbolError for a deterministic 422 Invalid neosymbol
        response so callers do not retry a permanently invalid mapping.
        """
        with self._historical_lock:
            if symbol in self._invalid_historical_symbols:
                raise InvalidNeosymbolError(
                    f"Historical neosymbol={symbol!r} was previously rejected "
                    "by Kotak; refusing to retry this mapping."
                )

            now = time.monotonic()

            if now < self._historical_cooldown_until:
                remaining = self._historical_cooldown_until - now

                raise KotakAPIError(
                    "Kotak historical API rate-limit cooldown active for "
                    f"{remaining:.0f}s; wait before retrying"
                )

            wait = (
                self._historical_min_interval_sec
                - (now - self._historical_last_request)
            )

            if wait > 0:
                time.sleep(wait)

            self._historical_last_request = time.monotonic()

            try:
                response = self.data_client().historical_data(
                    neosymbol=symbol,
                    interval=interval,
                    from_date=from_date,
                    to_date=to_date,
                )

            except Exception as exc:
                if self._is_rate_limited(exc):
                    delay = self._retry_after_seconds(exc)
                    self._historical_cooldown_until = (
                        time.monotonic() + delay
                    )

                    raise KotakAPIError(
                        "Kotak historical API returned HTTP 429; "
                        f"cooling down for {delay:.0f}s"
                    ) from exc

                raise

            if not isinstance(response, dict):
                raise KotakAPIError(
                    "Unexpected historical-data response type: "
                    f"{type(response).__name__}"
                )

            if self._is_invalid_neosymbol(response):
                self._invalid_historical_symbols.add(symbol)
                raise InvalidNeosymbolError(
                    f"Kotak rejected historical neosymbol={symbol!r}. "
                    "Resolve the instrument token from the current Kotak "
                    "scrip master; do not retry this mapping."
                )

            fault = response.get("fault")

            if not isinstance(fault, dict):
                fault = {}

            code = str(
                fault.get("code", response.get("code", ""))
            )

            if code == "429" or self._is_rate_limited(response):
                delay = self._retry_after_seconds(response)
                self._historical_cooldown_until = (
                    time.monotonic() + delay
                )

                raise KotakAPIError(
                    "Kotak historical API rate limit exceeded; "
                    f"cooling down for {delay:.0f}s"
                )

            status = str(
                _first(response, "status", "stat", default="")
            ).strip().lower()

            if status in ("error", "failed", "failure", "not_ok"):
                detail = (
                    _first(fault, "message", "code", default=None)
                    or _first(
                        response,
                        "message",
                        "emsg",
                        "error",
                        default="unsuccessful response",
                    )
                )

                raise KotakAPIError(
                    f"Kotak historical API error "
                    f"({code or status}): {detail}"
                )

            return response

    @staticmethod
    def _historical_cache_day():
        """Return the current calendar date in India Standard Time."""
        ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
        return dt.datetime.now(ist).date()

    def resolve_index_historical_neosymbol(self, index_name: str) -> str:
        """
        Resolve the nearest active NSE index-futures contract from Kotak's
        current Scrip Master. Live WebSocket tokens are never used here.
        """
        from broker.kotak_scrip_master import (
            KotakScripMaster,
            resolve_nearest_nse_future,
        )

        name = str(index_name or "").strip()
        if not name:
            raise InvalidNeosymbolError(
                "Kotak index name is missing; cannot resolve historical futures"
            )

        cache_day = self._historical_cache_day()
        cached = self._historical_symbol_cache.get(name)
        cached_day = self._historical_symbol_cache_date.get(name)
        if (
            cached
            and cached_day == cache_day
            and cached not in self._invalid_historical_symbols
        ):
            return cached
        if cached:
            self._historical_symbol_cache.pop(name, None)
            self._historical_symbol_cache_date.pop(name, None)

        try:
            if not hasattr(self, "_kotak_scrip_master"):
                self._kotak_scrip_master = KotakScripMaster()

            frame = self._kotak_scrip_master.load_nse_fo(self.data_client())
            contract = resolve_nearest_nse_future(
                frame,
                name,
                rejected_symbols=self._invalid_historical_symbols,
            )
        except Exception as exc:
            raise InvalidNeosymbolError(
                f"Unable to load or resolve Kotak NSE F&O Scrip Master "
                f"for {name!r}: {exc}"
            ) from exc

        if not contract:
            raise InvalidNeosymbolError(
                f"No active, permitted NIFTY/index futures contract found "
                f"in Kotak NSE F&O Scrip Master for {name!r}. "
                "Check the current Scrip Master and contract expiry."
            )

        neosymbol = f"nse_fo|{contract['pSymbol']}"
        if neosymbol in self._invalid_historical_symbols:
            raise InvalidNeosymbolError(
                f"Kotak previously rejected historical neosymbol "
                f"{neosymbol!r}; refusing to retry it."
            )

        self._historical_symbol_cache[name] = neosymbol
        self._historical_symbol_cache_date[name] = cache_day
        log.info(
            "Resolved Kotak historical futures: %s -> %s "
            "(trading_symbol=%s, expiry=%s)",
            name,
            neosymbol,
            contract["pTrdSymbol"],
            contract["expiry"],
        )
        return neosymbol

    def _resolve_historical_neosymbol(self, index_name: str) -> str:
        """Backward-compatible wrapper for historical futures resolution."""
        return self.resolve_index_historical_neosymbol(index_name)

    def _invalidate_historical_symbol(self, und: dict, symbol: str = ""):
        index_name = str(und.get("kotak") or "").strip()

        if index_name:
            self._historical_symbol_cache.pop(index_name, None)
            self._historical_symbol_cache_date.pop(index_name, None)

        rejected_symbol = str(symbol or "").strip()
        if rejected_symbol:
            self._invalid_historical_symbols.add(rejected_symbol)

        configured_symbol = str(
            und.get("historical_neosymbol") or ""
        ).strip()

        if configured_symbol:
            self._invalid_historical_symbols.add(configured_symbol)
            self._sym_cache.pop(configured_symbol, None)

    def candles(self, und: dict, interval: str) -> pd.DataFrame:
        """
        Fetch validated OHLC candles.

        The historical neosymbol must be either:
        1. Explicitly configured in und["historical_neosymbol"], or
        2. Safely resolved from Kotak's scrip master.

        A live WebSocket index token is never used automatically here.
        """
        with self._historical_lock:
            return self._candles_locked(und, interval)

    def _candles_locked(self, und: dict, interval: str) -> pd.DataFrame:
        kotak_interval, days = self.KOTAK_INTERVAL.get(
            interval, ("5min", 20)
        )
        today = dt.date.today()
        from_date = (today - dt.timedelta(days=days)).isoformat()
        to_date = today.isoformat()

        index_name = str(und.get("kotak") or "").strip()
        configured_symbol = str(
            und.get("historical_neosymbol") or ""
        ).strip()

        if configured_symbol:
            symbol = self._validate_historical_neosymbol(
                configured_symbol
            )
        else:
            symbol = self._resolve_historical_neosymbol(index_name)

        cache_key = (symbol, kotak_interval, from_date, to_date)
        cached = self._historical_cache.get(cache_key)

        if cached and time.monotonic() < cached[0]:
            return cached[1].copy(deep=True)

        try:
            response = self._historical_request(
                symbol=symbol,
                interval=kotak_interval,
                from_date=from_date,
                to_date=to_date,
            )

        except InvalidNeosymbolError:
            self._invalidate_historical_symbol(und, symbol=symbol)
            raise

        data = response.get("data")
        candle_rows = (
            data.get("candles")
            if isinstance(data, dict)
            else None
        )

        if not isinstance(candle_rows, list) or not candle_rows:
            raise KotakAPIError(
                f"Kotak returned no historical candles for {symbol} "
                f"({kotak_interval}, {from_date} to {to_date})"
            )

        parsed_rows = []

        for row in candle_rows:
            if isinstance(row, (list, tuple)) and len(row) >= 5:
                parsed_rows.append(row[:5])

        if not parsed_rows:
            raise KotakAPIError(
                "Kotak historical response contained no valid OHLC rows"
            )

        dataframe = pd.DataFrame(
            parsed_rows,
            columns=["t", "open", "high", "low", "close"],
        )

        timestamps = pd.to_datetime(
            dataframe.pop("t"),
            utc=True,
            errors="coerce",
        )

        dataframe.index = timestamps.dt.tz_convert("Asia/Kolkata")
        dataframe = dataframe.apply(pd.to_numeric, errors="coerce")
        dataframe = dataframe[~dataframe.index.isna()].dropna()
        dataframe = dataframe.sort_index()
        dataframe = dataframe[~dataframe.index.duplicated(keep="last")]

        if dataframe.empty:
            raise KotakAPIError(
                "Kotak returned no valid numeric OHLC candles"
            )

        invalid_prices = (
            (dataframe["high"] < dataframe["low"]).any()
            or (
                dataframe[["open", "high", "low", "close"]] <= 0
            ).any().any()
            or (
                dataframe["high"]
                < dataframe[["open", "close"]].max(axis=1)
            ).any()
            or (
                dataframe["low"]
                > dataframe[["open", "close"]].min(axis=1)
            ).any()
        )

        if invalid_prices:
            raise KotakAPIError(
                "Kotak returned invalid OHLC prices"
            )

        self._sym_cache[index_name or symbol] = symbol

        if len(self._historical_cache) >= 32:
            self._historical_cache.pop(next(iter(self._historical_cache)))

        self._historical_cache[cache_key] = (
            time.monotonic() + self._historical_cache_ttl_sec,
            dataframe.copy(deep=True),
        )

        return dataframe

    def validate_historical_symbol(self, und: dict):
        """
        Validate a configured historical symbol before starting the engine.

        Performs a small daily-candle request so a bad mapping fails early.
        """
        symbol = str(und.get("historical_neosymbol") or "").strip()

        if symbol:
            self._validate_historical_neosymbol(symbol)

        # candles() uses the explicit mapping when supplied, otherwise it
        # resolves the nearest active futures contract from Kotak Scrip Master.
        self.candles(und, "1d")

    # -----------------------------------------------------------------------
    # Authentication
    # -----------------------------------------------------------------------

    def login(self, totp: str = "") -> dict:
        try:
            from neo_api_client import NeoAPI
        except ImportError:
            return self._fail(
                "Kotak SDK not installed. Run: pip install kotakneoapi"
            )

        config = self.cfg

        required = (
            config.get("consumer_key"),
            config.get("mobile_number"),
            config.get("ucc"),
            config.get("mpin"),
        )

        if not all(required):
            return self._fail(
                "Fill KOTAK_CONSUMER_KEY, KOTAK_MOBILE_NUMBER, "
                "KOTAK_UCC and KOTAK_MPIN in .env"
            )

        if not totp and config.get("totp_secret"):
            import pyotp

            totp = pyotp.TOTP(config["totp_secret"]).now()

        if not totp:
            return self._fail(
                "Enter the 6-digit TOTP from your authenticator app"
            )

        try:
            self.client = NeoAPI(
                environment=config.get("environment", "prod"),
                access_token=None,
                neo_fin_key=None,
                consumer_key=config["consumer_key"],
            )

            login_response = self.client.totp_login(
                mobile_number=config["mobile_number"],
                ucc=config["ucc"],
                totp=totp,
            )

            if (
                isinstance(login_response, dict)
                and login_response.get("error")
            ):
                return self._fail(
                    f"TOTP login failed: {login_response['error']}"
                )

            validate_response = self.client.totp_validate(
                mpin=config["mpin"]
            )

            if (
                isinstance(validate_response, dict)
                and validate_response.get("error")
            ):
                return self._fail(
                    f"MPIN validation failed: "
                    f"{validate_response['error']}"
                )

            self.logged_in = True
            self.last_error = ""

            log.info("Kotak Neo login OK")

            return {
                "ok": True,
                "message": "Kotak Neo session active",
            }

        except Exception as exc:
            return self._fail(f"Login error: {exc}")

    def logout(self):
        self.stop_index_feed()

        try:
            if self.client:
                self.client.logout()
        except Exception:
            pass

        self.logged_in = False

    def _fail(self, message: str) -> dict:
        lowered = message.lower()

        if "login" in lowered or "fill" in lowered:
            self.logged_in = False

        self.last_error = message
        log.error(message)

        return {
            "ok": False,
            "message": message,
        }

    def _need(self):
        if not (self.client and self.logged_in):
            raise RuntimeError("Kotak Neo not logged in")

    # -----------------------------------------------------------------------
    # Instruments
    # -----------------------------------------------------------------------

    def find_option(
        self,
        underlying: str,
        strike: int,
        opt_type: str,
        expiry: str = "",
        min_days: int = 0,
        today=None,
    ) -> dict:
        """
        Return option instrument details.

        Picks the nearest expiry at least min_days away. Never guesses an
        expiry if Kotak's scrip data cannot be parsed.
        """
        self._need()

        response = self.client.search_scrip(
            exchange_segment="nse_fo",
            symbol=underlying,
            expiry=expiry or "",
            option_type=opt_type,
            strike_price=str(strike),
        )

        rows = _rows(response)

        if not rows:
            raise KotakAPIError(
                f"No option found for {underlying} {strike} {opt_type} "
                f"{expiry}: {str(response)[:300]}"
            )

        today = today or dt.datetime.now(
            dt.timezone(dt.timedelta(hours=5, minutes=30))
        ).date()

        pinned_expiry = parse_expiry(expiry) if expiry else None

        exact_rows = []

        for row in rows:
            symbol_name = str(
                _first(
                    row,
                    "pSymbolName",
                    "pSymbol_name",
                    "symbol",
                    default=underlying,
                )
            ).upper()

            if symbol_name == underlying.upper():
                exact_rows.append(row)

        candidate_rows = exact_rows or rows
        dated_candidates = []

        for row in candidate_rows:
            expiry_date = parse_expiry(
                _first(row, "pExpiryDate", "expiry", default="")
            )

            if expiry_date is None:
                expiry_date = pinned_expiry

            dated_candidates.append((expiry_date, row))

        valid_candidates = [
            (expiry_date, row)
            for expiry_date, row in dated_candidates
            if expiry_date is not None
        ]

        if not valid_candidates:
            raise ExpiryRuleError(
                "Cannot read expiry dates from Kotak scrip data. "
                "Set 'Expiry' in settings using DDMMMYYYY so the bot "
                "never guesses an expiry."
            )

        eligible = [
            (expiry_date, row)
            for expiry_date, row in valid_candidates
            if (expiry_date - today).days >= max(0, int(min_days))
        ]

        if not eligible:
            nearest_expiry = min(
                expiry_date
                for expiry_date, _ in valid_candidates
            )

            raise ExpiryRuleError(
                f"No {underlying} expiry at least {min_days} day(s) away. "
                f"Nearest expiry: {nearest_expiry.isoformat()}"
            )

        expiry_date, selected_row = min(
            eligible,
            key=lambda item: item[0],
        )

        return {
            "trading_symbol": _first(
                selected_row,
                "pTrdSymbol",
                "trading_symbol",
                "pTrdSymbolName",
            ),
            "token": str(
                _first(
                    selected_row,
                    "pSymbol",
                    "instrument_token",
                    "tok",
                    default="",
                )
            ),
            "lot_size": int(
                float(
                    _first(
                        selected_row,
                        "lLotSize",
                        "iLotSize",
                        "lot_size",
                        default=0,
                    )
                    or 0
                )
            ),
            "expiry": _first(
                selected_row,
                "pExpiryDate",
                "expiry",
                default="",
            ),
            "expiry_date": expiry_date.isoformat(),
            "dte": (expiry_date - today).days,
        }

    def ltp(self, token: str, segment: str = "nse_fo") -> float | None:
        started = time.perf_counter()

        try:
            return self._ltp_impl(token, segment)
        finally:
            self._profile_record("ltp_ms", started)

    def _ltp_impl(
        self,
        token: str,
        segment: str = "nse_fo",
    ) -> float | None:
        self._need()

        try:
            response = self.client.quotes(
                instrument_tokens=[
                    {
                        "instrument_token": token,
                        "exchange_segment": segment,
                    }
                ],
                quote_type="ltp",
            )

            rows = _rows(response)

            if not rows and isinstance(response, dict):
                rows = [response]

            for row in rows:
                value = _first(
                    row,
                    "ltp",
                    "ltP",
                    "last_traded_price",
                    "lp",
                )

                if value is not None:
                    return float(value)

        except Exception as exc:
            log.warning("LTP error: %s", exc)

        return None

    # -----------------------------------------------------------------------
    # Account views
    # -----------------------------------------------------------------------

    @staticmethod
    def _empty_ok(exc: Exception) -> bool:
        text = str(exc).lower()

        return (
            "no data" in text
            or "no record" in text
            or "no position" in text
        )

    def positions(self) -> list:
        """Return raw position-book rows; empty list when none exist."""
        self._need()

        try:
            return _rows(self.client.positions())

        except KotakAPIError as exc:
            if self._empty_ok(exc):
                return []

            raise

    def orders(self) -> list:
        """Return raw order-book rows; empty list when none exist."""
        self._need()

        try:
            return _rows(self.client.order_report())

        except KotakAPIError as exc:
            if self._empty_ok(exc):
                return []

            raise

    # -----------------------------------------------------------------------
    # Orders
    # -----------------------------------------------------------------------

    def place(
        self,
        trading_symbol: str,
        qty: int,
        side: str,
        price: float | None = None,
        tag: str = "vmadx2",
    ) -> dict:
        started = time.perf_counter()

        try:
            return self._place_impl(
                trading_symbol,
                qty,
                side,
                price,
                tag,
            )
        finally:
            self._profile_record("order_submit_ms", started)

    def _place_impl(
        self,
        trading_symbol: str,
        qty: int,
        side: str,
        price: float | None = None,
        tag: str = "vmadx2",
    ) -> dict:
        """
        Place an intraday MIS limit order on NSE F&O.

        Market orders are intentionally not allowed for retail algo trading.
        """
        self._need()

        if not (price and price > 0):
            raise RuntimeError(
                "Limit price required. Market orders are not allowed "
                "for retail algo trading."
            )

        try:
            response = self.client.place_order(
                exchange_segment="nse_fo",
                product="MIS",
                price=f"{price:.2f}",
                order_type="L",
                quantity=str(int(qty)),
                validity="DAY",
                trading_symbol=trading_symbol,
                transaction_type=side,
                amo="NO",
                disclosed_quantity="0",
                trigger_price="0",
                tag=tag,
            )
        except Exception as exc:
            # A transport error does not prove Kotak rejected the order. It may
            # have accepted it before the response was lost; never auto-resubmit.
            raise OrderSubmissionUnknownError(
                f"Kotak order submission outcome is unknown for "
                f"{side} {trading_symbol} x{qty}: {exc}"
            ) from exc

        log.info(
            "place_order %s %s x%s @ %s -> %s",
            side,
            trading_symbol,
            qty,
            price,
            response,
        )

        order_number = _first(
            response if isinstance(response, dict) else {},
            "nOrdNo",
            "order_id",
            "orderId",
        )

        if not order_number:
            raise OrderSubmissionUnknownError(
                f"Kotak returned no order number for {side} {trading_symbol} "
                f"x{qty}; submission outcome is unknown: {str(response)[:300]}"
            )

        return {
            "order_no": str(order_number),
            "raw": response,
        }

    def cancel(self, order_no: str) -> dict:
        started = time.perf_counter()

        try:
            return self._cancel_impl(order_no)
        finally:
            self._profile_record("cancel_ms", started)

    def _cancel_impl(self, order_no: str) -> dict:
        self._need()

        response = self.client.cancel_order(order_id=str(order_no))

        log.info("cancel_order %s -> %s", order_no, response)

        if isinstance(response, dict):
            return response

        return {"raw": response}

    def order_status(
        self,
        order_no: str,
        wait_seconds: float = 6.0,
    ) -> dict:
        started = time.perf_counter()

        try:
            return self._order_status_impl(order_no, wait_seconds)
        finally:
            self._profile_record("order_confirm_ms", started)

    def _order_status_impl(
        self,
        order_no: str,
        wait_seconds: float = 6.0,
    ) -> dict:
        """
        Poll Kotak order book and return status, fill quantity and
        average price.
        """
        self._need()

        deadline = time.time() + wait_seconds

        last_status = {
            "status": "unknown",
            "avg_price": None,
            "reason": "",
            "quantity": None,
            "filled_quantity": None,
            "unfilled_quantity": None,
        }

        while time.time() < deadline:
            try:
                for row in _rows(self.client.order_report()):
                    row_order_number = str(
                        _first(
                            row,
                            "nOrdNo",
                            "order_id",
                            default="",
                        )
                    )

                    if row_order_number != str(order_no):
                        continue

                    status = str(
                        _first(
                            row,
                            "ordSt",
                            "status",
                            default="unknown",
                        )
                    ).strip().lower()

                    def number(*keys):
                        value = _first(row, *keys)

                        try:
                            return (
                                int(float(value))
                                if value not in (None, "")
                                else None
                            )
                        except (TypeError, ValueError):
                            return None

                    average_price = _first(
                        row,
                        "avgPrc",
                        "avg_price",
                    )

                    last_status = {
                        "status": status,
                        "avg_price": (
                            float(average_price)
                            if average_price not in (None, "")
                            else None
                        ),
                        "reason": _first(
                            row,
                            "rejRsn",
                            "rejection_reason",
                            default="",
                        ),
                        "quantity": number(
                            "qty",
                            "quantity",
                            "orderQty",
                        ),
                        "filled_quantity": number(
                            "fldQty",
                            "filled_quantity",
                            "filledQty",
                        ),
                        "unfilled_quantity": number(
                            "unFldSz",
                            "unfilled_quantity",
                            "unfilledQty",
                        ),
                    }

                    if status in (
                        "complete",
                        "completed",
                        "traded",
                        "rejected",
                        "cancelled",
                    ):
                        return last_status

            except Exception as exc:
                log.warning("order_report error: %s", exc)

            time.sleep(1.0)

        return last_status