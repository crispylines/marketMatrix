r"""Side-by-side replay of v6.4.3.1 vs v7.1.0 on the same bars.

Purpose: confirm v7.1.0 is at-or-below v6.4.3.1 on alert volume and at-or-above
on PnL before retiring ``spy_alerter.strategy`` (Task 9).

Usage::

    python scripts\baseline_compare.py --date 2026-04-22
    python scripts\baseline_compare.py --start 2026-04-14 --end 2026-04-22
    python scripts\baseline_compare.py --csv path\to\spy_1min.csv

Both engines walk the same bar source through the same ``BarPipeline`` (same
warmup, same cooldown gate, same state persistence semantics) - only the
``model`` differs. v6.4.3.1 is wrapped in a thin adapter so it speaks the
v7.1.0 ``evaluate(df, current_phase) -> (next_phase, signal)`` interface.

Output: a side-by-side table on stdout plus per-engine trade/state CSVs
under ``logs\baseline_compare\``.
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import pandas as pd

# Make the project root importable when invoked as `python scripts\....py`.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from spy_alerter.config import Config, setup_logging
from spy_alerter.feed import AlpacaHistoricalFeed, CsvBarFeed
from spy_alerter.pipeline import BarPipeline
from spy_alerter.replay import (
    _print_trade_summary,
    _write_state_csv,
    _write_trades_csv,
)
from spy_alerter.state import StateStore
from spy_alerter.strategy_v643_adapter import V643Adapter


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

@dataclass
class RunResult:
    label: str
    alerts: list
    trades: list
    transitions: list


def _parse_date(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="v6.4.3.1 vs v7.1.0 baseline comparison")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--csv", type=Path)
    src.add_argument("--date", type=_parse_date)
    p.add_argument("--start", type=_parse_date)
    p.add_argument("--end", type=_parse_date)
    p.add_argument("--symbol", default="SPY")
    p.add_argument("--out-dir", type=Path, default=None,
                   help="CSV output dir (default: logs/baseline_compare)")
    return p


def _load_bars(args: argparse.Namespace, cfg: Config) -> pd.DataFrame:
    if args.csv:
        return CsvBarFeed(args.csv).load(start=args.start, end=args.end)
    if not cfg.alpaca_api_key_id or not cfg.alpaca_api_secret_key:
        print("ALPACA_API_KEY_ID/SECRET must be set in .env to use --date.")
        sys.exit(2)
    feed = AlpacaHistoricalFeed(
        cfg.alpaca_api_key_id, cfg.alpaca_api_secret_key,
        symbol=args.symbol, feed=cfg.alpaca_data_feed, cache_dir=cfg.cache_dir,
    )
    start_d = args.start or args.date
    end_d = args.end or args.date
    return feed.load(start=start_d, end=end_d)


def _run_engine(label: str, bars: pd.DataFrame, cfg: Config,
                state_path: Path, model) -> RunResult:
    if state_path.exists():
        state_path.unlink()
    state = StateStore(state_path)
    pipeline = BarPipeline(
        cfg=cfg, state=state,
        webhook_url="",         # never POST during baseline
        send_to_discord=False,
        model=model,
    )
    for ts, row in bars.iterrows():
        row.name = ts
        pipeline.on_bar(row)
    return RunResult(
        label=label,
        alerts=pipeline.alerts_emitted,
        trades=pipeline.closed_trades,
        transitions=pipeline.state_transitions,
    )


def _summarise(result: RunResult) -> dict:
    pnls = [t["pnl_pct"] for t in result.trades if t.get("pnl_pct") is not None]
    wins = sum(1 for p in pnls if p > 0)
    losses = sum(1 for p in pnls if p <= 0)
    entry_alerts = sum(
        1 for a in result.alerts if a["action"] in ("ENTRY_CALL", "ENTRY_PUT")
    )
    exit_alerts = sum(1 for a in result.alerts if a["action"] == "EXIT")
    return {
        "alerts_total": len(result.alerts),
        "entries":      entry_alerts,
        "exits":        exit_alerts,
        "trades":       len(result.trades),
        "wins":         wins,
        "losses":       losses,
        "win_rate":     (wins / len(pnls) * 100.0) if pnls else 0.0,
        "avg_pnl":      (sum(pnls) / len(pnls)) if pnls else 0.0,
        "total_pnl":    sum(pnls) if pnls else 0.0,
        "best_pnl":     max(pnls) if pnls else 0.0,
        "worst_pnl":    min(pnls) if pnls else 0.0,
    }


def _print_table(s_v643: dict, s_v710: dict) -> None:
    rows = [
        ("Total alerts",       s_v643["alerts_total"], s_v710["alerts_total"], "lower"),
        ("  Entries",          s_v643["entries"],      s_v710["entries"],      "lower"),
        ("  Exits",            s_v643["exits"],        s_v710["exits"],        "lower"),
        ("Closed trades",      s_v643["trades"],       s_v710["trades"],       ""),
        ("Wins",               s_v643["wins"],         s_v710["wins"],         "higher"),
        ("Losses",             s_v643["losses"],       s_v710["losses"],       "lower"),
        ("Win rate %",         f"{s_v643['win_rate']:.1f}",
                               f"{s_v710['win_rate']:.1f}",                    "higher"),
        ("Avg PnL %",          f"{s_v643['avg_pnl']:+.3f}",
                               f"{s_v710['avg_pnl']:+.3f}",                    "higher"),
        ("Total PnL %",        f"{s_v643['total_pnl']:+.3f}",
                               f"{s_v710['total_pnl']:+.3f}",                  "higher"),
        ("Best trade %",       f"{s_v643['best_pnl']:+.3f}",
                               f"{s_v710['best_pnl']:+.3f}",                   ""),
        ("Worst trade %",      f"{s_v643['worst_pnl']:+.3f}",
                               f"{s_v710['worst_pnl']:+.3f}",                  ""),
    ]
    print()
    print(f"{'Metric':<22}{'v6.4.3.1':>14}{'v7.1.0':>14}   better")
    print("-" * 62)
    for name, a, b, direction in rows:
        print(f"{name:<22}{str(a):>14}{str(b):>14}   {direction}")
    print()


def run(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    cfg = Config.load()
    setup_logging(cfg)

    bars = _load_bars(args, cfg)
    if bars.empty:
        print("No bars loaded.")
        return 1
    print(f"Loaded {len(bars)} bars: {bars.index[0]} -> {bars.index[-1]}\n")

    out_dir = args.out_dir or (cfg.log_dir / "baseline_compare")
    out_dir.mkdir(parents=True, exist_ok=True)

    state_dir = PROJECT_ROOT
    v643 = _run_engine(
        "v6.4.3.1", bars, cfg,
        state_path=state_dir / "state.baseline_v643.json",
        model=V643Adapter(cfg),
    )
    v710 = _run_engine(
        "v7.1.0", bars, cfg,
        state_path=state_dir / "state.baseline_v710.json",
        model=None,  # default = MomentumStateMachine from cfg.to_v710_params()
    )

    print(f"--- v6.4.3.1 trades ---")
    _print_trade_summary(v643.trades)
    print(f"\n--- v7.1.0 trades ---")
    _print_trade_summary(v710.trades)

    _print_table(_summarise(v643), _summarise(v710))

    # Dump per-engine CSVs for forensic review.
    slug = bars.index[0].date().isoformat()
    if bars.index[-1].date() != bars.index[0].date():
        slug = f"{slug}_to_{bars.index[-1].date().isoformat()}"
    paths = {
        "v643_trades":  out_dir / f"{slug}_v643_trades.csv",
        "v643_state":   out_dir / f"{slug}_v643_state.csv",
        "v710_trades":  out_dir / f"{slug}_v710_trades.csv",
        "v710_state":   out_dir / f"{slug}_v710_state.csv",
    }
    _write_trades_csv(paths["v643_trades"], v643.trades)
    _write_state_csv(paths["v643_state"], v643.transitions)
    _write_trades_csv(paths["v710_trades"], v710.trades)
    _write_state_csv(paths["v710_state"], v710.transitions)
    for k, p in paths.items():
        print(f"{k:>12}: {p}")
    return 0


if __name__ == "__main__":
    sys.exit(run())
