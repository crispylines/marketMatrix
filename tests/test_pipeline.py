"""Tests for BarPipeline driving the v7.1.0 MomentumStateMachine."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from spy_alerter.config import Config
from spy_alerter.pipeline import BarPipeline
from spy_alerter.state import StateStore
from spy_alerter.strategy_v710 import (
    MomentumStateMachine,
    StrategyV710Params,
    Signal,
)


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------

def _cfg(state_path: Path) -> Config:
    """Build a Config wired to use a tmp state path. Cooldown short enough
    that tests can opt into fast re-entries when needed."""
    cfg = Config()
    cfg.state_path = state_path
    cfg.alert_cooldown_min = 5
    return cfg


def _noisy_walk(direction: str, n_warm: int = 40, n_ramp: int = 60, seed: int = 42):
    """Same shape used in test_strategy_v710 - random walk with drift,
    noisy zero-drift warmup so Wilder RSI doesn't saturate."""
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


def _walk_pipeline(pipeline: BarPipeline, bars: pd.DataFrame):
    for ts, row in bars.iterrows():
        bar = row.copy()
        bar.name = ts
        pipeline.on_bar(bar)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_warmup_emits_no_alerts(tmp_path: Path):
    cfg = _cfg(tmp_path / "state.json")
    state = StateStore(cfg.state_path)
    pipeline = BarPipeline(cfg, state, webhook_url="", send_to_discord=False)
    _walk_pipeline(pipeline, _noisy_walk("CALL", n_warm=40, n_ramp=0))
    assert pipeline.alerts_emitted == []


def test_flat_market_emits_no_alerts(tmp_path: Path):
    cfg = _cfg(tmp_path / "state.json")
    state = StateStore(cfg.state_path)
    pipeline = BarPipeline(cfg, state, webhook_url="", send_to_discord=False)
    flat = pd.DataFrame(
        {"open": [500.0]*100, "high": [500.05]*100, "low": [499.95]*100,
         "close": [500.0]*100, "volume": [10_000]*100},
        index=pd.date_range("2025-10-15 13:30", periods=100, freq="1min", tz="UTC"),
    )
    _walk_pipeline(pipeline, flat)
    assert pipeline.alerts_emitted == []
    assert state.get_phase() == "NEUTRAL"


def test_watch_transitions_do_not_appear_in_alerts(tmp_path: Path):
    """WATCH_* signals must not be added to alerts_emitted (they're log-only)."""
    cfg = _cfg(tmp_path / "state.json")
    state = StateStore(cfg.state_path)
    pipeline = BarPipeline(cfg, state, webhook_url="", send_to_discord=False)
    _walk_pipeline(pipeline, _noisy_walk("CALL"))
    actions = {a["action"] for a in pipeline.alerts_emitted}
    assert "WATCH_CALL" not in actions
    assert "WATCH_PUT" not in actions
    assert "WATCH_FAILED" not in actions


def test_phase_persists_across_bars(tmp_path: Path):
    """The pipeline must call state.set_phase on transitions and the phase
    must be readable afterwards."""
    cfg = _cfg(tmp_path / "state.json")
    state = StateStore(cfg.state_path)
    pipeline = BarPipeline(cfg, state, webhook_url="", send_to_discord=False)
    _walk_pipeline(pipeline, _noisy_walk("CALL"))
    # Phase at end is whatever the last bar landed on - just make sure
    # it's a valid phase string and the state file actually got written.
    assert state.get_phase() in (
        "NEUTRAL", "CALL_WATCH", "PUT_WATCH", "IN_CALL", "IN_PUT"
    )
    # Reload from disk: same phase.
    assert StateStore(cfg.state_path).get_phase() == state.get_phase()


