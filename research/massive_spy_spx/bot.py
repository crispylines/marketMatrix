"""Standalone SPY/SPX research bot components.

This module is intentionally isolated from the live `spy_alerter` package.
It performs offline feature research against historical bars and exports
artifacts that can later inform strategy calibration.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
import requests


@dataclass
class BotConfig:
    symbol: str = "SPY"

    significant_move_pct: float = 0.25
    explosive_move_pct: float = 0.40

    sequence_len: int = 10
    lookahead_minutes: int = 20
    max_hold_minutes: int = 20

    ema_fast: int = 9
    ema_slow: int = 20
    rsi_period: int = 14

    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9

    hard_stop_pct: float = -30.0
    profit_target_pct: float = 100.0

    synthetic_delta: float = 0.45
    synthetic_gamma_boost: float = 7.5
    synthetic_theta_decay_per_min: float = 1.0

    regular_hours_only: bool = True
    output_root: str = "outputs/research/massive_spy_spx"


class MassiveDataClient:
    """Minimal Massive REST client for aggregate candle downloads."""

    def __init__(self, api_key: str):
        if not api_key:
            raise ValueError("Missing Massive API key. Set MASSIVE_API_KEY.")
        self.api_key = api_key
        self.base_url = "https://api.massive.com"

    def fetch_aggregates(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        multiplier: int = 1,
        timespan: str = "minute",
        adjusted: bool = True,
        limit: int = 50000,
    ) -> pd.DataFrame:
        url = (
            f"{self.base_url}/v2/aggs/ticker/{symbol}/range/"
            f"{multiplier}/{timespan}/{start_date}/{end_date}"
        )
        params = {
            "adjusted": str(adjusted).lower(),
            "sort": "asc",
            "limit": limit,
            "apiKey": self.api_key,
        }
        rows = []
        while True:
            response = requests.get(url, params=params, timeout=30)
            if response.status_code == 429:
                print("Rate limit hit. Sleeping 60 seconds...")
                time.sleep(60)
                continue
            if response.status_code >= 400:
                raise RuntimeError(
                    f"Massive API error {response.status_code}: {response.text}"
                )

            payload = response.json()
            for bar in payload.get("results", []):
                rows.append(
                    {
                        "timestamp": pd.to_datetime(bar["t"], unit="ms", utc=True),
                        "open": float(bar["o"]),
                        "high": float(bar["h"]),
                        "low": float(bar["l"]),
                        "close": float(bar["c"]),
                        "volume": float(bar["v"]),
                        "vwap_api": float(bar["vw"]) if "vw" in bar else np.nan,
                        "transactions": int(bar["n"]) if "n" in bar else np.nan,
                    }
                )

            next_url = payload.get("next_url")
            if not next_url:
                break
            url = next_url
            params = {"apiKey": self.api_key}

        if not rows:
            return pd.DataFrame(
                columns=[
                    "timestamp",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "vwap_api",
                    "transactions",
                ]
            )

        return (
            pd.DataFrame(rows)
            .drop_duplicates(subset=["timestamp"])
            .sort_values("timestamp")
            .reset_index(drop=True)
        )

    def fetch_large_range_chunked(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        chunk_days: int = 30,
    ) -> pd.DataFrame:
        start = datetime.fromisoformat(start_date)
        end = datetime.fromisoformat(end_date)
        chunks = []
        current = start

        while current < end:
            chunk_end = min(current + timedelta(days=chunk_days), end)
            from_str = current.date().isoformat()
            to_str = chunk_end.date().isoformat()
            print(f"Fetching {symbol} 1m bars: {from_str} -> {to_str}")
            df = self.fetch_aggregates(
                symbol=symbol,
                start_date=from_str,
                end_date=to_str,
                multiplier=1,
                timespan="minute",
            )
            if not df.empty:
                chunks.append(df)
            current = chunk_end + timedelta(days=1)

        if not chunks:
            raise RuntimeError("No data returned from Massive for this range.")

        return (
            pd.concat(chunks, ignore_index=True)
            .drop_duplicates(subset=["timestamp"])
            .sort_values("timestamp")
            .reset_index(drop=True)
        )


def prepare_market_hours(df: pd.DataFrame, regular_hours_only: bool = True) -> pd.DataFrame:
    df = df.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df["timestamp_et"] = df["timestamp"].dt.tz_convert("America/New_York")
    df["date"] = df["timestamp_et"].dt.date

    if regular_hours_only:
        start_t = pd.to_datetime("09:30").time()
        end_t = pd.to_datetime("16:00").time()
        df = df[
            (df["timestamp_et"].dt.time >= start_t)
            & (df["timestamp_et"].dt.time <= end_t)
        ].copy()

    return df.reset_index(drop=True)


def calculate_indicators(df: pd.DataFrame, cfg: BotConfig) -> pd.DataFrame:
    df = df.copy()
    df["ema_fast"] = df["close"].ewm(span=cfg.ema_fast, adjust=False).mean()
    df["ema_slow"] = df["close"].ewm(span=cfg.ema_slow, adjust=False).mean()
    df["ema_spread"] = df["ema_fast"] - df["ema_slow"]
    df["ema_spread_slope"] = df["ema_spread"].diff().fillna(0)

    typical_price = (df["high"] + df["low"] + df["close"]) / 3
    df["pv"] = typical_price * df["volume"]
    df["vwap"] = df.groupby("date")["pv"].cumsum() / df.groupby("date")["volume"].cumsum()

    delta = df["close"].diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.rolling(cfg.rsi_period).mean()
    avg_loss = loss.rolling(cfg.rsi_period).mean().replace(0, np.nan)
    rs = avg_gain / avg_loss
    df["rsi"] = (100 - (100 / (1 + rs))).fillna(50)
    df["rsi_slope"] = df["rsi"].diff().fillna(0)

    ema_macd_fast = df["close"].ewm(span=cfg.macd_fast, adjust=False).mean()
    ema_macd_slow = df["close"].ewm(span=cfg.macd_slow, adjust=False).mean()
    df["macd"] = ema_macd_fast - ema_macd_slow
    df["macd_signal"] = df["macd"].ewm(span=cfg.macd_signal, adjust=False).mean()
    df["macd_hist"] = df["macd"] - df["macd_signal"]
    df["macd_slope"] = df["macd"].diff().fillna(0)
    df["macd_hist_slope"] = df["macd_hist"].diff().fillna(0)

    df["rel_volume"] = df["volume"] / df.groupby("date")["volume"].transform(
        lambda x: x.rolling(20).mean()
    )
    df["rel_volume"] = df["rel_volume"].replace([np.inf, -np.inf], np.nan).fillna(1)

    df["body"] = df["close"] - df["open"]
    df["range"] = (df["high"] - df["low"]).replace(0, np.nan)
    df["body_strength"] = (df["body"].abs() / df["range"]).fillna(0)
    df["upper_wick"] = df["high"] - df[["open", "close"]].max(axis=1)
    df["lower_wick"] = df[["open", "close"]].min(axis=1) - df["low"]
    df["wick_balance"] = df["lower_wick"] - df["upper_wick"]

    df["above_vwap"] = df["close"] > df["vwap"]
    df["below_vwap"] = df["close"] < df["vwap"]
    df["above_ema_fast"] = df["close"] > df["ema_fast"]
    df["below_ema_fast"] = df["close"] < df["ema_fast"]
    df["green"] = df["close"] > df["open"]
    df["red"] = df["close"] < df["open"]
    return df


def detect_significant_moves(df: pd.DataFrame, cfg: BotConfig) -> pd.DataFrame:
    moves = []
    for i in range(cfg.sequence_len, len(df) - cfg.lookahead_minutes):
        current = df.iloc[i]
        future = df.iloc[i + 1 : i + 1 + cfg.lookahead_minutes]
        if future.empty:
            continue
        max_future_price = future["high"].max()
        min_future_price = future["low"].min()
        up_move_pct = ((max_future_price - current["close"]) / current["close"]) * 100
        down_move_pct = ((current["close"] - min_future_price) / current["close"]) * 100

        if up_move_pct >= cfg.significant_move_pct:
            moves.append(
                {
                    "index": i,
                    "timestamp_et": current["timestamp_et"],
                    "direction": "CALL",
                    "spy_entry": round(current["close"], 4),
                    "best_future_price": round(max_future_price, 4),
                    "move_pct": round(up_move_pct, 4),
                    "explosive": bool(up_move_pct >= cfg.explosive_move_pct),
                }
            )
        if down_move_pct >= cfg.significant_move_pct:
            moves.append(
                {
                    "index": i,
                    "timestamp_et": current["timestamp_et"],
                    "direction": "PUT",
                    "spy_entry": round(current["close"], 4),
                    "best_future_price": round(min_future_price, 4),
                    "move_pct": round(down_move_pct, 4),
                    "explosive": bool(down_move_pct >= cfg.explosive_move_pct),
                }
            )
    return pd.DataFrame(moves)


def profile_premove_conditions(df: pd.DataFrame, moves: pd.DataFrame, cfg: BotConfig) -> pd.DataFrame:
    profiles = []
    for _, move in moves.iterrows():
        i = int(move["index"])
        if i < cfg.sequence_len:
            continue
        window = df.iloc[i - cfg.sequence_len : i + 1]
        last = window.iloc[-1]
        profiles.append(
            {
                "timestamp_et": move["timestamp_et"],
                "direction": move["direction"],
                "move_pct": move["move_pct"],
                "explosive": move["explosive"],
                "rsi_now": round(last["rsi"], 3),
                "rsi_slope_now": round(last["rsi_slope"], 5),
                "rsi_slope_avg": round(window["rsi_slope"].mean(), 5),
                "rsi_min": round(window["rsi"].min(), 3),
                "rsi_max": round(window["rsi"].max(), 3),
                "macd_now": round(last["macd"], 6),
                "macd_slope_now": round(last["macd_slope"], 6),
                "macd_slope_avg": round(window["macd_slope"].mean(), 6),
                "macd_hist_now": round(last["macd_hist"], 6),
                "macd_hist_slope_now": round(last["macd_hist_slope"], 6),
                "macd_hist_slope_avg": round(window["macd_hist_slope"].mean(), 6),
                "rel_volume_now": round(last["rel_volume"], 3),
                "rel_volume_avg": round(window["rel_volume"].mean(), 3),
                "max_rel_volume": round(window["rel_volume"].max(), 3),
                "body_strength_now": round(last["body_strength"], 3),
                "body_strength_avg": round(window["body_strength"].mean(), 3),
                "above_vwap_ratio": round(window["above_vwap"].mean(), 3),
                "below_vwap_ratio": round(window["below_vwap"].mean(), 3),
                "above_ema_fast_ratio": round(window["above_ema_fast"].mean(), 3),
                "below_ema_fast_ratio": round(window["below_ema_fast"].mean(), 3),
                "ema_spread_now": round(last["ema_spread"], 6),
                "ema_spread_slope_avg": round(window["ema_spread_slope"].mean(), 6),
                "green_ratio": round(window["green"].mean(), 3),
                "red_ratio": round(window["red"].mean(), 3),
                "compression_range_pct": round(
                    ((window["high"].max() - window["low"].min()) / last["close"]) * 100,
                    4,
                ),
                "wick_balance_avg": round(window["wick_balance"].mean(), 6),
            }
        )
    return pd.DataFrame(profiles)


def simulate_spx_0dte_return(
    entry_price: float,
    future_prices: pd.Series,
    direction: str,
    cfg: BotConfig,
) -> dict:
    returns = []
    for minute_idx, price in enumerate(future_prices):
        underlying_move_pct = ((price - entry_price) / entry_price) * 100
        if direction == "PUT":
            underlying_move_pct *= -1
        synthetic_return = underlying_move_pct * cfg.synthetic_delta * cfg.synthetic_gamma_boost * 10
        synthetic_return -= minute_idx * cfg.synthetic_theta_decay_per_min
        returns.append(synthetic_return)

    if not returns:
        return {
            "max_return_pct": 0,
            "min_return_pct": 0,
            "exit_return_pct": 0,
            "stop_hit": False,
            "target_hit": False,
            "hold_minutes": 0,
        }

    max_return = max(returns)
    min_return = min(returns)
    exit_return = returns[-1]
    stop_hit = False
    target_hit = False
    hold_minutes = len(returns)

    for idx, value in enumerate(returns):
        if value <= cfg.hard_stop_pct:
            stop_hit = True
            exit_return = cfg.hard_stop_pct
            hold_minutes = idx + 1
            break
        if value >= cfg.profit_target_pct:
            target_hit = True
            exit_return = value
            hold_minutes = idx + 1
            break

    return {
        "max_return_pct": round(max_return, 2),
        "min_return_pct": round(min_return, 2),
        "exit_return_pct": round(exit_return, 2),
        "stop_hit": stop_hit,
        "target_hit": target_hit,
        "hold_minutes": hold_minutes,
    }


def backtest_detected_moves(df: pd.DataFrame, moves: pd.DataFrame, cfg: BotConfig) -> pd.DataFrame:
    trades = []
    for _, move in moves.iterrows():
        i = int(move["index"])
        current = df.iloc[i]
        future = df.iloc[i + 1 : i + 1 + cfg.max_hold_minutes]["close"]
        result = simulate_spx_0dte_return(
            entry_price=current["close"],
            future_prices=future,
            direction=move["direction"],
            cfg=cfg,
        )
        trades.append(
            {
                "timestamp_et": current["timestamp_et"],
                "direction": move["direction"],
                "spy_entry": round(current["close"], 4),
                "spy_move_pct": move["move_pct"],
                "explosive_spy_move": move["explosive"],
                **result,
            }
        )
    return pd.DataFrame(trades)


def build_common_indicator_summary(profiles: pd.DataFrame) -> pd.DataFrame:
    if profiles.empty:
        return pd.DataFrame()
    numeric_cols = profiles.select_dtypes(include=[np.number]).columns.tolist()
    summary = (
        profiles.groupby(["direction", "explosive"])[numeric_cols]
        .agg(["mean", "median", "std", "min", "max"])
        .round(4)
    )
    summary.columns = ["_".join(col).strip() for col in summary.columns.values]
    return summary.reset_index()


def build_performance_summary(
    df: pd.DataFrame,
    moves: pd.DataFrame,
    cfg: BotConfig,
) -> dict:
    if moves.empty:
        return {
            "symbol": cfg.symbol,
            "total_candles": len(df),
            "total_moves": 0,
            "message": "No significant moves detected.",
        }
    explosive_moves = moves[moves["explosive"]]
    call_moves = moves[moves["direction"] == "CALL"]
    put_moves = moves[moves["direction"] == "PUT"]
    return {
        "symbol": cfg.symbol,
        "total_candles": int(len(df)),
        "total_significant_moves": int(len(moves)),
        "total_explosive_moves": int(moves["explosive"].sum()) if not moves.empty else 0,
        "overall_avg_move_pct": round(moves["move_pct"].mean(), 4),
        "overall_median_move_pct": round(moves["move_pct"].median(), 4),
        "max_move_pct": round(moves["move_pct"].max(), 4),
        "call_move_count": int(len(call_moves)),
        "call_avg_move_pct": round(call_moves["move_pct"].mean(), 4)
        if not call_moves.empty
        else 0,
        "put_move_count": int(len(put_moves)),
        "put_avg_move_pct": round(put_moves["move_pct"].mean(), 4)
        if not put_moves.empty
        else 0,
        "explosive_move_count": int(len(explosive_moves)),
        "explosive_avg_move_pct": round(explosive_moves["move_pct"].mean(), 4)
        if not explosive_moves.empty
        else 0,
        "config": asdict(cfg),
    }


def export_run_artifacts(
    output_dir: Path,
    df: pd.DataFrame,
    moves: pd.DataFrame,
    profiles: pd.DataFrame,
    common_summary: pd.DataFrame,
    performance: dict,
    cfg: BotConfig,
    trades: Optional[pd.DataFrame] = None,
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    df.to_csv(output_dir / "spy_1m_with_indicators.csv", index=False)
    moves.to_csv(output_dir / "significant_moves.csv", index=False)
    profiles.to_csv(output_dir / "premove_profiles.csv", index=False)
    if trades is not None:
        trades.to_csv(output_dir / "backtest_trades.csv", index=False)
    common_summary.to_csv(output_dir / "common_indicator_summary.csv", index=False)

    with (output_dir / "performance_summary.json").open("w", encoding="utf-8") as f:
        json.dump(performance, f, indent=2, default=str)

    with (output_dir / "config_used.json").open("w", encoding="utf-8") as f:
        json.dump(asdict(cfg), f, indent=2, default=str)
