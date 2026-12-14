# VM ADX2 — Kotak Neo ADX/DI Auto-Trader (Python)

One-page dashboard and auto-trading bot. It reads NIFTY / BANKNIFTY / FINNIFTY candles, computes ADX(14), +DI, -DI and ATR(14), and **buys a CE or PE through Kotak Neo**, then manages the trade with an ATR trailing stop.

> Paper mode is the default. Real orders need **3 explicit steps**: `ALLOW_LIVE=true` in `.env` → Kotak TOTP login → click **Enable LIVE** and type `LIVE`.

## Strategy rules
| | CE (bullish) | PE (bearish) |
|---|---|---|
| Trigger | +DI crosses above −DI | −DI crosses above +DI |
| Filter | ADX between 20 and 35 **and** rising 2 candles, within 3 candles of the cross | same |
| Order | BUY ATM CE (MIS, limit at LTP+2%) | BUY ATM PE (MIS, limit at LTP+2%) |
| Initial SL | signal candle low (on spot) | signal candle high (on spot) |
| Trailing SL | after +1×ATR move, trail 2×ATR from best price | same, mirrored |
| Other exits | opposite DI cross, 15:15 square-off, manual Square off | same |
| Risk | max 3 trades/day, max daily loss ₹3000, no entry after 14:45 | same |

Everything above is editable from the dashboard. Signals use **closed candles only** (no repainting). One signal per crossover.

Why the "cross window": at the exact candle where DI lines cross, ADX is almost never rising (in testing: 0 of 155 crosses on NIFTY 5m). Allowing the ADX confirmation up to 3 candles after the cross makes the rule tradable.

## Setup (Windows)
1. Install Python 3.10–3.12 and Git.
2. Double-click `run_windows.bat` (creates venv, installs packages, copies `.env`).
3. Edit `.env` with your Kotak Neo details, restart, open http://127.0.0.1:8000

Git Bash / Linux / Mac: `./run.sh`

Manual:
```bash
python -m venv venv
venv\Scripts\activate          # Git Bash: source venv/Scripts/activate
pip install -r requirements.txt
copy .env.example .env         # Git Bash: cp .env.example .env
python app.py
```

## Kotak Neo credentials (`.env`)
| Key | Where to get it |
|---|---|
| `KOTAK_CONSUMER_KEY` | Kotak Neo app/web → Trade API → create application → token |
| `KOTAK_MOBILE_NUMBER` | Registered mobile, format `+91XXXXXXXXXX` |
| `KOTAK_UCC` | Your client code (profile page) |
| `KOTAK_MPIN` | Your 6-digit MPIN |
| `KOTAK_TOTP_SECRET` | Optional. Base32 secret shown when registering TOTP; lets the bot generate the TOTP. Otherwise type the TOTP in the dashboard. |

