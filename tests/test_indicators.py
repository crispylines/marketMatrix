"""Sanity tests for indicator functions."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from spy_alerter import indicators as ind


def _make_df(closes, volumes=None, start="2025-10-15 13:30:00", tz="UTC"):
    idx = pd.date_range(start=start, periods=len(closes), freq="1min", tz=tz)
    highs = [c + 0.1 for c in closes]
    lows = [c - 0.1 for c in closes]
    opens = [c for c in closes]
    vols = volumes if volumes is not None else [1000] * len(closes)
    return pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": vols},
        index=idx,
    )


def test_ema_monotonic_on_ramp():
    closes = list(np.linspace(100, 110, 50))
    df = _make_df(closes)
    ema9 = ind.ema(df["close"], 9)
    assert ema9.iloc[-1] > ema9.iloc[0]
    assert ema9.diff().dropna().iloc[-10:].gt(0).all()


def test_wilder_rsi_bounds_and_direction():
    # Strictly rising series -> RSI should push toward 100
    up = list(np.linspace(100, 120, 60))
    down = list(np.linspace(120, 100, 60))
    df_up = _make_df(up)
    df_dn = _make_df(down)
    rsi_up = ind.wilder_rsi(df_up["close"]).iloc[-1]
    rsi_dn = ind.wilder_rsi(df_dn["close"]).iloc[-1]
    assert rsi_up > 70
    assert rsi_dn < 30


def test_macd_shape():
    closes = list(np.sin(np.linspace(0, 6.28, 120)) * 5 + 100)
    df = _make_df(closes)
    m = ind.macd(df["close"])
    assert set(m.columns) == {"macd", "signal", "hist"}
    assert len(m) == len(df)


def test_session_vwap_resets_each_day():
    # Two sessions on different ET dates
    day1 = pd.date_range("2025-10-15 13:30", periods=5, freq="1min", tz="UTC")  # 9:30 ET
    day2 = pd.date_range("2025-10-16 13:30", periods=5, freq="1min", tz="UTC")
    idx = day1.append(day2)
    closes = [100, 101, 102, 103, 104, 200, 201, 202, 203, 204]
    df = pd.DataFrame(
        {
            "open": closes,
            "high": [c + 0.1 for c in closes],
            "low": [c - 0.1 for c in closes],
            "close": closes,
            "volume": [1000] * 10,
        },
        index=idx,
    )
    vwap = ind.session_vwap(df)
    # First bar of day2 should have VWAP ~200 (reset), not blended with day1's ~102
    assert vwap.iloc[5] == pytest.approx(200, abs=0.5)


def test_compute_all_has_expected_columns():
    closes = list(np.linspace(100, 110, 60))
    df = _make_df(closes)
    out = ind.compute_all(df)
    for col in ["ema9", "vwap", "rsi", "macd", "signal", "hist",
                "ema9_slope", "rsi_slope", "macd_slope", "hist_slope",
                "atr", "macd_state", "narrow_range"]:
        assert col in out.columns


def test_macd_state_values():
    # Construct a hist series that expands then contracts
    hist = pd.Series([0.0, 0.1, 0.2, 0.35, 0.5, 0.4, 0.2, 0.1])
    state = ind.classify_macd_state(hist)
    assert state.iloc[3] in ("expanding",)
    assert state.iloc[-1] in ("contracting",)
