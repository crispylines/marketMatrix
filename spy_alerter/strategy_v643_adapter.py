"""Adapter that exposes the v6.4.3.1 ``HybridMomentumModel`` through the
v7.1.0 evaluator interface.

Background: ``BarPipeline`` calls ``model.evaluate(df, current_phase) ->
(next_phase, signal)`` once per closed bar. v6.4.3.1's model has two
methods (``classify_entry`` / ``exit_signal``) instead. This adapter
routes between them based on the current phase so the same pipeline
can drive either strategy unchanged.

Phase mapping:

- ``IN_CALL`` -> ``exit_signal('CALL')``; transition to NEUTRAL on EXIT.
- ``IN_PUT``  -> ``exit_signal('PUT')``;  transition to NEUTRAL on EXIT.
- everything else (NEUTRAL, CALL_WATCH, PUT_WATCH) -> ``classify_entry``;
  transition to IN_CALL/IN_PUT on entry. v6.4.3.1 has no WATCH concept so
  any WATCH_* phase is treated as NEUTRAL.

The returned ``Signal`` is a v6.4.3.1 ``Signal`` (no ``post_to_discord``
attribute). ``BarPipeline`` already duck-types the missing attribute via
``getattr(signal, 'post_to_discord', True)``, so v6.4.3.1 entries route
to Discord exactly like they did pre-cutover.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd

from .strategy import HybridMomentumModel

if TYPE_CHECKING:
    from .config import Config


class V643Adapter:
    """Drives ``HybridMomentumModel`` through the v7.1.0 evaluator API."""

    def __init__(self, cfg: "Config"):
        self.inner = HybridMomentumModel(cfg)
        # Expose the underlying params dict via .p so `BarPipeline`/tests
        # can introspect the strategy in the same way they do for v7.1.0.
        # (Not used by anything yet, but keeps the surface symmetric.)
        self.p = cfg

    def evaluate(self, df: pd.DataFrame, current_phase: str):
        if current_phase == "IN_CALL":
            sig = self.inner.exit_signal(df, "CALL")
            if sig.action == "EXIT":
                return "NEUTRAL", sig
            return "IN_CALL", sig
        if current_phase == "IN_PUT":
            sig = self.inner.exit_signal(df, "PUT")
            if sig.action == "EXIT":
                return "NEUTRAL", sig
            return "IN_PUT", sig
        # NEUTRAL or any WATCH phase -> v6.4.3.1 treats them all as "ready
        # to enter".
        sig = self.inner.classify_entry(df)
        if sig.action == "ENTRY_CALL":
            return "IN_CALL", sig
        if sig.action == "ENTRY_PUT":
            return "IN_PUT", sig
        return "NEUTRAL", sig
