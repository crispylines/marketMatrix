"""SPY/SPX Momentum Model v7.1.0 - state-driven strategy.

State machine::

    NEUTRAL --(call_watch)--> CALL_WATCH --(call_entry)--> IN_CALL --(exit)--> NEUTRAL
            --(put_watch)---> PUT_WATCH  --(put_entry)---> IN_PUT  --(exit)--> NEUTRAL

Compared to v6.4.3.1, v7.1.0:

- Forces two consecutive bars of evidence (watch -> entry) before alerting.
- Replaces VWAP+EMA structure with EMA9 + ROC3 + RVOL gating.
- Adds explicit chop and late-extension filters.
- Gates entries on candle anatomy (body_pct, wicks).
- Uses simpler exits: any one of momentum-loss conditions OR structure-break
  (close on the wrong side of EMA9).

The reference v7.1.0 implementation was a vectorized backtest. This module
exposes a `MomentumStateMachine.evaluate(df, current_phase)` that processes
the *last* row of the rolling DataFrame, matching how `BarPipeline` works.

The caller (typically `BarPipeline`) is responsible for persisting the phase
between bars; the state machine itself is stateless.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import pandas as pd


Phase = Literal["NEUTRAL", "CALL_WATCH", "PUT_WATCH", "IN_CALL", "IN_PUT"]
Action = Literal[
    "NONE",
    "WATCH_CALL", "WATCH_PUT", "WATCH_FAILED",
    "ENTRY_CALL", "ENTRY_PUT",
    "EXIT",
]
Direction = Literal["bullish", "bearish", "unclear"]

ALL_PHASES: tuple[Phase, ...] = (
    "NEUTRAL", "CALL_WATCH", "PUT_WATCH", "IN_CALL", "IN_PUT",
)


@dataclass
class Signal:
    """Outcome of a single bar evaluation."""

    action: Action = "NONE"
    direction: Direction = "unclear"
    reasons: list[str] = field(default_factory=list)
    snapshot: dict = field(default_factory=dict)
    post_to_discord: bool = False


@dataclass
class StrategyV710Params:
    """Tunable thresholds.

    Defaults are calibrated for SPY 1-min bars in a normal-volatility
    regime (Task 8 baseline analysis on 2026-04-22 / 2026-04-17). The
    original v7.1.0 spec values were tighter (roc3_watch=0.0015,
    roc3_entry=0.002, rvol_watch=1.20, rvol_entry=1.30, body_pct_min=
    0.50) but proved unreachable on routine SPY 1-min sessions where
    intraday range is < 0.5%. To restore the stricter spec values,
    set them in ``.env`` (see ``.env.example``).
    """

    # Watch thresholds (loose - first half of two-bar confirmation)
    roc3_watch: float = 0.0005
    rvol_watch: float = 1.10
    rsi_watch_call_min: float = 45.0
    rsi_watch_put_max: float = 55.0

    # Entry thresholds (strict - second bar of confirmation)
    roc3_entry: float = 0.0008
    rvol_entry: float = 1.20
    rsi_entry_call_min: float = 48.0
    rsi_entry_put_max: float = 52.0
    body_pct_min: float = 0.40
    wick_max: float = 0.35
    range_shrink_max: float = 0.80  # row.range >= prev.range * range_shrink_max

    # Chop filter
    chop_ema_dist: float = 0.001
    chop_body_max: float = 0.40
    chop_rvol_max: float = 1.00

    # Late-extension filter
    late_ext_lookback: int = 3
    late_ext_range_mult: float = 1.30
    late_ext_min_expanded: int = 2

    # Exit thresholds
    exit_body_max: float = 0.30
    exit_rvol_max: float = 1.00
    exit_rsi_delta_min: float = 3.0
    exit_hist_roc_floor: float = 0.001


# ---------------------------------------------------------------------------
# Filter primitives
# ---------------------------------------------------------------------------

def is_chop(row: pd.Series, p: StrategyV710Params) -> bool:
    """Compression / low-conviction filter."""
    close = row.get("close")
    ema9 = row.get("ema9")
    body_pct = row.get("body_pct")
    rvol = row.get("rvol")
    if any(pd.isna(v) for v in (close, ema9, body_pct, rvol)) or close == 0:
        return False
    near_ema = abs(close - ema9) / close < p.chop_ema_dist
    small_body = body_pct < p.chop_body_max
    low_vol = rvol < p.chop_rvol_max
    return bool(near_ema and small_body and low_vol)


def late_extension(df: pd.DataFrame, p: StrategyV710Params, direction: str) -> bool:
    """True if the last K bars all moved in `direction` with several expanded ranges.

    Used to block CHASE entries after the move is mostly done. Looks at the
    K bars immediately *before* the current bar (so the current bar is not
    counted in the trend assessment).
    """
    k = p.late_ext_lookback
    if len(df) < k + 1:
        return False
    recent = df.iloc[-(k + 1):-1]
    if len(recent) < k:
        return False
    if direction == "CALL":
        same = int((recent["close"] > recent["open"]).sum())
    else:
        same = int((recent["close"] < recent["open"]).sum())
    expanded = int(
        (recent["range"] > recent["avg_range20"] * p.late_ext_range_mult)
        .fillna(False)
        .sum()
    )
    return same >= k and expanded >= p.late_ext_min_expanded


# ---------------------------------------------------------------------------
# Watch / entry / exit gates
# ---------------------------------------------------------------------------

def call_watch(row: pd.Series, p: StrategyV710Params) -> bool:
    return _all_pass([
        row.get("roc3", np.nan) > p.roc3_watch,
        row.get("rvol", np.nan) >= p.rvol_watch,
        row.get("hist_roc", np.nan) > 0,
        row.get("rsi_roc", np.nan) > 0,
        row.get("rsi", np.nan) > p.rsi_watch_call_min,
    ])


def put_watch(row: pd.Series, p: StrategyV710Params) -> bool:
    return _all_pass([
        row.get("roc3", np.nan) < -p.roc3_watch,
        row.get("rvol", np.nan) >= p.rvol_watch,
        row.get("hist_roc", np.nan) < 0,
        row.get("rsi_roc", np.nan) < 0,
        row.get("rsi", np.nan) < p.rsi_watch_put_max,
    ])


def call_entry(df: pd.DataFrame, p: StrategyV710Params) -> bool:
    if len(df) < 2:
        return False
    row = df.iloc[-1]
    prev = df.iloc[-2]
    return _all_pass([
        not is_chop(row, p),
        not late_extension(df, p, "CALL"),
        row.get("close", np.nan) > row.get("ema9", np.nan),
        row.get("roc3", np.nan) > p.roc3_entry,
        row.get("body_pct", np.nan) > p.body_pct_min,
        row.get("lower_wick", np.nan) < p.wick_max,
        row.get("rvol", np.nan) >= p.rvol_entry,
        row.get("hist_roc", np.nan) > 0,
        row.get("hist_accel", np.nan) >= 0,
        row.get("rsi", np.nan) > p.rsi_entry_call_min,
        row.get("rsi_roc", np.nan) > 0,
        row.get("range", np.nan) >= prev.get("range", np.nan) * p.range_shrink_max,
    ])


def put_entry(df: pd.DataFrame, p: StrategyV710Params) -> bool:
    if len(df) < 2:
        return False
    row = df.iloc[-1]
    prev = df.iloc[-2]
    return _all_pass([
        not is_chop(row, p),
        not late_extension(df, p, "PUT"),
        row.get("close", np.nan) < row.get("ema9", np.nan),
        row.get("roc3", np.nan) < -p.roc3_entry,
        row.get("body_pct", np.nan) > p.body_pct_min,
        row.get("upper_wick", np.nan) < p.wick_max,
        row.get("rvol", np.nan) >= p.rvol_entry,
        row.get("hist_roc", np.nan) < 0,
        row.get("hist_accel", np.nan) <= 0,
        row.get("rsi", np.nan) < p.rsi_entry_put_max,
        row.get("rsi_roc", np.nan) < 0,
        row.get("range", np.nan) >= prev.get("range", np.nan) * p.range_shrink_max,
    ])


def exit_signal_v710(
    row: pd.Series,
    prev: pd.Series,
    position: str,
    p: StrategyV710Params,
) -> tuple[bool, list[str]]:
    """Returns (should_exit, reasons)."""
    reasons: list[str] = []

    body_pct = row.get("body_pct", np.nan)
    rvol = row.get("rvol", np.nan)
    rsi = row.get("rsi", np.nan)
    rsi_prev = prev.get("rsi", np.nan)
    hist_roc = row.get("hist_roc", np.nan)

    if not pd.isna(body_pct) and body_pct < p.exit_body_max:
        reasons.append(f"body_pct {body_pct:.2f} < {p.exit_body_max}")
    if not pd.isna(rvol) and rvol < p.exit_rvol_max:
        reasons.append(f"rvol {rvol:.2f} < {p.exit_rvol_max}")
    if not pd.isna(rsi) and not pd.isna(rsi_prev):
        rsi_delta = abs(rsi - rsi_prev)
        if rsi_delta >= p.exit_rsi_delta_min:
            reasons.append(f"|RSI delta| {rsi_delta:.2f} >= {p.exit_rsi_delta_min}")
    if not pd.isna(hist_roc) and abs(hist_roc) < p.exit_hist_roc_floor:
        reasons.append(f"|hist_roc| {abs(hist_roc):.4f} < {p.exit_hist_roc_floor}")

    close = row.get("close", np.nan)
    ema9 = row.get("ema9", np.nan)
    if not pd.isna(close) and not pd.isna(ema9):
        if position == "CALL" and close < ema9:
            reasons.append("close < EMA9 (structure break)")
        if position == "PUT" and close > ema9:
            reasons.append("close > EMA9 (structure break)")

    return (len(reasons) > 0, reasons)


def _all_pass(checks: list) -> bool:
    """True iff every check is a non-NaN truthy value."""
    for c in checks:
        if isinstance(c, (bool, np.bool_)):
            if not bool(c):
                return False
            continue
        if pd.isna(c) or not c:
            return False
    return True


# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------

class MomentumStateMachine:
    """Stateless evaluator. The current Phase lives in the caller."""

    def __init__(self, params: StrategyV710Params | None = None):
        self.p = params or StrategyV710Params()

    # ---- public entry point ------------------------------------------------
    def evaluate(
        self,
        df: pd.DataFrame,
        current_phase: Phase,
    ) -> tuple[Phase, Signal]:
        """Evaluate the last bar against `current_phase`.

        Returns ``(next_phase, signal)``. The caller persists ``next_phase``.
        ``signal.post_to_discord`` controls whether the alert layer should
        actually fire an embed (only ENTRY_* and EXIT default to True;
        WATCH_* are log-only).
        """
        if len(df) < 30:
            return current_phase, Signal(
                reasons=["warming up (<30 bars)"], snapshot=self._snapshot(df),
            )

        row = df.iloc[-1]
        prev = df.iloc[-2]
        snap = self._snapshot(df)

        if current_phase == "NEUTRAL":
            if call_watch(row, self.p):
                return "CALL_WATCH", Signal(
                    action="WATCH_CALL", direction="bullish",
                    reasons=["call_watch criteria met"], snapshot=snap,
                    post_to_discord=False,
                )
            if put_watch(row, self.p):
                return "PUT_WATCH", Signal(
                    action="WATCH_PUT", direction="bearish",
                    reasons=["put_watch criteria met"], snapshot=snap,
                    post_to_discord=False,
                )
            return "NEUTRAL", Signal(reasons=["no setup"], snapshot=snap)

        if current_phase == "CALL_WATCH":
            if call_entry(df, self.p):
                return "IN_CALL", Signal(
                    action="ENTRY_CALL", direction="bullish",
                    reasons=self._entry_reasons(row, "CALL"),
                    snapshot=snap, post_to_discord=True,
                )
            if (not call_watch(row, self.p)) or is_chop(row, self.p):
                why = ["call_watch lost"] if not call_watch(row, self.p) else ["chop"]
                return "NEUTRAL", Signal(
                    action="WATCH_FAILED", direction="bullish",
                    reasons=why, snapshot=snap, post_to_discord=False,
                )
            return "CALL_WATCH", Signal(reasons=["watch holding"], snapshot=snap)

        if current_phase == "PUT_WATCH":
            if put_entry(df, self.p):
                return "IN_PUT", Signal(
                    action="ENTRY_PUT", direction="bearish",
                    reasons=self._entry_reasons(row, "PUT"),
                    snapshot=snap, post_to_discord=True,
                )
            if (not put_watch(row, self.p)) or is_chop(row, self.p):
                why = ["put_watch lost"] if not put_watch(row, self.p) else ["chop"]
                return "NEUTRAL", Signal(
                    action="WATCH_FAILED", direction="bearish",
                    reasons=why, snapshot=snap, post_to_discord=False,
                )
            return "PUT_WATCH", Signal(reasons=["watch holding"], snapshot=snap)

        if current_phase == "IN_CALL":
            triggered, reasons = exit_signal_v710(row, prev, "CALL", self.p)
            if triggered:
                return "NEUTRAL", Signal(
                    action="EXIT", direction="bullish",
                    reasons=reasons, snapshot=snap, post_to_discord=True,
                )
            return "IN_CALL", Signal(reasons=["holding CALL"], snapshot=snap)

        if current_phase == "IN_PUT":
            triggered, reasons = exit_signal_v710(row, prev, "PUT", self.p)
            if triggered:
                return "NEUTRAL", Signal(
                    action="EXIT", direction="bearish",
                    reasons=reasons, snapshot=snap, post_to_discord=True,
                )
            return "IN_PUT", Signal(reasons=["holding PUT"], snapshot=snap)

        return current_phase, Signal(
            reasons=[f"unknown phase {current_phase}"], snapshot=snap,
        )

    # ---- snapshot helpers --------------------------------------------------
    def _entry_reasons(self, row: pd.Series, direction: str) -> list[str]:
        return [
            f"{direction} entry confirmed",
            f"close {_f(row.get('close'))} vs EMA9 {_f(row.get('ema9'))}",
            f"ROC3 {_fmt(row.get('roc3'), 4)}",
            f"RVOL {_fmt(row.get('rvol'), 2)}",
            f"body_pct {_fmt(row.get('body_pct'), 2)}",
            f"RSI {_fmt(row.get('rsi'), 1)} (delta {_fmt(row.get('rsi_roc'), 2)})",
            f"hist_roc {_fmt(row.get('hist_roc'), 4)}, "
            f"hist_accel {_fmt(row.get('hist_accel'), 4)}",
        ]

    def _snapshot(self, df: pd.DataFrame) -> dict:
        if len(df) == 0:
            return {}
        last = df.iloc[-1]
        ts = last.name.isoformat() if hasattr(last.name, "isoformat") else str(last.name)
        return {
            "timestamp": ts,
            "price": _f(last.get("close")),
            "ema9": _f(last.get("ema9")),
            "vwap": _f(last.get("vwap")),
            "rsi": _f(last.get("rsi")),
            "rsi_roc": _f(last.get("rsi_roc")),
            "macd": _f(last.get("macd")),
            "hist": _f(last.get("hist")),
            "hist_roc": _f(last.get("hist_roc")),
            "hist_accel": _f(last.get("hist_accel")),
            "rvol": _f(last.get("rvol")),
            "body_pct": _f(last.get("body_pct")),
            "roc3": _f(last.get("roc3")),
            "atr": _f(last.get("atr")),
        }


def _f(x):
    if x is None or pd.isna(x):
        return None
    return float(x)


def _fmt(x, digits: int) -> str:
    if x is None or pd.isna(x):
        return "n/a"
    return f"{float(x):.{digits}f}"
