# VMADX — Four independent NIFTY ADX spread strategies

VMADX reads completed NIFTY 50 five-minute candles from Kotak Neo, calculates Wilder ADX(14), +DI and −DI, and evaluates four independent option-spread strategy sets. Each set has its own position, entry/exit state, profit lock and re-entry history.

**Execution is PAPER-only.** Kotak Neo is used for market data and option-instrument lookup. The four-set short-option lifecycle is not enabled for real orders. The dashboard deliberately blocks LIVE mode.

## Four strategy sets

| Set | Entry ADX pattern on last completed candle T | DI filter | Option legs |
|---|---|---|---|
| Type A CE | ADX(T) > 40; ADX(T) < ADX(T−1); ADX(T−1) > ADX(T−2) | +DI > −DI | Buy current eligible expiry CE at ATM + 1000; sell next later expiry CE at ATM + 200 |
| Type B CE | 20 ≤ ADX(T) ≤ 30; ADX(T) > ADX(T−1); ADX(T−1) < ADX(T−2) | −DI > +DI | Same CE legs |
| Type A PE | Same Type A ADX pattern | −DI > +DI | Buy current eligible expiry PE at ATM − 1000; sell next later expiry PE at ATM − 200 |
| Type B PE | Same Type B ADX pattern | +DI > −DI | Same PE legs |

ATM is the nearest 50-point NIFTY strike. Both legs must resolve to valid Kotak instruments with matching lot sizes and positive quotes. The nearest eligible expiry skips 0DTE; the short leg must have a strictly later expiry.

## Exits and risk

- Type A exit: ADX(T) > ADX(T−1) > ADX(T−2), with ADX(T−2) < ADX(T−3).
- Type B exit: ADX(T) < ADX(T−1) < ADX(T−2), with ADX(T−2) > ADX(T−3).
- User-defined spread result: `NET_PTS = (sell entry − sell LTP) − (buy entry − buy LTP)`.
- Exit at NET_PTS ≤ −20, NET_PTS ≥ +60, the applicable ADX exit pattern, or the ratcheting profit lock.
- Profit lock: first reaches 20 points → LOCK 10; every additional 10-point peak increase raises LOCK by 10. Exit when NET_PTS ≤ LOCK.
- Entry window: 09:30 to before 15:00 IST. Scheduled square-off: 15:15 IST.
- Four sets are independent; no legacy three-trades-per-day cap. Maximum simultaneous sets is controlled by the Risk Management panel.
- Risk Management defaults: combined daily loss limit ₹3,000, five lots per new set, maximum four active sets, re-entry enabled, same-candle re-entry blocked.
- Settings and open PAPER spread state are saved locally. Changing lots or active-set limits does not resize existing positions.

The four sets use completed candles only; no forming-candle lookahead is intended.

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
- PAPER-only mode indicator, bot on/off, Kotak connection, market-open state and NIFTY spot.
- Four separate strategy cards with each set's ADX(T…T−3), +DI/−DI, entry/exit state, option contracts, expiry, strikes, lots, NET_PTS, LOCK and open P&L.
- Combined monitor: active sets, open option legs, unrealised spread P&L and daily P&L.
- Risk Management panel: daily loss limit, lots per set, maximum active sets, re-entry and same-candle controls; settings persist locally.
- Start / Stop / Refresh / Square off, Kotak login, positions/order-book view, trade history and event log.
- Historical trades are saved to `logs/trades.csv`; full application log is in `logs/bot.log`.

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

## Safety design and current execution boundary
- The four-set engine submits simulated fills to the local PaperBroker at the observed Kotak LTP. It does not send orders to Kotak.
- The long leg is simulated first; the short leg is opened only after the first fill is confirmed. If the second leg fails, the first is rolled back. Exit logic buys back the short leg before closing the long leg.
- The multi-leg strategy engine is deliberately PAPER-only. The old single-long-option LIVE order path is not used by the four-set signal loop. The dashboard LIVE control is disabled and the API refuses to arm LIVE.
- Paper fills do not model brokerage, taxes, bid/ask spread, slippage, partial fills, queue priority, market impact or liquidity.
- The far-OTM long option may not fully hedge the nearer-to-ATM short option. A daily loss threshold is a software trigger, not a guaranteed maximum loss.
- Open PAPER spread state and risk settings are written to the local atomic state file. On restart, the app remains stopped until the operator starts it again and Kotak market data is available.
- Dashboard binds to `127.0.0.1` only. Do not expose it to the internet. `.env` is git-ignored; never commit it.

**Before any LIVE release**, the engine still needs broker-side multi-leg order handling, partial/unknown-fill recovery, short-position reconciliation, margin checks, expiry/holiday verification, and failure-injection tests. Do not use this PAPER implementation for real-money orders.

Options can lose the full premium, and short options can create losses beyond the premium received. This is a software testing tool, not investment advice.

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
