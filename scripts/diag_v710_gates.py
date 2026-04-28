r"""Diagnostic: how often does each v7.1.0 watch / entry condition fire
on a real Alpaca historical session?

Run as::

    python scripts\diag_v710_gates.py --date 2026-04-22

Reports, for each ingredient of the watch and entry gates, the percentage
of post-warmup bars on which the condition is True. Helps explain why
the strategy is producing zero alerts on a given day.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd

from spy_alerter import indicators as ind
from spy_alerter.config import Config, setup_logging
from spy_alerter.feed import AlpacaHistoricalFeed, CsvBarFeed


def _parse_date(s: str):
    return datetime.strptime(s, "%Y-%m-%d").date()


def main():
    p = argparse.ArgumentParser()
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--csv", type=Path)
    src.add_argument("--date", type=_parse_date)
    p.add_argument("--symbol", default="SPY")
    args = p.parse_args()

    cfg = Config.load()
    setup_logging(cfg)
    params = cfg.to_v710_params()

    if args.csv:
        bars = CsvBarFeed(args.csv).load()
    else:
        feed = AlpacaHistoricalFeed(
            cfg.alpaca_api_key_id, cfg.alpaca_api_secret_key,
            symbol=args.symbol, feed=cfg.alpaca_data_feed,
            cache_dir=cfg.cache_dir,
        )
        bars = feed.load(start=args.date, end=args.date)

    df = ind.compute_all(bars).iloc[30:]  # drop warmup
    n = len(df)
    print(f"\nAnalyzing {n} post-warmup bars on {df.index[0].date()}")
    print(f"Price range: {df['close'].min():.2f} -> {df['close'].max():.2f}\n")

    print(f"Active v7.1.0 thresholds (from Config + .env):")
    print(f"  roc3_watch              = {params.roc3_watch}")
    print(f"  rvol_watch              = {params.rvol_watch}")
    print(f"  rsi_watch_call_min      = {params.rsi_watch_call_min}")
    print(f"  rsi_watch_put_max       = {params.rsi_watch_put_max}")
    print(f"  roc3_entry              = {params.roc3_entry}")
    print(f"  rvol_entry              = {params.rvol_entry}")
    print(f"  body_pct_min            = {params.body_pct_min}")

    def pct(mask):
        return f"{(mask.sum() / n * 100):.1f}%"

    print("\n=== Indicator distributions ===")
    for col in ("roc3", "rvol", "rsi", "rsi_roc",
                "hist", "hist_roc", "body_pct"):
        s = df[col].dropna()
        if len(s) == 0:
            print(f"{col:<14} (all NaN)")
            continue
        print(
            f"{col:<14}  min={s.min():+.5f}  p10={s.quantile(0.1):+.5f}  "
            f"p50={s.median():+.5f}  p90={s.quantile(0.9):+.5f}  "
            f"max={s.max():+.5f}"
        )

    print("\n=== Single-condition firing rate (all bars) ===")
    print(f"|roc3| >  {params.roc3_watch:<7}  : "
          f"{pct(df['roc3'].abs() > params.roc3_watch)}")
    print(f"rvol  >= {params.rvol_watch:<7}  : "
          f"{pct(df['rvol'] >= params.rvol_watch)}")
    print(f"rsi   >  {params.rsi_watch_call_min:<7}  : "
          f"{pct(df['rsi'] > params.rsi_watch_call_min)}")
    print(f"rsi   <  {params.rsi_watch_put_max:<7}  : "
          f"{pct(df['rsi'] < params.rsi_watch_put_max)}")
    print(f"rsi_roc != 0          : {pct(df['rsi_roc'].fillna(0) != 0)}")
    print(f"hist_roc != 0         : {pct(df['hist_roc'].fillna(0) != 0)}")

    print("\n=== Watch gate (joint conditions) ===")
    call_w = (
        (df["roc3"] > params.roc3_watch)
        & (df["rvol"] >= params.rvol_watch)
        & (df["hist_roc"] > 0)
        & (df["rsi_roc"] > 0)
        & (df["rsi"] > params.rsi_watch_call_min)
    )
    put_w = (
        (df["roc3"] < -params.roc3_watch)
        & (df["rvol"] >= params.rvol_watch)
        & (df["hist_roc"] < 0)
        & (df["rsi_roc"] < 0)
        & (df["rsi"] < params.rsi_watch_put_max)
    )
    print(f"call_watch fires      : {pct(call_w.fillna(False))}")
    print(f"put_watch  fires      : {pct(put_w.fillna(False))}")

    # Drop conditions one at a time to see which one is the bottleneck.
    print("\n=== Watch failure mode (drop one condition at a time, CALL side) ===")
    base_call = pd.Series(True, index=df.index)
    conds = {
        "roc3 > 0.0015":      df["roc3"] > params.roc3_watch,
        "rvol >= 1.20":       df["rvol"] >= params.rvol_watch,
        "hist_roc > 0":       df["hist_roc"] > 0,
        "rsi_roc > 0":        df["rsi_roc"] > 0,
        "rsi > 45":           df["rsi"] > params.rsi_watch_call_min,
    }
    for drop_name in conds:
        keep = base_call.copy()
        for name, mask in conds.items():
            if name == drop_name:
                continue
            keep &= mask.fillna(False)
        print(f"  if we drop [{drop_name:<14}] -> "
              f"call_watch fires {pct(keep)}")


if __name__ == "__main__":
    main()
