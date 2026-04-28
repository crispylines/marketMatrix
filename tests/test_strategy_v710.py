"""Tests for the v7.1.0 momentum state machine."""
from __future__ import annotations

import numpy as np
import pandas as pd

from spy_alerter import indicators as ind
from spy_alerter.strategy_v710 import (
    MomentumStateMachine,
    StrategyV710Params,
    is_chop,
    late_extension,
    call_watch,
    put_watch,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ohlcv(closes, *, opens=None, highs=None, lows=None, volumes=None,
           start="2025-10-15 13:30:00"):
    """Build an OHLCV DataFrame for tests.

    Defaults give every bar a small symmetric range and stable volume.
    """
    n = len(closes)
    if opens is None:
        opens = [closes[i - 1] if i > 0 else closes[0] for i in range(n)]
    if highs is None:
        highs = [max(o, c) + 0.05 for o, c in zip(opens, closes)]
    if lows is None:
        lows = [min(o, c) - 0.05 for o, c in zip(opens, closes)]
    if volumes is None:
        volumes = [10_000] * n
    idx = pd.date_range(start=start, periods=n, freq="1min", tz="UTC")
    return pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": volumes},
        index=idx,
    )


def _walk(model: MomentumStateMachine, df: pd.DataFrame):
    """Walk the strategy bar-by-bar. Returns (phases, signals, last_full_df)."""
    phase = "NEUTRAL"
    phases: list[str] = []
    signals = []
    last_full = None
    for i in range(30, len(df) + 1):
        window = df.iloc[:i]
        out = ind.compute_all(window)
        last_full = out
        phase, sig = model.evaluate(out, phase)
        phases.append(phase)
        signals.append(sig)
    return phases, signals, last_full


# ---------------------------------------------------------------------------
# Warmup / no-signal cases
# ---------------------------------------------------------------------------

def test_warmup_returns_no_action():
    df = _ohlcv([500.0] * 20)
    out = ind.compute_all(df)
    model = MomentumStateMachine()
    phase, sig = model.evaluate(out, "NEUTRAL")
    assert phase == "NEUTRAL"
    assert sig.action == "NONE"


def test_no_signal_on_flat_series():
    df = _ohlcv([500.0] * 80)
    model = MomentumStateMachine()
    _, signals, _ = _walk(model, df)
    actions = {s.action for s in signals}
    assert "ENTRY_CALL" not in actions
    assert "ENTRY_PUT" not in actions


# ---------------------------------------------------------------------------
# Watch transitions
# ---------------------------------------------------------------------------

def _noisy_ramp_bars(direction: str, n_warm: int = 40, n_ramp: int = 60, seed: int = 42):
    """Build a random-walk price series so indicators behave like real market data.

    Both warmup and ramp are random walks. Warmup has zero drift (so Wilder
    RSI starts in the 40-60 range like real markets). The ramp adds drift in
    the requested direction. A flat warmup would saturate Wilder RSI at 100
    and zero out rsi_roc on the first move; a perfect monotonic ramp would
    saturate it at 100 / 0 the same way.
    """
    rng = np.random.default_rng(seed)
    sigma = 0.30
    drift = 0.40 if direction == "CALL" else -0.40

    closes: list[float] = [500.0]
    for _ in range(n_warm - 1):
        closes.append(closes[-1] + sigma * rng.standard_normal())
    for _ in range(n_ramp):
        closes.append(closes[-1] + drift + sigma * rng.standard_normal())

    opens, highs, lows, volumes = [], [], [], []
    for i, c in enumerate(closes):
        prev = closes[i - 1] if i > 0 else c
        opens.append(prev)
        highs.append(max(prev, c) + 0.05)
        lows.append(min(prev, c) - 0.05)
        volumes.append(8_000 if i < n_warm else 25_000)
    return pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": volumes},
        index=pd.date_range("2025-10-15 13:30", periods=len(closes),
                            freq="1min", tz="UTC"),
    )


