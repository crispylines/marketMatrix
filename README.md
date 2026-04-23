# SPY Alerter (v6.4.3.1)

Live SPY 1-minute momentum alerter implementing the v6.4.3.1 Hybrid Momentum Model.
Uses Alpaca Markets for data (free IEX feed works out of the box) and Discord embed
alerts. Does not execute trades.

## One-time setup

```powershell
# From C:\Users\Optiplex\spy-alerter
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt

copy .env.example .env
# Edit .env and fill in:
#   ALPACA_API_KEY_ID
#   ALPACA_API_SECRET_KEY
#   DISCORD_WEBHOOK_URL (and DISCORD_TEST_WEBHOOK_URL)

# Sanity-check config (loads .env, prints what's set, exits)
python -m spy_alerter.main --dry-run

# Run the unit tests
python -m pytest -q
```

There are two separate entry points, one for each mode:

| Mode             | Module                   | Data source                          | When to use                              |
| ---------------- | ------------------------ | ------------------------------------ | ---------------------------------------- |
| Historical replay | `spy_alerter.replay`     | Alpaca REST or a local CSV           | Backtests, after-hours testing, tuning  |
| Live alerter     | `spy_alerter.main`       | Alpaca WebSocket (closed 1m bars)   | Real-time alerts during RTH             |

Both push bars through the same indicator -> strategy -> state -> alert pipeline,
so signal logic is identical. See [Live vs replay differences](#live-vs-replay-differences) for the small
operational differences that are worth knowing.

## Historical replay (`spy_alerter.replay`)

Pulls a finite range of 1-minute bars and walks them bar-by-bar through the
pipeline. Writes its own state to `state.replay.json` so it never touches live
state. Console output + log file by default; pass `--discord` to also fire
embeds at `DISCORD_TEST_WEBHOOK_URL`.

```powershell
# Replay a single recent weekday session via Alpaca REST (RTH bars)
python -m spy_alerter.replay --date 2026-04-22

# Replay a date range (inclusive on both ends)
python -m spy_alerter.replay --start 2026-04-14 --end 2026-04-22

# Wipe replay state first (clears prior cooldown timestamps)
python -m spy_alerter.replay --date 2026-04-22 --reset-state

# Also POST embeds to DISCORD_TEST_WEBHOOK_URL while replaying
python -m spy_alerter.replay --date 2026-04-22 --discord --reset-state

# Replay from a local CSV (columns: timestamp, open, high, low, close, volume)
python -m spy_alerter.replay --csv path\to\spy_1min.csv

# Restrict the CSV replay to a date window
python -m spy_alerter.replay --csv path\to\spy_1min.csv --start 2025-10-15 --end 2025-10-16

# Replay a different ticker (must still be a US equity Alpaca supports)
python -m spy_alerter.replay --date 2026-04-22 --symbol QQQ
```

Flags:

- `--csv PATH` *or* `--date YYYY-MM-DD` is required (mutually exclusive sources).
- `--start` / `--end` apply to either source. If both `--date` and `--start`
  are given, `--start` wins; same for `--end`.
- `--symbol SYM` defaults to `SPY` (replay only - the live loop is hardcoded to SPY).
- `--discord` toggles posting embeds to `DISCORD_TEST_WEBHOOK_URL`.
- `--reset-state` deletes `state.replay.json` before the run.

At the end of a replay run you'll see a summary line per emitted alert, e.g.:

```
2026-04-22T14:31:00+00:00  ENTRY_CALL  tier=confirmed dir=bullish  price=502.18  why=price>VWAP, EMA9 up, holding above EMA9; RSI 61.2; MACD expanding green
```

## Live alerter (`spy_alerter.main`)

Connects to Alpaca's `StockDataStream` WebSocket and processes every closed
1-minute SPY bar in real time. Market-hours gated to 09:30-16:00
America/New_York, weekdays. Outside those hours it logs `market closed; sleeping
60s` and re-checks. On any feed error it reconnects with exponential backoff
(2s -> 60s cap). State is persisted to `state.json` between bars.

```powershell
# Validate config without connecting
python -m spy_alerter.main --dry-run

# Run live (will sit idle outside US market hours)
python -m spy_alerter.main
```

The live loop refuses to start unless `ALPACA_API_KEY_ID`,
`ALPACA_API_SECRET_KEY`, and `DISCORD_WEBHOOK_URL` are all set. Stop it with
`Ctrl-C` (SIGINT) - it will finish the current bar and shut down cleanly.

If you want to leave it running long-term, wrap it in a Windows Scheduled Task
or `nssm` service so it auto-restarts on reboot.

## Live vs replay differences

The pipeline is shared, so on a given bar the indicator values and the strategy
classification are identical between modes. Operational differences:

- **Bar source.** Replay uses Alpaca's REST `StockBarsRequest` (canonical
  aggregator); live uses the WebSocket aggregator. On the IEX tape they very
  occasionally disagree by a cent due to late prints.
- **Warmup.** The pipeline needs >= 30 closed bars before it evaluates anything.
  Replay always warms up cleanly from the start of the requested range. Live
  starts cold mid-session, so the first ~30 minutes after launching live mid-day
  produce no alerts.
- **Cooldown speed.** The 5-minute alert cooldown is measured from bar
  timestamps, so in replay it's "5 simulated minutes" (consumed in milliseconds);
  in live it's 5 wall-clock minutes.
- **State files.** Replay uses `state.replay.json`; live uses `state.json`. They
  never interfere. Pass `--reset-state` to clear replay state before a run.
- **Discord routing.** Replay only POSTs when `--discord` is passed, and posts
  to `DISCORD_TEST_WEBHOOK_URL`. Live always posts to `DISCORD_WEBHOOK_URL`.
- **Reconnect / market-hours gating** is live-only.

## Project layout

```
spy_alerter/
  __init__.py
  main.py            # live run loop (Alpaca WebSocket)
  replay.py          # historical replay CLI (Alpaca REST or CSV)
  config.py          # .env loader
  indicators.py      # VWAP, EMA, Wilder RSI, MACD, ATR, slopes, MACD state
  strategy.py        # HybridMomentumModel v6.4.3.1
  alerts.py          # Discord embed sender
  state.py           # JSON-backed position state
  feed.py            # BarFeed interface + CsvBarFeed + Alpaca feeds
  data_cache.py      # parquet cache helpers
tests/
  test_indicators.py
  test_strategy.py
```

## Data feed notes

Alpaca's free tier gives you real-time bars from the **IEX exchange only**. This is
fine for validating the strategy logic and alert pipeline end-to-end, but VWAP will
be computed on lower volume than a consolidated feed.

If you later want consolidated volume, set `ALPACA_DATA_FEED=sip` in `.env` and
subscribe to their paid plan, or swap the feed adapter for a different provider
(Databento, Polygon, etc.) by implementing the `HistoricalBarFeed` / `LiveBarFeed`
interfaces in `spy_alerter/feed.py`.

## Strategy summary

Core pipeline: **Structure (VWAP + EMA) -> RSI -> MACD -> Classification -> Entry -> Exit**.

Three entry tiers:

- **Early Momentum**: structure shifting, RSI crossing 55/45, MACD just flipped
- **Confirmed Momentum**: structure aligned, RSI 58 to 65 with slope, MACD clearly expanding
- **Expansion Phase**: hold/manage - no new chase entries

Exit conditions: VWAP reclaim against position, EMA break with follow-through,
MACD hist flatten-then-reverse, RSI cross back through 50, opposing impulse candle.

No trade execution. Alerts only.
