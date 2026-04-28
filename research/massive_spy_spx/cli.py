"""CLI for the Massive SPY/SPX research lane."""
from __future__ import annotations

import argparse
import os
from datetime import datetime
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv

from .bot import (
    BotConfig,
    MassiveDataClient,
    backtest_detected_moves,
    build_common_indicator_summary,
    build_performance_summary,
    calculate_indicators,
    detect_significant_moves,
    export_run_artifacts,
    prepare_market_hours,
    profile_premove_conditions,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Massive SPY 1m research bot for significant move profiling."
    )
    parser.add_argument("--symbol", default="SPY")
    parser.add_argument("--start", required=True, help="YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="YYYY-MM-DD")
    parser.add_argument("--significant-move", type=float, default=0.25)
    parser.add_argument("--explosive-move", type=float, default=0.40)
    parser.add_argument("--sequence-len", type=int, default=10)
    parser.add_argument("--lookahead", type=int, default=20)
    parser.add_argument("--max-hold", type=int, default=20)
    parser.add_argument(
        "--include-synthetic-backtest",
        action="store_true",
        help="Optional: run synthetic SPX 0DTE return simulation and export backtest trades.",
    )
    parser.add_argument(
        "--include-extended-hours",
        action="store_true",
        help="Include premarket and after-hours bars.",
    )
    parser.add_argument(
        "--use-cache",
        action="store_true",
        help="Use cached candle file for this symbol if available.",
    )
    parser.add_argument(
        "--output-root",
        default="outputs/research/massive_spy_spx",
        help="Root directory for run outputs.",
    )
    parser.add_argument(
        "--run-name",
        default=None,
        help="Optional run folder name; defaults to UTC timestamp and date range.",
    )
    return parser


def _resolve_output_dir(output_root: str, run_name: str | None, start: str, end: str) -> Path:
    root = Path(output_root)
    if run_name:
        return root / run_name
    stamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    return root / f"{stamp}_{start}_to_{end}"


def run(argv: list[str] | None = None) -> int:
    project_root = Path(__file__).resolve().parents[2]
    load_dotenv(project_root / ".env")

    args = _build_parser().parse_args(argv)
    cfg = BotConfig(
        symbol=args.symbol,
        significant_move_pct=args.significant_move,
        explosive_move_pct=args.explosive_move,
        sequence_len=args.sequence_len,
        lookahead_minutes=args.lookahead,
        max_hold_minutes=args.max_hold,
        regular_hours_only=not args.include_extended_hours,
        output_root=args.output_root,
    )

    output_dir = _resolve_output_dir(cfg.output_root, args.run_name, args.start, args.end)
    cache_file = output_dir.parent / f"{cfg.symbol.lower()}_1m_data.csv"
    output_dir.mkdir(parents=True, exist_ok=True)

    if args.use_cache and cache_file.exists():
        print(f"Using cached data: {cache_file}")
        raw = pd.read_csv(cache_file)
        raw["timestamp"] = pd.to_datetime(raw["timestamp"], utc=True)
    else:
        client = MassiveDataClient(os.getenv("MASSIVE_API_KEY", ""))
        raw = client.fetch_large_range_chunked(
            symbol=cfg.symbol,
            start_date=args.start,
            end_date=args.end,
            chunk_days=30,
        )
        raw.to_csv(cache_file, index=False)

    print("Preparing market hours...")
    df = prepare_market_hours(raw, cfg.regular_hours_only)
    print("Calculating indicators...")
    df = calculate_indicators(df, cfg)
    print("Detecting significant moves...")
    moves = detect_significant_moves(df, cfg)
    print("Profiling pre-move conditions...")
    profiles = profile_premove_conditions(df, moves, cfg)
    trades = None
    if args.include_synthetic_backtest:
        print("Backtesting detected moves (synthetic model)...")
        trades = backtest_detected_moves(df, moves, cfg)
    print("Building common indicator summary...")
    common_summary = build_common_indicator_summary(profiles)
    performance = build_performance_summary(df, moves, cfg)

    export_run_artifacts(
        output_dir=output_dir,
        df=df,
        moves=moves,
        profiles=profiles,
        common_summary=common_summary,
        performance=performance,
        cfg=cfg,
        trades=trades,
    )

    print("\n=== PERFORMANCE SUMMARY ===")
    print(performance)
    print(f"\nArtifacts written to: {output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