def test_full_lifecycle_call_entry_then_exit_with_pnl(tmp_path: Path):
    """Construct a series engineered to produce a CALL ENTRY then EXIT,
    then assert the EXIT alert has entry_price / exit_price / pnl_pct."""
    cfg = _cfg(tmp_path / "state.json")
    state = StateStore(cfg.state_path)
    # Use loose params so the deterministic ramp triggers reliably.
    params = StrategyV710Params(
        roc3_watch=0.0008,
        rvol_watch=1.10,
        roc3_entry=0.0010,
        rvol_entry=1.15,
        body_pct_min=0.30,
        wick_max=0.60,
        rsi_entry_call_min=45.0,
        rsi_watch_call_min=40.0,
    )
    pipeline = BarPipeline(
        cfg, state, webhook_url="", send_to_discord=False,
        strategy_params=params,
    )

    # Strong noisy ramp up then a sharp reversal that should trip exit.
    rng = np.random.default_rng(7)
    n_warm = 40
    closes: list[float] = [500.0]
    for _ in range(n_warm - 1):
        closes.append(closes[-1] + 0.25 * rng.standard_normal())
    for _ in range(40):
        closes.append(closes[-1] + 0.6 + 0.25 * rng.standard_normal())
    # Reversal: 6 strong down bars
    for _ in range(8):
        closes.append(closes[-1] - 1.2 + 0.20 * rng.standard_normal())

    opens, highs, lows, volumes = [], [], [], []
    for i, c in enumerate(closes):
        prev = closes[i - 1] if i > 0 else c
        opens.append(prev)
        highs.append(max(prev, c) + 0.05)
        lows.append(min(prev, c) - 0.05)
        volumes.append(8_000 if i < n_warm else 30_000)
    bars = pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": volumes},
        index=pd.date_range("2025-10-15 13:30", periods=len(closes),
                            freq="1min", tz="UTC"),
    )

    _walk_pipeline(pipeline, bars)

    actions = [a["action"] for a in pipeline.alerts_emitted]
    assert "ENTRY_CALL" in actions, f"expected ENTRY_CALL in {actions}"
    assert "EXIT" in actions, f"expected EXIT in {actions}"

    # First EXIT after the first ENTRY_CALL: must have PnL fields.
    entry_idx = actions.index("ENTRY_CALL")
    exit_idx = next(i for i in range(entry_idx + 1, len(actions))
                    if actions[i] == "EXIT")
    exit_alert = pipeline.alerts_emitted[exit_idx]
    assert exit_alert["entry_price"] is not None
    assert exit_alert["exit_price"] is not None
    assert exit_alert["pnl_pct"] is not None
    # Sanity: exit price is the close of an exit bar, entry price came earlier.
    assert exit_alert["entry_price"] != exit_alert["exit_price"]


def test_entry_blocked_by_cooldown_does_not_emit(tmp_path: Path):
    """If state.cooldown_elapsed() is False at the moment of entry, the
    pipeline must (a) not emit an alert, (b) not open a position, and
    (c) revert phase to NEUTRAL."""
    cfg = _cfg(tmp_path / "state.json")
    cfg.alert_cooldown_min = 999  # effectively disable cooldown elapse
    state = StateStore(cfg.state_path)

    # Pre-seed last_entry_alert_ts so the cooldown is active when the next
    # ENTRY_CALL fires.
    seed_ts = datetime(2025, 10, 15, 13, 30, tzinfo=timezone.utc)
    state.state.last_entry_alert_ts["CALL"] = seed_ts.isoformat()
    state.save()

    # A model that always wants to ENTRY_CALL on the next bar regardless
    # of indicator values, so the cooldown branch is the only thing
    # blocking the alert.
    class AlwaysEnterCall(MomentumStateMachine):
        def evaluate(self, df, current_phase):
            snap = {
                "timestamp": str(df.index[-1]),
                "price": float(df["close"].iloc[-1]),
            }
            return "IN_CALL", Signal(
                action="ENTRY_CALL", direction="bullish",
                reasons=["forced"], snapshot=snap, post_to_discord=True,
            )

    pipeline = BarPipeline(
        cfg, state, webhook_url="", send_to_discord=False,
        model=AlwaysEnterCall(),
    )

    bars = pd.DataFrame(
        {"open": [500.0]*40, "high": [500.05]*40, "low": [499.95]*40,
         "close": [500.0]*40, "volume": [10_000]*40},
        index=pd.date_range("2025-10-15 13:30", periods=40, freq="1min", tz="UTC"),
    )
    _walk_pipeline(pipeline, bars)

    # Cooldown was active throughout, so:
    assert pipeline.alerts_emitted == []
    assert state.has_position() is False
    assert state.get_phase() == "NEUTRAL"


def test_alerts_emitted_keys_back_compat(tmp_path: Path):
    """alerts_emitted entries must keep the keys that the replay summary
    depends on: time / action / tier / direction / price / reasons."""
    cfg = _cfg(tmp_path / "state.json")
    state = StateStore(cfg.state_path)
    pipeline = BarPipeline(cfg, state, webhook_url="", send_to_discord=False)

    class OnceEntryCall(MomentumStateMachine):
        def __init__(self):
            super().__init__()
            self._fired = False

        def evaluate(self, df, current_phase):
            snap = {"timestamp": str(df.index[-1]),
                    "price": float(df["close"].iloc[-1])}
            if not self._fired and current_phase == "NEUTRAL":
                self._fired = True
                return "IN_CALL", Signal(
                    action="ENTRY_CALL", direction="bullish",
                    reasons=["fire once"], snapshot=snap, post_to_discord=True,
                )
            return current_phase, Signal(snapshot=snap)

    pipeline.model = OnceEntryCall()

    bars = pd.DataFrame(
        {"open": [500.0]*40, "high": [500.05]*40, "low": [499.95]*40,
         "close": [500.0]*40, "volume": [10_000]*40},
        index=pd.date_range("2025-10-15 13:30", periods=40, freq="1min", tz="UTC"),
    )
    _walk_pipeline(pipeline, bars)

    assert len(pipeline.alerts_emitted) == 1
    a = pipeline.alerts_emitted[0]
    for key in ("time", "action", "tier", "direction", "price", "reasons"):
        assert key in a, f"alerts_emitted missing key {key}"
    assert a["tier"] == "confirmed"


