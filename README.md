# SPY Alerter

Live SPY 1-minute momentum alerter. Ships with two strategy implementations
(see [Strategy versions](#strategy-versions)) and the choice is a one-line
`.env` toggle. Uses Alpaca Markets for data (free IEX feed works out of the
box) and Discord embed alerts. Does not execute trades.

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

# Skip the trade_log / state_log CSV dump
python -m spy_alerter.replay --date 2026-04-22 --no-csv
```

Flags:

- `--csv PATH` *or* `--date YYYY-MM-DD` is required (mutually exclusive sources).
- `--start` / `--end` apply to either source. If both `--date` and `--start`
  are given, `--start` wins; same for `--end`.
- `--symbol SYM` defaults to `SPY` (replay only - the live loop is hardcoded to SPY).
- `--discord` toggles posting embeds to `DISCORD_TEST_WEBHOOK_URL`.
- `--reset-state` deletes `state.replay.json` before the run.
- `--no-csv` skips writing the trade_log / state_log CSV files.
- `--out-dir DIR` overrides the default CSV directory (default = `LOG_DIR` from `.env`, normally `logs/`).

At the end of a replay run you'll see one summary line per emitted alert
(WATCH transitions are log-only and do not appear here), e.g.:

```
2026-04-22T14:31:00+00:00  ENTRY_CALL  tier=confirmed dir=bullish  price=502.18  why=watch confirmed; body 0.62; RVOL 1.41; ROC3 0.0024
```

Followed by a one-line trade summary:

```
Trades: 4  Wins: 3  Losses: 1  Win%: 75.0  AvgPnL: +0.182%  TotalPnL: +0.728%
```

### Replay CSV outputs

By default the replay also writes two CSVs to your `LOG_DIR` (default `logs/`),
named after the replay's bar range:

- `replay_<dates>_trades.csv` - one row per **completed ENTRY -> EXIT pair**.
  Columns: `entry_time, exit_time, direction, entry_price, exit_price, pnl_pct,
  hold_minutes, entry_reasons, exit_reasons`. An ENTRY without a matching EXIT
  before the replay ends is **not** in this file (look in the state log instead).
- `replay_<dates>_state.csv` - one row per **phase transition** with the
  indicator snapshot at that bar. Columns: `time, prev_phase, next_phase,
  action, price, rsi, rsi_roc, rvol, roc3, hist, hist_roc, body_pct, ema9,
  vwap, reasons`. Includes `ENTRY_BLOCKED` rows when an entry was suppressed
  by the cooldown gate. This is the forensic log for "why did/didn't we
  enter this bar?" debugging.

The slug `<dates>` is the replay's bar range: `2025-10-15` for a single day,
`2025-10-15_to_2025-10-17` for a range. Re-running over the same range
overwrites the file.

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
- **CSV outputs** are replay-only. The live loop persists state but does not
  write `trade_log` / `state_log` CSVs (they'd grow unboundedly).
- **Reconnect / market-hours gating** is live-only.

## Strategy versions

The pipeline can run either of two strategy implementations. Pick via
`STRATEGY_VERSION` in `.env`:

| Setting | Module | Description |
|---|---|---|
| `STRATEGY_VERSION=v710` *(default)* | `spy_alerter.strategy_v710` | State machine with **two-bar confirmation** (`WATCH -> ENTRY`), explicit chop and late-extension filters, candle-anatomy gating (body_pct, wicks), simpler exits. Fewer alerts, requires more sustained evidence. |
| `STRATEGY_VERSION=v643` | `spy_alerter.strategy` (via `strategy_v643_adapter.V643Adapter`) | Original Hybrid Momentum Model. **Per-bar classifier** with VWAP/EMA structure + RSI + MACD + early/confirmed tier split. Over-trades on chop (this is what `STRATEGY_VERSION=v710` was designed to fix). Kept as a fallback. |

Both strategies share everything below them: indicators, cooldown, state
persistence, Discord embeds, replay CSV outputs, market-hours gating. Only
the per-bar `evaluate(df, current_phase) -> (next_phase, signal)` step
differs.

### Which one to use

- **Day-to-day live alerting**: `v710`. It's the reason we built v7.1.0.
- **Falling back when v710 misbehaves**: `v643`. The historical baseline.
  Flip `STRATEGY_VERSION=v643` in `.env`, restart, and you're back on the
  legacy logic with no code change.
- **A/B comparison on a specific date**: run `python scripts\baseline_compare.py
  --date YYYY-MM-DD`. It walks both engines through the same Alpaca bars and
  prints a side-by-side metrics table (alerts, trades, win rate, PnL%) plus
  per-engine trade and state CSVs in `logs\baseline_compare\`.
- **Diagnosing why v710 isn't firing**: `python scripts\diag_v710_gates.py
  --date YYYY-MM-DD`. Prints the indicator distribution and a
  drop-one-condition table that pinpoints which gate is the bottleneck.

### Empirical baseline (Task 8)

Numbers from the most recent baseline_compare run on real Alpaca historical
bars (free IEX feed, calibrated `v710` defaults):

| Date       | Engine    | Alerts | Trades | Win%  | Total PnL  |
|------------|-----------|--------|--------|-------|------------|
| 2026-04-22 | v6.4.3.1  | 70     | 35     | 25.7% | -0.408%    |
| 2026-04-22 | v7.1.0    | 4      | 2      | 0.0%  | -0.058%    |
| 2026-04-17 | v6.4.3.1  | 58     | 29     | 31.0% | -0.366%    |
| 2026-04-17 | v7.1.0    | 0      | 0      | -     |  0.000%    |

v6.4.3.1 produces ~60-70 alerts on a routine SPY 1-min day and loses money
on a 35-trade churn (mostly tiny scalps, exited on every micro-fluctuation).
v7.1.0 with calibrated defaults is roughly **15-20x quieter** with a
**5-10x smaller dollar loss** on the same bars. Both are net negative on
the days tested - the v7.1.0 win is "lose much less by trading much less"
on chop. On trending days (CPI/FOMC/earnings), v7.1.0 is expected to fire
more often; we haven't tested those yet.

## Project layout

```
spy_alerter/
  __init__.py
  main.py                       # live run loop (Alpaca WebSocket)
  replay.py                     # historical replay CLI + CSV dumps
  config.py                     # .env loader; STRATEGY_VERSION + V710_* knobs
  indicators.py                 # EMA, Wilder RSI, MACD, ATR, VWAP + v7.1.0
                                #   (range, body_pct, wicks, ROC3, RVOL, ...)
  strategy_v710.py              # MomentumStateMachine (default strategy)
  strategy.py                   # HybridMomentumModel v6.4.3.1 (legacy)
  strategy_v643_adapter.py      # makes v6.4.3.1 speak v7.1.0's evaluator API
  pipeline.py                   # bar -> indicators -> strategy -> state -> alerts
  alerts.py                     # Discord embed sender (PnL on EXIT)
  state.py                      # JSON-backed position + phase state
  feed.py                       # BarFeed interface + CsvBarFeed + Alpaca feeds
  data_cache.py                 # parquet cache helpers
scripts/
  baseline_compare.py           # v6.4.3.1 vs v7.1.0 side-by-side replay
  diag_v710_gates.py            # indicator distribution diagnostic
tests/
  test_indicators.py
  test_strategy_v710.py
  test_strategy.py              # legacy v6.4.3.1
  test_state.py
  test_pipeline.py
  test_replay_csv.py
  test_config.py                # incl. STRATEGY_VERSION toggle tests
  test_baseline_compare.py      # V643Adapter shim tests
```

## Data feed notes

Alpaca's free tier gives you real-time bars from the **IEX exchange only**. This is
fine for validating the strategy logic and alert pipeline end-to-end, but RVOL
will be computed on lower volume than a consolidated feed. The strategy already
uses ROC3 + body_pct + EMA9 distance as the primary entry gates and treats
volume as a confirmation signal, so an under-counted RVOL just makes entries
slightly harder to trigger - it doesn't generate false alerts.

If you later want consolidated volume, set `ALPACA_DATA_FEED=sip` in `.env` and
subscribe to their paid plan, or swap the feed adapter for a different provider
(Databento, Polygon, etc.) by implementing the `HistoricalBarFeed` / `LiveBarFeed`
interfaces in `spy_alerter/feed.py`.

## Strategy summary (v7.1.0)

The model is a **state machine** with two-bar confirmation:

```
NEUTRAL --(call_watch)--> CALL_WATCH --(call_entry)--> IN_CALL --(exit)--> NEUTRAL
        --(put_watch)---> PUT_WATCH  --(put_entry)---> IN_PUT  --(exit)--> NEUTRAL
```

Only `ENTRY_*` and `EXIT` produce Discord alerts. `WATCH_*` and `WATCH_FAILED`
transitions are log-only (you'll see them in the state CSV but not in Discord).

**Watch (loose, first bar of confirmation).** All of:

- 3-bar rate of change in the trade direction (`|roc3|` >= `V710_ROC3_WATCH`)
- Volume above average (`rvol` >= `V710_RVOL_WATCH`)
- MACD histogram and RSI both moving in the trade direction (`hist_roc`, `rsi_roc`)
- RSI in a permissive zone (>= `V710_RSI_WATCH_CALL_MIN` for calls; <= `V710_RSI_WATCH_PUT_MAX` for puts)

**Entry (strict, second bar of confirmation).** All of:

- Not chop (close hugging EMA9 with a small body and weak volume)
- Not late extension (3 same-direction expanded bars in a row immediately before this one)
- Close is on the correct side of EMA9
- ROC3 / RVOL / body_pct / wick / range conditions all pass at the *entry* thresholds
- MACD hist accelerating in the trade direction (`hist_accel` non-negative for calls)
- RSI clearly above/below 50 with the correct delta sign

**Exit.** ANY of:

- Close on the wrong side of EMA9 (structure break)
- Body shrinks AND volume drops (loss of conviction)
- RSI reverses by `V710_EXIT_RSI_DELTA_MIN` against the trade
- MACD histogram rolls over (`hist_roc` flips below `V710_EXIT_HIST_ROC_FLOOR` against the trade)

PnL% is computed on every EXIT using the entry price stored in `state.json` /
`state.replay.json`, and is shown on the Discord embed and in
`replay_<dates>_trades.csv`.

All thresholds are tunable via `.env` (see `V710_*` keys in `.env.example`).
The defaults match the v7.1.0 reference spec.

No trade execution. Alerts only.

## Offline research lane (Massive)

The project includes a separate **pattern-identification research engine** for
long-range SPY 1-minute analysis using Massive data. This lane is isolated from
live/replay alerting flow, and is intended to answer:

- What indicator conditions commonly appear before significant SPY moves?
- How do those pre-move patterns differ for call-like vs put-like moves?
- Which conditions are more common before explosive moves?

It does **not** execute live trades and, by default, does **not** run synthetic
trade backtests.

### Engine files

- `research/massive_spy_spx/bot.py` - core research logic
- `research/massive_spy_spx/cli.py` - CLI argument handling and run orchestration
- `scripts/run_massive_research.py` - convenience script entrypoint

### Prerequisites

From `marketMatrix/`:

```powershell
pip install -r requirements.txt
```

Set your Massive key in `.env`:

```env
MASSIVE_API_KEY=YOUR_API_KEY
```

### Run commands

Pattern-only run (default behavior):

```powershell
python scripts\run_massive_research.py --start 2024-01-01 --end 2024-03-01
```

Named run folder:

```powershell
python scripts\run_massive_research.py --start 2026-04-20 --end 2026-04-24 --run-name week_2026-04-20_to_2026-04-24
```

Reuse cached symbol candles:

```powershell
python scripts\run_massive_research.py --start 2026-04-20 --end 2026-04-24 --use-cache
```

Include extended hours (premarket + after-hours):

```powershell
python scripts\run_massive_research.py --start 2026-04-20 --end 2026-04-24 --include-extended-hours
```

Optional synthetic return simulation (opt-in only):

```powershell
python scripts\run_massive_research.py --start 2026-04-20 --end 2026-04-24 --include-synthetic-backtest
```

Equivalent module invocation:

```powershell
python -m research.massive_spy_spx.cli --start 2024-01-01 --end 2024-03-01
```

### Output files

Each run writes to:

- `outputs/research/massive_spy_spx/<run_id>/spy_1m_with_indicators.csv`
- `outputs/research/massive_spy_spx/<run_id>/significant_moves.csv`
- `outputs/research/massive_spy_spx/<run_id>/premove_profiles.csv`
- `outputs/research/massive_spy_spx/<run_id>/common_indicator_summary.csv`
- `outputs/research/massive_spy_spx/<run_id>/performance_summary.json`
- `outputs/research/massive_spy_spx/<run_id>/config_used.json`

Only when `--include-synthetic-backtest` is passed:

- `outputs/research/massive_spy_spx/<run_id>/backtest_trades.csv`

### Typical workflow

1. Run broad historical windows with pattern-only mode.
2. Review `common_indicator_summary.csv` and `premove_profiles.csv` for stable signatures.
3. Translate candidate signatures into threshold ideas.
4. Validate those ideas in existing replay/baseline tools before promoting to live strategy settings.

### Troubleshooting

- `Missing Massive API key`:
  - ensure `MASSIVE_API_KEY` exists in `.env`.
- `python-dotenv could not parse statement ...`:
  - check `.env` for malformed lines (stray quotes, tabs, or invalid `KEY=VALUE` format).
- API 429/rate limits:
  - the client retries with sleep automatically; long date ranges may take time.

See `docs/research/massive_spy_spx.md` for additional details.
