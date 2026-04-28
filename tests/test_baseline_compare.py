"""Tests for the V643Adapter shim that lets v6.4.3.1's HybridMomentumModel
drive the v7.1.0 pipeline.

We don't validate v6.4.3.1's strategy logic itself here (it has its own
test suite); we just verify the adapter routes correctly and produces
phase transitions the new pipeline can consume.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from spy_alerter import indicators as ind
from spy_alerter.config import Config
from spy_alerter.strategy_v643_adapter import V643Adapter


def _flat_df(n: int = 35) -> pd.DataFrame:
    """Run real indicators over flat bars so every column the v6.4.3.1
    strategy reads (ema9_slope, etc.) actually exists. Flat data ->
    NaN/zero indicator values -> structure_state returns 'unclear' ->
    adapter returns NEUTRAL/no-op."""
    idx = pd.date_range("2025-10-15 13:30", periods=n, freq="1min", tz="UTC")
    raw = pd.DataFrame(
        {
            "open": [500.0]*n, "high": [500.05]*n, "low": [499.95]*n,
            "close": [500.0]*n, "volume": [10_000]*n,
        },
        index=idx,
    )
    return ind.compute_all(raw)


def test_adapter_returns_signal_with_evaluate_signature():
    """Adapter must accept (df, current_phase) and return (next_phase, signal)
    with .action / .direction / .reasons / .snapshot attributes."""
    adapter = V643Adapter(Config())
    df = _flat_df()
    next_phase, sig = adapter.evaluate(df, "NEUTRAL")
    assert isinstance(next_phase, str)
    assert hasattr(sig, "action")
    assert hasattr(sig, "direction")
    assert hasattr(sig, "reasons")
    assert hasattr(sig, "snapshot")


def test_adapter_routes_in_call_to_exit_signal():
    """When current_phase is IN_CALL, adapter must call exit_signal('CALL')
    and never produce an ENTRY action."""
    adapter = V643Adapter(Config())
    df = _flat_df()
    next_phase, sig = adapter.evaluate(df, "IN_CALL")
    assert sig.action != "ENTRY_CALL"
    assert sig.action != "ENTRY_PUT"
    # If exit_signal returned EXIT, we must transition to NEUTRAL; else stay
    # in IN_CALL.
    assert next_phase in ("NEUTRAL", "IN_CALL")


def test_adapter_routes_in_put_to_exit_signal():
    adapter = V643Adapter(Config())
    df = _flat_df()
    next_phase, sig = adapter.evaluate(df, "IN_PUT")
    assert sig.action not in ("ENTRY_CALL", "ENTRY_PUT")
    assert next_phase in ("NEUTRAL", "IN_PUT")


def test_adapter_treats_watch_phases_like_neutral():
    """v6.4.3.1 has no WATCH concept. Any non-IN_* phase is routed to
    classify_entry, which on flat synthetic data returns NONE -> NEUTRAL."""
    adapter = V643Adapter(Config())
    df = _flat_df()
    for phase_in in ("NEUTRAL", "CALL_WATCH", "PUT_WATCH"):
        next_phase, sig = adapter.evaluate(df, phase_in)
        assert sig.action in ("NONE", "ENTRY_CALL", "ENTRY_PUT")
        if sig.action == "NONE":
            assert next_phase == "NEUTRAL"
        elif sig.action == "ENTRY_CALL":
            assert next_phase == "IN_CALL"
        elif sig.action == "ENTRY_PUT":
            assert next_phase == "IN_PUT"


def test_adapter_warmup_returns_neutral_no_op():
    """<30 bars: classify_entry returns Signal(action='NONE', ...).
    Adapter must surface that as (NEUTRAL, NONE-signal)."""
    adapter = V643Adapter(Config())
    df = _flat_df(n=10)
    next_phase, sig = adapter.evaluate(df, "NEUTRAL")
    assert sig.action == "NONE"
    assert next_phase == "NEUTRAL"