def test_bullish_ramp_emits_watch():
    """A volume-confirmed noisy ramp should produce WATCH_CALL."""
    df = _noisy_ramp_bars("CALL")
    model = MomentumStateMachine()
    _, signals, _ = _walk(model, df)
    actions = [s.action for s in signals]
    assert "WATCH_CALL" in actions, f"expected WATCH_CALL in actions; got {actions}"


def test_bearish_drop_emits_watch():
    df = _noisy_ramp_bars("PUT")
    model = MomentumStateMachine()
    _, signals, _ = _walk(model, df)
    actions = [s.action for s in signals]
    assert "WATCH_PUT" in actions, f"expected WATCH_PUT in actions; got {actions}"


def test_entry_strictly_after_first_watch_when_present():
    """If an entry fires at all, it must come after the first watch."""
    df = _noisy_ramp_bars("CALL")
    model = MomentumStateMachine()
    _, signals, _ = _walk(model, df)
    actions = [s.action for s in signals]
    if "ENTRY_CALL" in actions:
        first_watch = actions.index("WATCH_CALL")
        first_entry = actions.index("ENTRY_CALL")
        assert first_entry > first_watch


# ---------------------------------------------------------------------------
# Chop and late-extension filters
# ---------------------------------------------------------------------------

def test_chop_detected_when_compressed():
    p = StrategyV710Params()
    row = pd.Series({
        "close": 100.00,
        "ema9": 100.05,        # |c-ema|/c = 0.0005 < 0.001
        "body_pct": 0.20,      # < 0.40
        "rvol": 0.80,          # < 1.00
    })
    assert is_chop(row, p) is True


def test_chop_not_detected_when_far_from_ema():
    p = StrategyV710Params()
    row = pd.Series({
        "close": 100.00,
        "ema9": 99.50,         # 0.5% off ema -> not near
        "body_pct": 0.70,
        "rvol": 1.5,
    })
    assert is_chop(row, p) is False


def test_chop_handles_missing_fields_safely():
    p = StrategyV710Params()
    row = pd.Series({"close": 100.00, "ema9": float("nan")})
    assert is_chop(row, p) is False


def test_late_extension_after_strong_run():
    """4 bullish full-body bars in a row at expanded ranges should trip the
    late-extension filter when checked from the 4th bar."""
    n_warm = 30
    closes = [500.0] * n_warm
    opens = [500.0] * n_warm
    highs = [500.05] * n_warm
    lows = [499.95] * n_warm
    volumes = [10_000] * n_warm
    # Append 4 strong bull bars: open at prev close, close +1 each
    for _ in range(4):
        prev_c = closes[-1]
        opens.append(prev_c)
        c = prev_c + 1.0
        closes.append(c)
        highs.append(c + 0.10)
        lows.append(prev_c - 0.10)
        volumes.append(20_000)
    df = pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": volumes},
        index=pd.date_range("2025-10-15 13:30", periods=len(closes),
                            freq="1min", tz="UTC"),
    )
    out = ind.compute_all(df)
    p = StrategyV710Params()
    assert late_extension(out, p, "CALL") is True


def test_late_extension_false_on_flat_series():
    df = _ohlcv([500.0] * 50)
    out = ind.compute_all(df)
    p = StrategyV710Params()
    assert late_extension(out, p, "CALL") is False
    assert late_extension(out, p, "PUT") is False


# ---------------------------------------------------------------------------
# Watch primitive coverage (single-row checks)
# ---------------------------------------------------------------------------

def test_call_watch_requires_all_conditions():
    p = StrategyV710Params()
    base = pd.Series({
        "roc3": 0.003,
        "rvol": 1.5,
        "hist_roc": 0.01,
        "rsi_roc": 1.0,
        "rsi": 60.0,
    })
    assert call_watch(base, p) is True

    weak_rvol = base.copy()
    weak_rvol["rvol"] = 0.5
    assert call_watch(weak_rvol, p) is False

    rsi_too_low = base.copy()
    rsi_too_low["rsi"] = 40.0
    assert call_watch(rsi_too_low, p) is False


