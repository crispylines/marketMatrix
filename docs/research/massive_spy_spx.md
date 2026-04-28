# Massive SPY/SPX Research Lane

This module is an offline research lane for mining multi-year SPY 1-minute
history and profiling indicator behavior before significant price moves.

It is intentionally isolated from live alerting flow:

- No import path from `spy_alerter.main`
- No writes to `state.json` or replay state files
- All artifacts stay under `outputs/research/massive_spy_spx`

## What it does

- Pulls SPY 1m aggregates from Massive REST
- Calculates indicator context (VWAP, EMA, RSI, MACD, relative volume, candle anatomy)
- Detects significant and explosive moves based on lookahead windows
- Profiles pre-move indicator conditions
- Exports CSV and JSON artifacts for downstream strategy analysis
- Optionally runs a synthetic SPX 0DTE return model (opt-in flag)

## Run

Set key:

```powershell
$env:MASSIVE_API_KEY="YOUR_API_KEY"
```

Then run:

```powershell
python scripts\run_massive_research.py --start 2024-01-01 --end 2024-03-01
```

Alternative:

```powershell
python -m research.massive_spy_spx.cli --start 2024-01-01 --end 2024-03-01
```

Optional synthetic return simulation:

```powershell
python scripts\run_massive_research.py --start 2024-01-01 --end 2024-03-01 --include-synthetic-backtest
```

## Output conventions

Each run writes to its own folder:

- `outputs/research/massive_spy_spx/<run_id>/spy_1m_with_indicators.csv`
- `outputs/research/massive_spy_spx/<run_id>/significant_moves.csv`
- `outputs/research/massive_spy_spx/<run_id>/premove_profiles.csv`
- `outputs/research/massive_spy_spx/<run_id>/common_indicator_summary.csv`
- `outputs/research/massive_spy_spx/<run_id>/performance_summary.json`
- `outputs/research/massive_spy_spx/<run_id>/config_used.json`

When `--include-synthetic-backtest` is passed, this additional file is exported:

- `outputs/research/massive_spy_spx/<run_id>/backtest_trades.csv`

Cache file for the symbol is written under the same root:

- `outputs/research/massive_spy_spx/spy_1m_data.csv`

## Promotion workflow

1. Run this lane on broad multi-year ranges.
2. Extract candidate threshold bands and feature patterns.
3. Validate candidate changes in existing replay tooling.
4. Promote only proven changes into `.env` and strategy params.
