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
    expected = [
        # v6.4.3.1 base
        "ema9", "vwap", "rsi", "macd", "signal", "hist",
        "ema9_slope", "rsi_slope", "macd_slope", "hist_slope",
        "atr", "macd_state", "narrow_range",
        # v7.1.0 additions
        "range", "body_pct", "upper_wick", "lower_wick",
        "roc3", "avg_vol20", "rvol", "avg_range20",
        "hist_roc", "hist_accel", "rsi_roc",
    ]
    for col in expected:
        assert col in out.columns, f"missing column: {col}"


def test_macd_state_values():
    # Construct a hist series that expands then contracts
    hist = pd.Series([0.0, 0.1, 0.2, 0.35, 0.5, 0.4, 0.2, 0.1])
    state = ind.classify_macd_state(hist)
    assert state.iloc[3] in ("expanding",)
    assert state.iloc[-1] in ("contracting",)


# ---------------------------------------------------------------------------
# v7.1.0 indicator additions
# ---------------------------------------------------------------------------

def _candle(o, h, l, c, v=1000):
    """One-row OHLCV DataFrame for shape-specific candle tests."""
    idx = pd.date_range("2025-10-15 13:30", periods=1, freq="1min", tz="UTC")
    return pd.DataFrame(
        {"open": [o], "high": [h], "low": [l], "close": [c], "volume": [v]},
        index=idx,
    )


def test_body_pct_marubozu_and_doji():
    # Green marubozu: open=low, close=high -> body == range -> body_pct == 1
    df = _candle(o=100.0, h=101.0, l=100.0, c=101.0)
    out = ind.compute_all(_pad_for_compute_all(df))
    assert out["body_pct"].iloc[-1] == pytest.approx(1.0)

    # Doji: open == close -> body_pct == 0
    df = _candle(o=100.0, h=100.5, l=99.5, c=100.0)
    out = ind.compute_all(_pad_for_compute_all(df))
    assert out["body_pct"].iloc[-1] == pytest.approx(0.0)


def test_wicks_known_shape():
    # Bull bar with both wicks: open=100, close=101, high=101.5, low=99.5
    # range=2, upper_wick = (101.5-101)/2 = 0.25
    # lower_wick = (100-99.5)/2 = 0.25
    df = _candle(o=100.0, h=101.5, l=99.5, c=101.0)
    out = ind.compute_all(_pad_for_compute_all(df))
    assert out["upper_wick"].iloc[-1] == pytest.approx(0.25)
    assert out["lower_wick"].iloc[-1] == pytest.approx(0.25)


def test_zero_range_is_nan_not_divide_by_zero():
    # A bar with high == low must not blow up; body_pct / wicks must be NaN.
    df = _candle(o=100.0, h=100.0, l=100.0, c=100.0)
    out = ind.compute_all(_pad_for_compute_all(df))
    assert pd.isna(out["range"].iloc[-1])
    assert pd.isna(out["body_pct"].iloc[-1])
    assert pd.isna(out["upper_wick"].iloc[-1])
    assert pd.isna(out["lower_wick"].iloc[-1])


def test_roc3_matches_definition():
    closes = [100.0, 101.0, 102.0, 103.0, 104.0, 105.0]
    df = _make_df(closes)
    out = ind.compute_all(df)
    # roc3 at i=3 is (closes[3] - closes[0]) / closes[0] = 3/100 = 0.03
    assert out["roc3"].iloc[3] == pytest.approx(3.0 / 100.0)
    assert out["roc3"].iloc[5] == pytest.approx(3.0 / 102.0)


def test_rvol_baseline_and_spike():
    # 25 stable bars at vol=1000, then one bar at vol=5000.
    # rolling(20).mean() at the spike includes it: (19*1000 + 5000)/20 = 1200.
    # Therefore rvol on the spike bar = 5000 / 1200 = 25/6 ≈ 4.1667.
    closes = [100.0] * 26
    vols = [1000] * 25 + [5000]
    df = _make_df(closes, volumes=vols)
    out = ind.compute_all(df)
    assert out["rvol"].iloc[-1] == pytest.approx(25.0 / 6.0)
    # Mid-range stable bars should have rvol == 1.0 (uniform volume).
    assert out["rvol"].iloc[24] == pytest.approx(1.0)


def test_hist_roc_and_accel_shapes():
    closes = list(np.sin(np.linspace(0, 6.28, 120)) * 5 + 100)
    df = _make_df(closes)
    out = ind.compute_all(df)
    # hist_roc[i] should equal hist[i] - hist[i-1] where both defined.
    diff_check = (out["hist"].diff() - out["hist_roc"]).abs()
    assert diff_check.dropna().max() < 1e-12
    # hist_accel[i] should equal hist_roc[i] - hist_roc[i-1].
    accel_check = (out["hist_roc"].diff() - out["hist_accel"]).abs()
    assert accel_check.dropna().max() < 1e-12


def test_rsi_roc_matches_diff():
    closes = list(np.linspace(100, 120, 60))
    df = _make_df(closes)
    out = ind.compute_all(df)
    rsi_diff_check = (out["rsi"].diff() - out["rsi_roc"]).abs()
    assert rsi_diff_check.dropna().max() < 1e-12


def _pad_for_compute_all(df: pd.DataFrame, n: int = 30) -> pd.DataFrame:
    """Prepend n synthetic warmup bars so rolling indicators settle.

    Used by single-candle shape tests; we only assert on the last row.
    """
    idx_last = df.index[-1]
    pad_idx = pd.date_range(
        end=idx_last - pd.Timedelta(minutes=1), periods=n, freq="1min", tz="UTC"
    )
    base = df["close"].iloc[0]
    pad = pd.DataFrame(
        {
            "open": [base] * n,
            "high": [base + 0.05] * n,
            "low": [base - 0.05] * n,
            "close": [base] * n,
            "volume": [1000] * n,
        },
        index=pad_idx,
    )
    return pd.concat([pad, df])