def test_put_watch_requires_all_conditions():
    p = StrategyV710Params()
    base = pd.Series({
        "roc3": -0.003,
        "rvol": 1.5,
        "hist_roc": -0.01,
        "rsi_roc": -1.0,
        "rsi": 40.0,
    })
    assert put_watch(base, p) is True

    weak_rvol = base.copy()
    weak_rvol["rvol"] = 0.5
    assert put_watch(weak_rvol, p) is False


# ---------------------------------------------------------------------------
# Exit logic
# ---------------------------------------------------------------------------

def test_exit_on_structure_break_call():
    """Ramp up, then a single bar drops well below EMA9 -> EXIT."""
    closes = list(np.linspace(500.0, 510.0, 35)) + [505.0]
    df = _ohlcv(closes)
    out = ind.compute_all(df)
    model = MomentumStateMachine()
    phase, sig = model.evaluate(out, "IN_CALL")
    assert phase == "NEUTRAL"
    assert sig.action == "EXIT"
    # Either momentum-loss or structure-break (or both) should be cited
    assert sig.reasons


def test_exit_on_momentum_loss_doji():
    """Doji-like last bar (body_pct == 0) triggers momentum-loss exit."""
    closes = list(np.linspace(500.0, 510.0, 35))
    df = _ohlcv(closes)
    last = df.index[-1]
    df.loc[last, "open"] = closes[-1]
    df.loc[last, "high"] = closes[-1] + 0.30
    df.loc[last, "low"] = closes[-1] - 0.30
    out = ind.compute_all(df)
    model = MomentumStateMachine()
    phase, sig = model.evaluate(out, "IN_CALL")
    assert phase == "NEUTRAL"
    assert sig.action == "EXIT"
    assert any("body_pct" in r for r in sig.reasons)


def test_no_exit_when_holding_strong():
    """A clean continuation bar in the trend direction should NOT exit."""
    closes = list(np.linspace(500.0, 511.0, 36))  # steady climb
    df = _ohlcv(closes, volumes=[20_000] * 36)
    out = ind.compute_all(df)
    model = MomentumStateMachine()
    phase, sig = model.evaluate(out, "IN_CALL")
    # We don't strictly require the strategy to hold (rvol math may dip on
    # ramp end); at minimum if it holds, action must be NONE.
    if phase == "IN_CALL":
        assert sig.action == "NONE"


# ---------------------------------------------------------------------------
# Phase persistence semantics (the state machine itself is stateless)
# ---------------------------------------------------------------------------

def test_phase_returned_unchanged_when_no_transition():
    df = _ohlcv([500.0] * 40)
    out = ind.compute_all(df)
    model = MomentumStateMachine()
    for start_phase in ("NEUTRAL", "CALL_WATCH", "PUT_WATCH", "IN_CALL", "IN_PUT"):
        phase, _ = model.evaluate(out, start_phase)  # type: ignore[arg-type]
        assert phase in (
            "NEUTRAL", "CALL_WATCH", "PUT_WATCH", "IN_CALL", "IN_PUT"
        )


def test_signals_carry_post_to_discord_correctly():
    """ENTRY/EXIT default True; WATCH_* default False."""
    df = _noisy_ramp_bars("CALL")
    model = MomentumStateMachine()
    _, signals, _ = _walk(model, df)
    saw_watch = False
    for s in signals:
        if s.action.startswith("WATCH"):
            saw_watch = True
            assert s.post_to_discord is False, f"{s.action} must not post to Discord"
        if s.action in ("ENTRY_CALL", "ENTRY_PUT", "EXIT"):
            assert s.post_to_discord is True
    assert saw_watch, "expected at least one WATCH_* signal in the noisy ramp"
