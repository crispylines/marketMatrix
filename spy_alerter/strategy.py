"""v6.4.3.1 Hybrid Momentum Model.

Implements the full decision tree:

    Structure (VWAP + EMA) -> RSI -> MACD -> Classification -> Entry / Exit

A `Signal` dataclass is the single return type for both entry and exit checks,
containing an action, tier, reasons, and a snapshot of indicator values for
the alerting layer.

Only evaluates on the **last fully closed bar** (caller must ensure the final
row of the passed DataFrame represents a closed candle).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import pandas as pd

from .config import Config


Action = Literal["NONE", "ENTRY_CALL", "ENTRY_PUT", "EXIT"]
Tier = Literal["none", "early", "confirmed", "expansion"]
Direction = Literal["bullish", "bearish", "unclear"]


@dataclass
class Signal:
    action: Action = "NONE"
    tier: Tier = "none"
    direction: Direction = "unclear"
    reasons: list[str] = field(default_factory=list)
    snapshot: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Sub-filters
# ---------------------------------------------------------------------------

def _swing_trend(df: pd.DataFrame, lookback: int = 5) -> Direction:
    """Rudimentary HH/HL vs LH/LL check on recent highs and lows."""
    if len(df) < lookback + 2:
        return "unclear"
    recent = df.iloc[-(lookback + 1):]
    highs = recent["high"].to_numpy()
    lows = recent["low"].to_numpy()
    higher_highs = highs[-1] > highs[0] and highs[-1] >= highs[-2]
    higher_lows = lows[-1] >= lows[0]
    lower_lows = lows[-1] < lows[0] and lows[-1] <= lows[-2]
    lower_highs = highs[-1] <= highs[0]
    if higher_highs and higher_lows:
        return "bullish"
    if lower_lows and lower_highs:
        return "bearish"
    return "unclear"


def structure_state(df: pd.DataFrame, cfg: Config) -> tuple[Direction, list[str]]:
    """Combine VWAP, EMA9 slope/separation, and swing structure into a state."""
    last = df.iloc[-1]
    reasons: list[str] = []

    price = last["close"]
    vwap = last["vwap"]
    ema9 = last["ema9"]
    ema9_slope = last["ema9_slope"]

    if pd.isna(vwap) or pd.isna(ema9):
        return "unclear", ["indicators warming up"]

    above_vwap = price > vwap
    below_vwap = price < vwap
    sep = abs(price - ema9) / max(price, 1e-9)
    strong_sep = sep >= cfg.ema_separation_min

    swing = _swing_trend(df)

    bullish_core = above_vwap and ema9_slope > 0 and price > ema9
    bearish_core = below_vwap and ema9_slope < 0 and price < ema9

    if bullish_core and (swing in ("bullish", "unclear")):
        reasons.append("price>VWAP, EMA9 up, holding above EMA9")
        if strong_sep:
            reasons.append("EMA separation ok")
        return "bullish", reasons
    if bearish_core and (swing in ("bearish", "unclear")):
        reasons.append("price<VWAP, EMA9 down, holding below EMA9")
        if strong_sep:
            reasons.append("EMA separation ok")
        return "bearish", reasons
    reasons.append("structure unclear")
    return "unclear", reasons


def _rsi_tier(last_rsi: float, last_rsi_slope: float, cfg: Config, direction: Direction) -> Tier:
    """Map RSI position into Early / Confirmed / none."""
    if direction == "bullish":
        if last_rsi >= cfg.rsi_confirmed_call_min and last_rsi_slope >= 0:
            return "confirmed"
        if last_rsi >= cfg.rsi_call_entry and last_rsi_slope > 0:
            return "early"
        return "none"
    if direction == "bearish":
        if last_rsi <= cfg.rsi_confirmed_put_max and last_rsi_slope <= 0:
            return "confirmed"
        if last_rsi <= cfg.rsi_put_entry and last_rsi_slope < 0:
            return "early"
        return "none"
    return "none"


def _macd_ok(df: pd.DataFrame, cfg: Config, direction: Direction) -> tuple[bool, str]:
    """MACD alignment for a given direction."""
    last = df.iloc[-1]
    prev = df.iloc[-2] if len(df) >= 2 else last
    hist_now = last["hist"]
    hist_prev = prev["hist"]
    macd_slope_val = last["macd_slope"]
    state = last["macd_state"]

    if direction == "bullish":
        expanding_up = state == "expanding" and hist_now > 0
        just_flipped = hist_prev <= 0 and hist_now > 0
        rising_neg = hist_now < 0 and hist_now > hist_prev and macd_slope_val > cfg.macd_slope_threshold
        if expanding_up:
            return True, "MACD expanding green"
        if just_flipped:
            return True, "MACD flipped red->green"
        if rising_neg:
            return True, "MACD rising from negative"
        return False, f"MACD not bullish (state={state}, hist={hist_now:.4f})"

    if direction == "bearish":
        expanding_dn = state == "expanding" and hist_now < 0
        just_flipped = hist_prev >= 0 and hist_now < 0
        falling_pos = hist_now > 0 and hist_now < hist_prev and macd_slope_val < -cfg.macd_slope_threshold
        if expanding_dn:
            return True, "MACD expanding red"
        if just_flipped:
            return True, "MACD flipped green->red"
        if falling_pos:
            return True, "MACD falling from positive"
        return False, f"MACD not bearish (state={state}, hist={hist_now:.4f})"

    return False, "direction unclear"


def no_trade_filters(df: pd.DataFrame) -> tuple[bool, str | None]:
    """Return (ok_to_trade, reason_if_blocked)."""
    last = df.iloc[-1]
    if bool(last.get("narrow_range", False)) and last.get("macd_state") == "flat":
        return False, "compression + flat MACD"
    if last.get("macd_state") == "flat":
        return False, "MACD flat"
    return True, None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

class HybridMomentumModel:
    """Stateless strategy evaluator. State lives in `state.py`."""

    def __init__(self, cfg: Config):
        self.cfg = cfg

    # ---- snapshot -----------------------------------------------------------
    def _snapshot(self, df: pd.DataFrame) -> dict:
        last = df.iloc[-1]
        return {
            "timestamp": last.name.isoformat() if hasattr(last.name, "isoformat") else str(last.name),
            "price": float(last["close"]),
            "vwap": float(last["vwap"]) if not pd.isna(last["vwap"]) else None,
            "ema9": float(last["ema9"]) if not pd.isna(last["ema9"]) else None,
            "rsi": float(last["rsi"]) if not pd.isna(last["rsi"]) else None,
            "rsi_slope": float(last["rsi_slope"]) if not pd.isna(last["rsi_slope"]) else None,
            "macd": float(last["macd"]) if not pd.isna(last["macd"]) else None,
            "hist": float(last["hist"]) if not pd.isna(last["hist"]) else None,
            "macd_state": str(last["macd_state"]),
            "atr": float(last["atr"]) if not pd.isna(last["atr"]) else None,
        }

    # ---- entry --------------------------------------------------------------
    def classify_entry(self, df: pd.DataFrame) -> Signal:
        if len(df) < 30:
            return Signal(reasons=["warming up (<30 bars)"], snapshot=self._snapshot(df))

        direction, struct_reasons = structure_state(df, self.cfg)
        if direction == "unclear":
            return Signal(reasons=struct_reasons, snapshot=self._snapshot(df))

        ok, block = no_trade_filters(df)
        if not ok:
            return Signal(direction=direction, reasons=struct_reasons + [f"blocked: {block}"], snapshot=self._snapshot(df))

        last = df.iloc[-1]
        rsi_tier = _rsi_tier(float(last["rsi"]), float(last["rsi_slope"]), self.cfg, direction)
        if rsi_tier == "none":
            return Signal(direction=direction, reasons=struct_reasons + ["RSI not aligned"], snapshot=self._snapshot(df))

        macd_ok, macd_reason = _macd_ok(df, self.cfg, direction)
        if not macd_ok:
            # Early tier allows borderline RSI only with MACD expansion, so reject here.
            return Signal(direction=direction, reasons=struct_reasons + [macd_reason], snapshot=self._snapshot(df))

        # Dead-zone rule: 45-55 RSI only allowed as Early AND only with MACD expansion.
        rsi_val = float(last["rsi"])
        in_dead_zone = self.cfg.rsi_put_entry < rsi_val < self.cfg.rsi_call_entry
        if in_dead_zone and last["macd_state"] != "expanding":
            return Signal(direction=direction, reasons=struct_reasons + ["RSI in dead zone without MACD expansion"], snapshot=self._snapshot(df))

        action: Action = "ENTRY_CALL" if direction == "bullish" else "ENTRY_PUT"
        reasons = struct_reasons + [f"RSI {rsi_val:.1f}", macd_reason]
        return Signal(
            action=action,
            tier=rsi_tier,
            direction=direction,
            reasons=reasons,
            snapshot=self._snapshot(df),
        )

    # ---- exit --------------------------------------------------------------
    def exit_signal(self, df: pd.DataFrame, position: str) -> Signal:
        """position: 'CALL' or 'PUT'."""
        last = df.iloc[-1]
        prev = df.iloc[-2] if len(df) >= 2 else last

        reasons: list[str] = []
        snap = self._snapshot(df)

        price = last["close"]
        vwap = last["vwap"]
        ema9 = last["ema9"]
        hist_now = last["hist"]
        hist_prev = prev["hist"]
        rsi_now = last["rsi"]
        rsi_prev = prev["rsi"]
        state = last["macd_state"]

        is_call = position == "CALL"
        is_put = position == "PUT"

        triggered = False

        if is_call:
            if not pd.isna(vwap) and price < vwap and prev["close"] >= vwap:
                triggered = True
                reasons.append("VWAP reclaim against CALL")
            if not pd.isna(ema9) and price < ema9 and prev["close"] >= ema9 and last["ema9_slope"] < 0:
                triggered = True
                reasons.append("EMA9 break with follow-through")
            if hist_prev > 0 and hist_now < hist_prev and state == "contracting":
                triggered = True
                reasons.append("MACD hist flatten/reverse")
            if rsi_prev >= 55 and rsi_now < 50:
                triggered = True
                reasons.append("RSI cross back below 50")

        if is_put:
            if not pd.isna(vwap) and price > vwap and prev["close"] <= vwap:
                triggered = True
                reasons.append("VWAP reclaim against PUT")
            if not pd.isna(ema9) and price > ema9 and prev["close"] <= ema9 and last["ema9_slope"] > 0:
                triggered = True
                reasons.append("EMA9 break with follow-through")
            if hist_prev < 0 and hist_now > hist_prev and state == "contracting":
                triggered = True
                reasons.append("MACD hist flatten/reverse")
            if rsi_prev <= 45 and rsi_now > 50:
                triggered = True
                reasons.append("RSI cross back above 50")

        # Opposing impulse candle: bar range >> recent ATR and direction flipped
        if not pd.isna(last.get("atr")) and last["atr"] > 0:
            body = abs(last["close"] - last["open"])
            if body >= 1.5 * last["atr"]:
                up_candle = last["close"] > last["open"]
                down_candle = last["close"] < last["open"]
                if is_call and down_candle:
                    triggered = True
                    reasons.append("opposing impulse candle")
                if is_put and up_candle:
                    triggered = True
                    reasons.append("opposing impulse candle")

        if triggered:
            return Signal(action="EXIT", tier="none", direction="bullish" if is_call else "bearish", reasons=reasons, snapshot=snap)
        return Signal(reasons=["no exit trigger"], snapshot=snap)