def test_state_transitions_recorded(tmp_path: Path):
    """Every phase change must produce a state_transitions entry with
    prev_phase / next_phase / action / time / indicator snapshot."""
    cfg = _cfg(tmp_path / "state.json")
    state = StateStore(cfg.state_path)

    class TwoStep(MomentumStateMachine):
        """Bar 1: NEUTRAL -> CALL_WATCH. Bar 2: CALL_WATCH -> IN_CALL.
        After that: stay put."""
        def __init__(self):
            super().__init__()
            self._n = 0

        def evaluate(self, df, current_phase):
            self._n += 1
            snap = {
                "timestamp": str(df.index[-1]),
                "price": float(df["close"].iloc[-1]),
                "rsi": 60.0, "rvol": 1.5, "roc3": 0.002,
                "hist": 0.05, "hist_roc": 0.01, "body_pct": 0.7,
                "ema9": 500.0, "vwap": 499.5,
            }
            if current_phase == "NEUTRAL":
                return "CALL_WATCH", Signal(
                    action="WATCH_CALL", direction="bullish",
                    reasons=["watch"], snapshot=snap, post_to_discord=False,
                )
            if current_phase == "CALL_WATCH":
                return "IN_CALL", Signal(
                    action="ENTRY_CALL", direction="bullish",
                    reasons=["entry"], snapshot=snap, post_to_discord=True,
                )
            return current_phase, Signal(snapshot=snap)

    pipeline = BarPipeline(
        cfg, state, webhook_url="", send_to_discord=False, model=TwoStep(),
    )
    bars = pd.DataFrame(
        {"open": [500.0]*40, "high": [500.05]*40, "low": [499.95]*40,
         "close": [500.0]*40, "volume": [10_000]*40},
        index=pd.date_range("2025-10-15 13:30", periods=40, freq="1min", tz="UTC"),
    )
    _walk_pipeline(pipeline, bars)

    transitions = pipeline.state_transitions
    assert len(transitions) >= 2
    # First transition: NEUTRAL -> CALL_WATCH
    t1 = transitions[0]
    assert t1["prev_phase"] == "NEUTRAL"
    assert t1["next_phase"] == "CALL_WATCH"
    assert t1["action"] == "WATCH_CALL"
    assert t1["price"] == 500.0
    assert t1["rsi"] == 60.0
    # Second transition: CALL_WATCH -> IN_CALL
    t2 = transitions[1]
    assert t2["prev_phase"] == "CALL_WATCH"
    assert t2["next_phase"] == "IN_CALL"
    assert t2["action"] == "ENTRY_CALL"