SDK: official `kotakneoapi` from PyPI ([Kotak-Neo/kotak-neo-python](https://github.com/Kotak-Neo/kotak-neo-python)), installed automatically from `requirements.txt`. The old `Kotak-neo-api-v2` GitHub package is archived and blocked by GitHub, so it is no longer used. If you installed it earlier, run `pip uninstall neo-api-client` first.

## Dashboard
- Status pills: Paper/LIVE, bot on/off, Kotak connected, market open
- Start / Stop / Refresh / **Square off** (kill switch)
- Kotak TOTP login, Enable LIVE (typed confirmation), Kotak positions & order book
- Live signal card: ADX, +DI, −DI, ATR, reason a signal fired or was rejected
- Price chart + ADX/DI chart, open position with stop & TSL status, P&L
- All strategy & risk settings, trade history, event log
- Trades are saved to `logs/trades.csv`, full log in `logs/bot.log`

## Backtest
```bash
python backtest.py --underlying NIFTY --tf 15m
python backtest.py --underlying BANKNIFTY --tf 5m --adx 25 --atr-mult 2.5
```
Underlying points only, before costs. Treat backtest results as a sanity check, not proof.

## Tests
```bash
pip install pytest && python -m pytest -q
```

## Safety design
- Default order type is **LIMIT at LTP ± buffer** (2%). Unfilled limit orders are cancelled: an unfilled entry is skipped, and an unfilled exit is retried with a wider LIMIT buffer. There is no MARKET-order fallback.
- Live exits retry only after Kotak confirms a terminal rejection/cancellation with zero fill; partial fills retry only the remaining quantity. A transport error, missing order number, or failed order-status lookup is treated as an **unknown submission**: the bot stops, preserves the remaining position state, and requires manual verification in Kotak. It never sends another order merely because the network failed.
- Live entry is aborted if the Kotak option lookup fails.
- Can't switch modes while a position is open.
- Dashboard binds to `127.0.0.1` only. Don't expose it to the internet.
- `.env` is git-ignored. Never commit it.

## Known limitations — read before going live
- Kotak candle-feed errors are reported explicitly; no alternate data provider is used. The stop is checked on completed candles, so a fast move can go past your stop before exit. Use 5m+ timeframes.
- Kotak response field names (`pTrdSymbol`, `pExpiryDate`, `lLotSize`, `nOrdNo`, `ordSt`, `avgPrc`) are parsed defensively. **Do one 1-lot live test** and watch `logs/bot.log`; if the format differs, adjust `broker/kotak_neo.py`.
- Lot sizes in `config.py` (NIFTY 65, BANKNIFTY 30, FINNIFTY 60) are overridden by Kotak's scrip data when logged in. Check them with the exchange.
- Paper P&L without Kotak login is an estimate (spot move × 0.5 delta).
- The PC must stay on and awake during market hours.

Options can lose 100% of premium. This is a tool, not financial advice. Paper-trade first.

## Real-time Kotak data (v2026.11.18-3)

- Live index LTP comes from **Kotak `quotes`**. Historical candles use Kotak Neo `historical_data` with an optional explicit mapping or an automatically resolved, permitted NSE index-futures token from the current Kotak NSE F&O Scrip Master. Live WebSocket index tokens are never used for historical candles.
- Click **Test Kotak data** under the credentials form to check: it shows the Nifty LTP and candle count.
- **After every `git pull` close the old server window (Ctrl+C) and run `run_windows.bat` again.** An old server keeps the old code; the page will warn you "server is old version".

## Order rules (Kotak / SEBI 2026)

- **No market orders** for retail algo trading. All entries/exits are LIMIT orders at LTP ± `limit_buffer_pct`; unfilled exits retry with a wider buffer (max 20%).
- **Static IP is mandatory** for order APIs since 1 Apr 2026. Whitelist your IP in Kotak Neo and log in from that same IP: https://www.kotakneo.com/platform/kotak-neo-trade-api/static-ip-details/ . A home connection with a changing IP will get orders rejected; a VPS with a fixed IP is recommended.


## Hardening
See [docs/HARDENING.md](docs/HARDENING.md) for the safety/risk changes, new settings, what is verified and what still needs a 1-lot live test.


## Kotak historical candle symbol configuration

Kotak's historical-data endpoint requires an `exchange_segment|instrument_token` from its current Scrip Master. An index display name or live WebSocket index token is not a historical instrument token and is never substituted.

When an explicit historical mapping is blank, VMADX2 downloads Kotak's current NSE F&O Scrip Master and selects the nearest non-expired, permitted index-futures contract for NIFTY, BANKNIFTY or FINNIFTY. The resulting historical symbol is `nse_fo|pSymbol`. The Scrip Master file is cached by IST calendar date, and the in-memory futures selection is re-evaluated each IST day so a running dashboard does not retain a previous day's contract indefinitely.

The following optional settings can override automatic resolution with an exact current Kotak mapping:

- `KOTAK_NIFTY_HISTORICAL_NEOSYMBOL`
- `KOTAK_BANKNIFTY_HISTORICAL_NEOSYMBOL`
- `KOTAK_FINNIFTY_HISTORICAL_NEOSYMBOL`

An explicit mapping takes precedence and is validated before use. Do not copy tokens from another broker or from online examples. If Kotak rejects a historical symbol with HTTP 422, VMADX2 marks it unusable and will not retry that same token during the process lifetime.

Historical requests are serialized, successful responses are cached briefly, and an HTTP 429 opens a cooldown using Kotak's `Retry-After` value when supplied (otherwise 60 seconds). The bot does not immediately retry a rate-limited request.
