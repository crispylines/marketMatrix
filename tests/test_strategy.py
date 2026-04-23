"""End-to-end strategy sanity tests against synthetic series."""
from __future__ import annotations

import numpy as np
import pandas as pd

from spy_alerter import indicators as ind
from spy_alerter.config import Config
from spy_alerter.strategy import HybridMomentumModel


def _bars(closes, start="2025-10-15 13:30:00"):
    idx = pd.date_range(start=start, periods=len(closes), freq="1min", tz="UTC")
    return pd.DataFrame(
        {
            "open": closes,
            "high": [c + 0.05 for c in closes],
            "low": [c - 0.05 for c in closes],
            "close": closes,
            "volume": [10_000] * len(closes),
        },
        index=idx,
    )


def _scan_entries(model, df):
    """Walk forward bar-by-bar and collect every non-NONE entry signal."""
    signals = []
    for i in range(40, len(df) + 1):
        window = df.iloc[:i]
        out = ind.compute_all(window)
        sig = model.classify_entry(out)
        if sig.action != "NONE":
            signals.append((i - 1, sig))
    return signals


def _scan_exits(model, df, position):
    signals = []
    for i in range(40, len(df) + 1):
        window = df.iloc[:i]
        out = ind.compute_all(window)
        sig = model.exit_signal(out, position)
        if sig.action == "EXIT":
            signals.append((i - 1, sig))
    return signals


def test_no_signal_on_flat_series():
    cfg = Config()
    model = HybridMomentumModel(cfg)
    closes = [500.0] * 80
    df = _bars(closes)
    signals = _scan_entries(model, df)
    assert signals == []


def test_bullish_signal_on_clean_ramp():
    cfg = Config()
    model = HybridMomentumModel(cfg)
    # Plateau then steady ramp; strategy should fire somewhere during the ramp.
    closes = [500.0] * 40 + list(np.linspace(500.0, 510.0, 40))
    df = _bars(closes)
    signals = _scan_entries(model, df)
    calls = [s for _, s in signals if s.action == "ENTRY_CALL"]
    assert calls, "expected at least one ENTRY_CALL during the ramp"
    assert any(s.tier in ("early", "confirmed") for s in calls)


def test_bearish_signal_on_clean_drop():
    cfg = Config()
    model = HybridMomentumModel(cfg)
    closes = [500.0] * 40 + list(np.linspace(500.0, 490.0, 40))
    df = _bars(closes)
    signals = _scan_entries(model, df)
    puts = [s for _, s in signals if s.action == "ENTRY_PUT"]
    assert puts, "expected at least one ENTRY_PUT during the drop"


def test_no_entry_during_warmup():
    cfg = Config()
    model = HybridMomentumModel(cfg)
    closes = list(np.linspace(500.0, 505.0, 20))  # <30 bars
    df = ind.compute_all(_bars(closes))
    sig = model.classify_entry(df)
    assert sig.action == "NONE"


def test_exit_on_reversal_against_call():
    cfg = Config()
    model = HybridMomentumModel(cfg)
    # Plateau, ramp up above VWAP, then sharp reversal back below it.
    up = [500.0] * 30 + list(np.linspace(500.0, 512.0, 40))
    down = list(np.linspace(512.0, 490.0, 30))
    df = _bars(up + down)
    exits = _scan_exits(model, df, "CALL")
    assert exits, "expected at least one EXIT during the reversal"
