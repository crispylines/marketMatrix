"""Technical indicators for the v6.4.3.1 Hybrid Momentum Model.

All functions operate on pandas Series or DataFrames and are pure (no I/O,
no mutation of inputs). The DataFrame-level entrypoint is `compute_all()`,
which returns a new DataFrame with indicator columns appended.

Expected input DataFrame columns: `open`, `high`, `low`, `close`, `volume`.
Index must be a timezone-aware (or naive-UTC) `DatetimeIndex`.
"""
from __future__ import annotations

from typing import Literal

import numpy as np
import pandas as pd

ET = "America/New_York"

MacdState = Literal["expanding", "flat", "contracting"]


# ---------------------------------------------------------------------------
# Primitive indicators
# ---------------------------------------------------------------------------

def ema(series: pd.Series, span: int) -> pd.Series:
    """Standard EMA matching TradingView/most charting packages."""
    return series.ewm(span=span, adjust=False).mean()


def wilder_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """RSI using Wilder's smoothing (RMA), which matches TradingView."""
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)

    alpha = 1.0 / period
    avg_gain = gain.ewm(alpha=alpha, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=alpha, adjust=False, min_periods=period).mean()

    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    rsi = rsi.where(~((avg_loss == 0) & (avg_gain == 0)), 50.0)
    rsi = rsi.where(avg_loss != 0, 100.0)
    return rsi


def macd(
    close: pd.Series,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> pd.DataFrame:
    """MACD line, signal line, and histogram."""
    macd_line = ema(close, fast) - ema(close, slow)
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    hist = macd_line - signal_line
    return pd.DataFrame({"macd": macd_line, "signal": signal_line, "hist": hist})


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Average True Range using Wilder's smoothing."""
    high = df["high"]
    low = df["low"]
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [(high - low), (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()


def session_vwap(df: pd.DataFrame, tz: str = ET) -> pd.Series:
    """Session-anchored VWAP, reset at the start of each US/Eastern trading day.

    Uses typical price (H+L+C)/3 * volume cumulated within each ET date.
    """
    idx = df.index
    if not isinstance(idx, pd.DatetimeIndex):
        raise TypeError("DataFrame index must be a DatetimeIndex")

    if idx.tz is None:
        local = idx.tz_localize("UTC").tz_convert(tz)
    else:
        local = idx.tz_convert(tz)

    session_date = local.date
    typical = (df["high"] + df["low"] + df["close"]) / 3.0
    pv = typical * df["volume"]

    session_key = pd.Series(session_date, index=df.index)
    cum_pv = pv.groupby(session_key).cumsum()
    cum_vol = df["volume"].groupby(session_key).cumsum()
    return cum_pv / cum_vol.replace(0.0, np.nan)


# ---------------------------------------------------------------------------
# Derived helpers
# ---------------------------------------------------------------------------

def slope(series: pd.Series, window: int = 1) -> pd.Series:
    """Simple n-bar slope: current minus `window` bars ago."""
    return series - series.shift(window)


def classify_macd_state(
    hist: pd.Series,
    flat_eps: float = 1e-4,
) -> pd.Series:
    """Expanding / flat / contracting classification based on |hist| deltas.

    - expanding: |hist| growing and hist has the same sign as prior bar
    - contracting: |hist| shrinking
    - flat: |delta(|hist|)| < flat_eps
    """
    abs_hist = hist.abs()
    delta = abs_hist.diff()
    sign_prev = np.sign(hist.shift(1))
    sign_now = np.sign(hist)
    same_sign = sign_prev == sign_now

    state = pd.Series(index=hist.index, dtype="object")
    state[delta > flat_eps] = np.where(same_sign.loc[delta > flat_eps], "expanding", "flip")
    state[(delta.abs() <= flat_eps)] = "flat"
    state[delta < -flat_eps] = "contracting"
    state = state.where(state.notna(), "flat")
    return state


def narrow_range(df: pd.DataFrame, lookback: int = 20, quantile: float = 0.25) -> pd.Series:
    """True when current bar's range sits in the bottom quantile of recent ranges.

    Used as a cheap proxy for compression / chop.
    """
    rng = df["high"] - df["low"]
    threshold = rng.rolling(lookback, min_periods=lookback).quantile(quantile)
    return rng <= threshold


# ---------------------------------------------------------------------------
# One-shot bundle
# ---------------------------------------------------------------------------

def compute_all(df: pd.DataFrame, tz: str = ET) -> pd.DataFrame:
    """Return a copy of `df` with all indicator columns attached.

    Added columns (v6.4.3.1 base):
      ema9, vwap, rsi, macd, signal, hist,
      ema9_slope, rsi_slope, macd_slope, hist_slope,
      atr, macd_state, narrow_range

    Added columns (v7.1.0 additions):
      range, body_pct, upper_wick, lower_wick,
      roc3, avg_vol20, rvol, avg_range20,
      hist_roc, hist_accel, rsi_roc
    """
    required = {"open", "high", "low", "close", "volume"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"DataFrame missing required columns: {sorted(missing)}")

    out = df.copy()
    out["ema9"] = ema(out["close"], 9)
    out["vwap"] = session_vwap(out, tz=tz)

    out["rsi"] = wilder_rsi(out["close"], 14)
    macd_df = macd(out["close"])
    out["macd"] = macd_df["macd"]
    out["signal"] = macd_df["signal"]
    out["hist"] = macd_df["hist"]

    out["ema9_slope"] = slope(out["ema9"])
    out["rsi_slope"] = slope(out["rsi"])
    out["macd_slope"] = slope(out["macd"])
    out["hist_slope"] = slope(out["hist"])

    out["atr"] = atr(out, 14)
    out["macd_state"] = classify_macd_state(out["hist"])
    out["narrow_range"] = narrow_range(out)

    # ---- v7.1.0 additions --------------------------------------------------
    # Candle anatomy. Bars with high == low (no movement) get NaN range so
    # body_pct / wicks become NaN rather than dividing by zero. Strategy
    # comparisons (`> threshold`, `< threshold`) silently fail on NaN, which
    # is the desired behaviour for a no-movement bar.
    bar_range = (out["high"] - out["low"]).replace(0.0, np.nan)
    out["range"] = bar_range
    out["body_pct"] = (out["close"] - out["open"]).abs() / bar_range
    out["upper_wick"] = (out["high"] - out[["open", "close"]].max(axis=1)) / bar_range
    out["lower_wick"] = (out[["open", "close"]].min(axis=1) - out["low"]) / bar_range

    # Rate-of-change and relative volume.
    out["roc3"] = out["close"].pct_change(3)
    out["avg_vol20"] = out["volume"].rolling(20, min_periods=20).mean()
    out["rvol"] = out["volume"] / out["avg_vol20"].replace(0.0, np.nan)
    out["avg_range20"] = bar_range.rolling(20, min_periods=20).mean()

    # MACD/RSI 1st and 2nd derivatives (used by v7.1.0 entry/exit gates).
    out["hist_roc"] = out["hist"].diff()
    out["hist_accel"] = out["hist_roc"].diff()
    out["rsi_roc"] = out["rsi"].diff()

    return out
