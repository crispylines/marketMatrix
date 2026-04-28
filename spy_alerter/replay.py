r"""Historical replay CLI.

Usage::

    python -m spy_alerter.replay --csv path\to\spy_1min.csv
    python -m spy_alerter.replay --csv path\to\spy_1min.csv --discord
    python -m spy_alerter.replay --csv path\to\spy_1min.csv --start 2025-10-15
    python -m spy_alerter.replay --date 2025-10-15           # Alpaca historical REST

Feeds bars one-by-one through the same indicators -> strategy -> state ->
alerts pipeline used by the live loop. Default output is console + log file
+ two CSVs in the logs/ directory:

- ``replay_<dates>_trades.csv`` - one row per completed ENTRY -> EXIT pair
  with entry/exit price, hold time, and PnL%.
- ``replay_<dates>_state.csv``  - one row per phase transition with the
  indicator snapshot at that bar (forensic).

`--discord` sends embeds to the DISCORD_TEST_WEBHOOK_URL from `.env`.
`--no-csv` skips the CSV dump.
"""
from __future__ import annotations

import argparse
import csv
import logging
import sys
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from .config import Config, setup_logging
from .feed import AlpacaHistoricalFeed, CsvBarFeed
from .pipeline import BarPipeline
from .state import StateStore

log = logging.getLogger(__name__)


def _parse_date(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="SPY Alerter historical replay")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--csv", type=Path, help="Path to a CSV of 1-minute SPY bars")
    src.add_argument("--date", type=_parse_date, help="Single date to pull from Alpaca Historical (requires API key)")
    p.add_argument("--start", type=_parse_date, help="Start date filter (inclusive, Alpaca range)")
    p.add_argument("--end", type=_parse_date, help="End date filter (inclusive)")
    p.add_argument("--symbol", default="SPY", help="Symbol to replay (default: SPY)")
    p.add_argument("--discord", action="store_true", help="Post embeds to DISCORD_TEST_WEBHOOK_URL")
    p.add_argument("--reset-state", action="store_true", help="Ignore any saved state.json for this replay")
    p.add_argument("--no-csv", action="store_true", help="Skip writing trade_log/state_log CSV files")
    p.add_argument("--out-dir", type=Path, default=None,
                   help="Directory for CSV output (default: <log_dir>)")
    return p


def run(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    cfg = Config.load()
    setup_logging(cfg)
    log.info("Replay starting: csv=%s date=%s discord=%s", args.csv, args.date, args.discord)

    if args.csv:
        feed = CsvBarFeed(args.csv)
        bars = feed.load(start=args.start, end=args.end)
    else:
        if not cfg.alpaca_api_key_id or not cfg.alpaca_api_secret_key:
            log.error("ALPACA_API_KEY_ID and ALPACA_API_SECRET_KEY must both be set in .env")
            return 2
        feed = AlpacaHistoricalFeed(
            cfg.alpaca_api_key_id,
            cfg.alpaca_api_secret_key,
            symbol=args.symbol,
            feed=cfg.alpaca_data_feed,
            cache_dir=cfg.cache_dir,
        )
        start_d = args.start or args.date
        end_d = args.end or args.date
        bars = feed.load(start=start_d, end=end_d)

    if bars.empty:
        log.error("No bars loaded from feed")
        return 1

    log.info("Loaded %d bars (%s -> %s)", len(bars), bars.index[0], bars.index[-1])

    state_path = cfg.state_path.with_name("state.replay.json")
    if args.reset_state and state_path.exists():
        state_path.unlink()
    state = StateStore(state_path)

    webhook = cfg.discord_test_webhook_url if args.discord else ""
    if args.discord and not webhook:
        log.warning("--discord requested but DISCORD_TEST_WEBHOOK_URL is empty; running console-only")

    pipeline = BarPipeline(
        cfg=cfg,
        state=state,
        webhook_url=webhook,
        send_to_discord=bool(webhook),
    )

    for ts, row in bars.iterrows():
        row.name = ts
        pipeline.on_bar(row)

    log.info("Replay complete. %d alerts emitted.", len(pipeline.alerts_emitted))
    for a in pipeline.alerts_emitted:
        print(
            f"{a['time']}  {a['action']:<11} tier={a['tier']:<9} "
            f"dir={a['direction']:<8} price={a['price']}  why={'; '.join(a['reasons'])}"
        )

    _print_trade_summary(pipeline.closed_trades)

    if not args.no_csv:
        out_dir = args.out_dir or cfg.log_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        slug = _date_slug(bars)
        trades_path = out_dir / f"replay_{slug}_trades.csv"
        state_path_csv = out_dir / f"replay_{slug}_state.csv"
        _write_trades_csv(trades_path, pipeline.closed_trades)
        _write_state_csv(state_path_csv, pipeline.state_transitions)
        log.info("Wrote %d trades to %s", len(pipeline.closed_trades), trades_path)
        log.info("Wrote %d transitions to %s",
                 len(pipeline.state_transitions), state_path_csv)
        print(f"Trades CSV:    {trades_path}")
        print(f"State log CSV: {state_path_csv}")
    return 0


# ---------------------------------------------------------------------------
# CSV / summary helpers
# ---------------------------------------------------------------------------

TRADE_COLUMNS = (
    "entry_time", "exit_time", "direction",
    "entry_price", "exit_price", "pnl_pct", "hold_minutes",
    "entry_reasons", "exit_reasons",
)

STATE_COLUMNS = (
    "time", "prev_phase", "next_phase", "action",
    "price", "rsi", "rsi_roc", "rvol", "roc3", "hist", "hist_roc",
    "body_pct", "ema9", "vwap", "reasons",
)


def _date_slug(bars: pd.DataFrame) -> str:
    if bars.empty:
        return datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    start = bars.index[0].date().isoformat()
    end = bars.index[-1].date().isoformat()
    return start if start == end else f"{start}_to_{end}"


def _write_trades_csv(path: Path, trades: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=TRADE_COLUMNS)
        w.writeheader()
        for t in trades:
            w.writerow({k: t.get(k) for k in TRADE_COLUMNS})


def _write_state_csv(path: Path, transitions: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=STATE_COLUMNS)
        w.writeheader()
        for t in transitions:
            w.writerow({k: t.get(k) for k in STATE_COLUMNS})


def _print_trade_summary(trades: list[dict]) -> None:
    if not trades:
        print("No completed trades.")
        return
    pnls = [t["pnl_pct"] for t in trades if t.get("pnl_pct") is not None]
    wins = sum(1 for p in pnls if p > 0)
    losses = sum(1 for p in pnls if p <= 0)
    total = sum(pnls)
    avg = total / len(pnls) if pnls else 0.0
    win_rate = (wins / len(pnls) * 100.0) if pnls else 0.0
    print(
        f"\nTrades: {len(trades)}  Wins: {wins}  Losses: {losses}  "
        f"Win%: {win_rate:.1f}  AvgPnL: {avg:+.3f}%  TotalPnL: {total:+.3f}%"
    )


if __name__ == "__main__":
    sys.exit(run())
