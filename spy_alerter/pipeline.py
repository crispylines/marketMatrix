"""Shared bar->alert pipeline used by both the replay CLI and the live loop.

Drives the v7.1.0 ``MomentumStateMachine``:

- Maintains a rolling DataFrame of the last N bars.
- Computes indicators on each closed bar.
- Asks the state machine for the next phase + a signal.
- Persists phase transitions to ``StateStore``.
- Enforces the per-direction entry cooldown as a safety net (state-machine
  + cooldown active -> revert phase to NEUTRAL silently).
- Computes PnL% on EXIT using the stored ``entry_price``.
- Routes ENTRY/EXIT to the alert layer (log + optional Discord post).
- WATCH transitions are log-only - they do not appear in
  ``alerts_emitted`` and never POST to Discord.

The shape of ``alerts_emitted`` is preserved across the v6.4.3.1 -> v7.1.0
cutover for replay-summary back-compat: each entry has
``time / action / tier / direction / price / reasons`` keys. ``tier`` is
always ``"confirmed"`` under v7.1.0 (no early/confirmed split in this model).

Two more in-memory logs are exposed for the replay CSV dumps:

- ``state_transitions`` - one dict per phase change (NEUTRAL <-> WATCH <->
  IN_*). Includes the indicator snapshot at the bar that triggered the
  change. Useful for forensic debugging of "why did we (not) enter?".
- ``closed_trades``    - one dict per completed ENTRY -> EXIT pair, with
  entry/exit price, direction, hold minutes, and PnL%. Built up as EXITs
  fire; an ENTRY without a matching EXIT (e.g. replay ends mid-trade) is
  not appended.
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
from .strategy_v710 import (
    MomentumStateMachine,
    Signal,
    StrategyV710Params,
)

log = logging.getLogger(__name__)


def _build_default_model(cfg: Config, strategy_params: StrategyV710Params | None):
    """Pick the strategy implementation based on ``cfg.strategy_version``.

    - "v710" (default): ``MomentumStateMachine`` driven by
      ``cfg.to_v710_params()`` (so .env overrides work). If
      ``strategy_params`` is supplied it overrides Config.
    - "v643": legacy ``HybridMomentumModel`` wrapped in ``V643Adapter``
      so it speaks the v7.1.0 evaluator API.
    """
    version = getattr(cfg, "strategy_version", "v710")
    if version == "v643":
        # Imported lazily to avoid pulling the v6.4.3.1 module into every
        # call site (it has no other v7.1.0 dependencies).
        from .strategy_v643_adapter import V643Adapter
        log.info("BarPipeline using strategy: v6.4.3.1 (legacy)")
        return V643Adapter(cfg)

    # default = v7.1.0
    params = strategy_params
    if params is None:
        if hasattr(cfg, "to_v710_params"):
            params = cfg.to_v710_params()
        else:
            params = StrategyV710Params()
    log.info("BarPipeline using strategy: v7.1.0")
    return MomentumStateMachine(params)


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
        model: MomentumStateMachine | None = None,
        strategy_params: StrategyV710Params | None = None,
    ):
        self.cfg = cfg
        self.state = state
        self.webhook_url = webhook_url
        self.window_bars = window_bars
        self.send_to_discord = send_to_discord
        if model is not None:
            self.model = model
        else:
            self.model = _build_default_model(cfg, strategy_params)
        self.bars: pd.DataFrame = pd.DataFrame(
            columns=["open", "high", "low", "close", "volume"]
        )
        self.alerts_emitted: list[dict] = []
        self.state_transitions: list[dict] = []
        self.closed_trades: list[dict] = []
        self._open_entry: Optional[dict] = None

    # ------------------------------------------------------------------
    def on_bar(self, bar: pd.Series) -> Optional[Signal]:
        """Process one closed bar. Returns the Signal that was emitted, or None."""
        if bar.name is None:
            raise ValueError("bar must have a timestamp as its name")

        self.bars.loc[bar.name] = bar[
            ["open", "high", "low", "close", "volume"]
        ].astype(float)
        if len(self.bars) > self.window_bars:
            self.bars = self.bars.iloc[-self.window_bars:]

        if len(self.bars) < 30:
            return None

        df = ind.compute_all(self.bars)

        bar_time: datetime = (
            bar.name.to_pydatetime() if hasattr(bar.name, "to_pydatetime") else bar.name
        )
        if bar_time.tzinfo is None:
            bar_time = bar_time.replace(tzinfo=timezone.utc)

        current_phase = self.state.get_phase()
        next_phase, sig = self.model.evaluate(df, current_phase)

        # ---- ENTRY (with cooldown gate) ------------------------------------
        if sig.action in ("ENTRY_CALL", "ENTRY_PUT"):
            direction = "CALL" if sig.action == "ENTRY_CALL" else "PUT"
            if not self.state.cooldown_elapsed(
                direction, bar_time, self.cfg.alert_cooldown_min
            ):
                log.debug(
                    "cooldown active for %s; reverting phase %s -> NEUTRAL",
                    direction, current_phase,
                )
                self.state.set_phase("NEUTRAL")
                self._record_transition(
                    current_phase, "NEUTRAL",
                    "ENTRY_BLOCKED", bar_time, sig,
                )
                return None
            price = sig.snapshot.get("price")
            if price is None:
                log.warning("ENTRY signal missing price; skipping")
                self.state.set_phase("NEUTRAL")
                return None
            # open_position also writes phase=IN_CALL/IN_PUT.
            self.state.open_position(direction, "confirmed", float(price), bar_time)
            self._record_transition(
                current_phase, self.state.get_phase(),
                sig.action, bar_time, sig,
            )
            self._emit(sig, bar_time)
            return sig

        # ---- EXIT (compute PnL, then close) --------------------------------
        if sig.action == "EXIT":
            pos = self.state.state.position
            if pos is not None:
                exit_price = sig.snapshot.get("price")
                if exit_price is not None:
                    self._attach_trade_summary(sig, pos, float(exit_price))
            else:
                log.warning("EXIT signal but no open position in state")
            # close_position also writes phase=NEUTRAL.
            self.state.close_position(bar_time)
            self._record_transition(
                current_phase, self.state.get_phase(),
                sig.action, bar_time, sig,
            )
            self._emit(sig, bar_time)
            return sig

        # ---- Non-emitting transitions (WATCH_*, hold, NONE) ---------------
        if next_phase != current_phase:
            log.info(
                "phase: %s -> %s (action=%s, reasons=%s)",
                current_phase, next_phase, sig.action,
                "; ".join(sig.reasons) if sig.reasons else "",
            )
            self.state.set_phase(next_phase)
            self._record_transition(
                current_phase, next_phase, sig.action, bar_time, sig,
            )
        return None

    # ------------------------------------------------------------------
    @staticmethod
    def _attach_trade_summary(sig: Signal, pos, exit_price: float) -> None:
        entry_price = float(pos.entry_price)
        if pos.direction == "CALL":
            pnl_pct = (exit_price - entry_price) / entry_price * 100.0
        else:
            pnl_pct = (entry_price - exit_price) / entry_price * 100.0
        sig.snapshot["entry_price"] = entry_price
        sig.snapshot["exit_price"] = exit_price
        sig.snapshot["pnl_pct"] = pnl_pct
        sig.snapshot["entry_time"] = pos.entry_time

    def _record_transition(
        self,
        prev_phase: str,
        next_phase: str,
        action: str,
        bar_time: datetime,
        sig: Signal,
    ) -> None:
        snap = sig.snapshot or {}
        self.state_transitions.append({
            "time": bar_time.isoformat(),
            "prev_phase": prev_phase,
            "next_phase": next_phase,
            "action": action,
            "price": snap.get("price"),
            "rsi": snap.get("rsi"),
            "rsi_roc": snap.get("rsi_roc"),
            "rvol": snap.get("rvol"),
            "roc3": snap.get("roc3"),
            "hist": snap.get("hist"),
            "hist_roc": snap.get("hist_roc"),
            "body_pct": snap.get("body_pct"),
            "ema9": snap.get("ema9"),
            "vwap": snap.get("vwap"),
            "reasons": "; ".join(sig.reasons) if sig.reasons else "",
        })

    def _emit(self, signal: Signal, bar_time: datetime) -> None:
        price = signal.snapshot.get("price") or 0.0
        log.info(
            "ALERT %s direction=%s price=%.2f reasons=%s",
            signal.action,
            signal.direction,
            price,
            "; ".join(signal.reasons),
        )
        record = {
            "time": bar_time.isoformat(),
            "action": signal.action,
            "tier": "confirmed",  # v7.1.0 has no early/confirmed split
            "direction": signal.direction,
            "price": signal.snapshot.get("price"),
            "entry_price": signal.snapshot.get("entry_price"),
            "exit_price": signal.snapshot.get("exit_price"),
            "pnl_pct": signal.snapshot.get("pnl_pct"),
            "reasons": list(signal.reasons),
        }
        self.alerts_emitted.append(record)

        # Track ENTRY -> EXIT pairs as completed trades.
        if signal.action in ("ENTRY_CALL", "ENTRY_PUT"):
            self._open_entry = record
        elif signal.action == "EXIT" and self._open_entry is not None:
            entry = self._open_entry
            entry_dir = "CALL" if entry["action"] == "ENTRY_CALL" else "PUT"
            entry_ts = datetime.fromisoformat(entry["time"])
            exit_ts = datetime.fromisoformat(record["time"])
            hold_min = (exit_ts - entry_ts).total_seconds() / 60.0
            self.closed_trades.append({
                "entry_time": entry["time"],
                "exit_time": record["time"],
                "direction": entry_dir,
                "entry_price": entry["price"],
                "exit_price": record["price"],
                "pnl_pct": record["pnl_pct"],
                "hold_minutes": round(hold_min, 2),
                "entry_reasons": "; ".join(entry["reasons"]),
                "exit_reasons": "; ".join(record["reasons"]),
            })
            self._open_entry = None

        if (
            self.send_to_discord
            and self.webhook_url
            and getattr(signal, "post_to_discord", True)
        ):
            send_signal(self.webhook_url, signal, bar_time=bar_time)
