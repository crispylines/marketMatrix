"""Shared bar->alert pipeline used by both the replay CLI and the live loop.

Keeps a rolling DataFrame of recent bars, runs indicators on each new closed
bar, evaluates the strategy, updates state, and sends an alert if warranted.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

import pandas as pd

from . import indicators as ind
from .alerts import send_signal
from .config import Config
from .state import StateStore
from .strategy import HybridMomentumModel, Signal

log = logging.getLogger(__name__)


class BarPipeline:
    """Stateful bar processor. One instance per run (live or replay)."""

    def __init__(
        self,
        cfg: Config,
        state: StateStore,
        webhook_url: str,
        *,
        window_bars: int = 300,
        send_to_discord: bool = True,
    ):
        self.cfg = cfg
        self.state = state
        self.webhook_url = webhook_url
        self.window_bars = window_bars
        self.send_to_discord = send_to_discord
        self.model = HybridMomentumModel(cfg)
        self.bars: pd.DataFrame = pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        self.alerts_emitted: list[dict] = []

    # ------------------------------------------------------------------
    def on_bar(self, bar: pd.Series) -> Optional[Signal]:
        """Process one closed bar. Returns the Signal that was emitted, or None."""
        if bar.name is None:
            raise ValueError("bar must have a timestamp as its name")

        self.bars.loc[bar.name] = bar[["open", "high", "low", "close", "volume"]].astype(float)
        if len(self.bars) > self.window_bars:
            self.bars = self.bars.iloc[-self.window_bars:]

        if len(self.bars) < 30:
            return None

        df = ind.compute_all(self.bars)

        bar_time: datetime = bar.name.to_pydatetime() if hasattr(bar.name, "to_pydatetime") else bar.name
        if bar_time.tzinfo is None:
            bar_time = bar_time.replace(tzinfo=timezone.utc)

        # ---- Exit check first (only when holding a position) ----
        if self.state.has_position():
            pos = self.state.state.position
            exit_sig = self.model.exit_signal(df, pos.direction)
            if exit_sig.action == "EXIT":
                self.state.close_position(bar_time)
                self._emit(exit_sig, bar_time)
                return exit_sig
            # Don't generate a new entry while we're in a position.
            return None

        # ---- Entry check ----
        sig = self.model.classify_entry(df)
        if sig.action in ("ENTRY_CALL", "ENTRY_PUT"):
            direction = "CALL" if sig.action == "ENTRY_CALL" else "PUT"
            if not self.state.cooldown_elapsed(direction, bar_time, self.cfg.alert_cooldown_min):
                log.debug("cooldown active for %s; suppressing alert", direction)
                return None
            price = sig.snapshot.get("price")
            self.state.open_position(direction, sig.tier, float(price), bar_time)
            self._emit(sig, bar_time)
            return sig
        return None

    # ------------------------------------------------------------------
    def _emit(self, signal: Signal, bar_time: datetime) -> None:
        log.info(
            "ALERT %s tier=%s direction=%s price=%.2f reasons=%s",
            signal.action,
            signal.tier,
            signal.direction,
            signal.snapshot.get("price") or 0.0,
            "; ".join(signal.reasons),
        )
        self.alerts_emitted.append({
            "time": bar_time.isoformat(),
            "action": signal.action,
            "tier": signal.tier,
            "direction": signal.direction,
            "price": signal.snapshot.get("price"),
            "reasons": signal.reasons,
        })
        if self.send_to_discord and self.webhook_url:
            send_signal(self.webhook_url, signal, bar_time=bar_time)