def test_closed_trades_paired_correctly(tmp_path: Path):
    """ENTRY_CALL followed by EXIT must produce one closed_trades row
    with the correct entry/exit prices and a positive hold_minutes."""
    cfg = _cfg(tmp_path / "state.json")
    state = StateStore(cfg.state_path)

    class EntryThenExit(MomentumStateMachine):
        def __init__(self):
            super().__init__()
            self._n = 0

        def evaluate(self, df, current_phase):
            self._n += 1
            snap = {
                "timestamp": str(df.index[-1]),
                "price": float(df["close"].iloc[-1]),
            }
            if current_phase == "NEUTRAL" and self._n == 1:
                return "IN_CALL", Signal(
                    action="ENTRY_CALL", direction="bullish",
                    reasons=["entry"], snapshot=snap, post_to_discord=True,
                )
            if current_phase == "IN_CALL" and self._n == 5:
                return "NEUTRAL", Signal(
                    action="EXIT", direction="bullish",
                    reasons=["exit"], snapshot=snap, post_to_discord=True,
                )
            return current_phase, Signal(snapshot=snap)

    pipeline = BarPipeline(
        cfg, state, webhook_url="", send_to_discord=False, model=EntryThenExit(),
    )
    closes = [500.0, 500.5, 501.0, 501.5, 502.0]
    bars = pd.DataFrame(
        {"open": [499.5, 500.0, 500.5, 501.0, 501.5],
         "high": [500.6, 501.1, 501.6, 502.1, 502.6],
         "low": [499.4, 499.9, 500.4, 500.9, 501.4],
         "close": closes,
         "volume": [10_000]*5},
        index=pd.date_range("2025-10-15 13:30", periods=5, freq="1min", tz="UTC"),
    )
    # Pre-fill the warmup so the pipeline has >= 30 bars before the first
    # call. We'll feed flat bars first.
    flat = pd.DataFrame(
        {"open": [499.5]*40, "high": [499.55]*40, "low": [499.45]*40,
         "close": [499.5]*40, "volume": [10_000]*40},
        index=pd.date_range("2025-10-15 12:50", periods=40, freq="1min", tz="UTC"),
    )

    # Feed warmup with a model that does nothing (replace temporarily).
    class Noop(MomentumStateMachine):
        def evaluate(self, df, current_phase):
            return current_phase, Signal(snapshot={"price": float(df["close"].iloc[-1])})
    pipeline.model = Noop()
    _walk_pipeline(pipeline, flat)
    pipeline.model = EntryThenExit()
    _walk_pipeline(pipeline, bars)

    assert len(pipeline.closed_trades) == 1
    t = pipeline.closed_trades[0]
    assert t["direction"] == "CALL"
    assert t["entry_price"] == 500.0
    assert t["exit_price"] == 502.0
    assert t["pnl_pct"] == pytest.approx((502.0 - 500.0) / 500.0 * 100.0)
    assert t["hold_minutes"] == pytest.approx(4.0)
    assert "entry" in t["entry_reasons"]
    assert "exit" in t["exit_reasons"]


def test_open_entry_without_exit_is_not_logged_as_trade(tmp_path: Path):
    """Replay ends mid-trade: closed_trades should be empty, but the
    ENTRY is still in alerts_emitted."""
    cfg = _cfg(tmp_path / "state.json")
    state = StateStore(cfg.state_path)

    class EntryOnly(MomentumStateMachine):
        def __init__(self):
            super().__init__()
            self._fired = False

        def evaluate(self, df, current_phase):
            snap = {"timestamp": str(df.index[-1]),
                    "price": float(df["close"].iloc[-1])}
            if not self._fired and current_phase == "NEUTRAL":
                self._fired = True
                return "IN_CALL", Signal(
                    action="ENTRY_CALL", direction="bullish",
                    reasons=["entry"], snapshot=snap, post_to_discord=True,
                )
            return current_phase, Signal(snapshot=snap)

    pipeline = BarPipeline(
        cfg, state, webhook_url="", send_to_discord=False, model=EntryOnly(),
    )
    bars = pd.DataFrame(
        {"open": [500.0]*40, "high": [500.05]*40, "low": [499.95]*40,
         "close": [500.0]*40, "volume": [10_000]*40},
        index=pd.date_range("2025-10-15 13:30", periods=40, freq="1min", tz="UTC"),
    )
    _walk_pipeline(pipeline, bars)

    assert len(pipeline.alerts_emitted) == 1
    assert pipeline.alerts_emitted[0]["action"] == "ENTRY_CALL"
    assert pipeline.closed_trades == []


def test_post_to_discord_flag_respected(monkeypatch, tmp_path: Path):
    """A signal with post_to_discord=False must not call send_signal even
    if the webhook URL is set."""
    cfg = _cfg(tmp_path / "state.json")
    state = StateStore(cfg.state_path)
    sent: list = []

    def fake_send(url, signal, bar_time=None):
        sent.append((url, signal.action))
        return True

    monkeypatch.setattr("spy_alerter.pipeline.send_signal", fake_send)

    class WatchOnly(MomentumStateMachine):
        def evaluate(self, df, current_phase):
            return "CALL_WATCH", Signal(
                action="WATCH_CALL", direction="bullish",
                reasons=["watch"], snapshot={"price": 500.0},
                post_to_discord=False,
            )

    pipeline = BarPipeline(
        cfg, state, webhook_url="https://example.invalid/hook",
        send_to_discord=True, model=WatchOnly(),
    )

    bars = pd.DataFrame(
        {"open": [500.0]*40, "high": [500.05]*40, "low": [499.95]*40,
         "close": [500.0]*40, "volume": [10_000]*40},
        index=pd.date_range("2025-10-15 13:30", periods=40, freq="1min", tz="UTC"),
    )
    _walk_pipeline(pipeline, bars)

    # The watch transition occurred, but it's log-only: nothing was sent.
    assert sent == []
    # And it's not in alerts_emitted (gated by the action filter, but verified
    # for safety).
    assert all(a["action"] != "WATCH_CALL" for a in pipeline.alerts_emitted)
