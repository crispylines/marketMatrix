"""JSON-backed position and alert state.

Tracks:

- The current open position (if any) - used by both v6.4.3.1 and v7.1.0.
- Last-alert timestamps per direction for cooldown / dedupe.
- The current v7.1.0 ``phase`` (``NEUTRAL`` / ``CALL_WATCH`` / ``PUT_WATCH``
  / ``IN_CALL`` / ``IN_PUT``) - read and written by the v7.1.0 pipeline so
  the state machine survives across bars and process restarts.

Backward compatibility: state files written by older code (no ``phase``
key) load with ``phase="NEUTRAL"``. v6.4.3.1's pipeline never reads
``phase``; ``open_position`` / ``close_position`` keep ``phase`` in sync
automatically so v6.4.3.1 runs leave a sensible state file behind.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)


VALID_PHASES = ("NEUTRAL", "CALL_WATCH", "PUT_WATCH", "IN_CALL", "IN_PUT")


@dataclass
class Position:
    direction: str  # "CALL" or "PUT"
    tier: str       # "early" | "confirmed"
    entry_price: float
    entry_time: str  # ISO8601

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class AlertState:
    position: Position | None = None
    last_entry_alert_ts: dict[str, str] = field(default_factory=dict)   # {"CALL": iso, "PUT": iso}
    last_exit_alert_ts: str | None = None
    phase: str = "NEUTRAL"

    def to_dict(self) -> dict:
        return {
            "position": self.position.to_dict() if self.position else None,
            "last_entry_alert_ts": self.last_entry_alert_ts,
            "last_exit_alert_ts": self.last_exit_alert_ts,
            "phase": self.phase,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "AlertState":
        pos = None
        if data.get("position"):
            pos = Position(**data["position"])
        return cls(
            position=pos,
            last_entry_alert_ts=dict(data.get("last_entry_alert_ts", {})),
            last_exit_alert_ts=data.get("last_exit_alert_ts"),
            phase=data.get("phase", "NEUTRAL"),
        )


class StateStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.state: AlertState = self._load()

    def _load(self) -> AlertState:
        if not self.path.exists():
            return AlertState()
        try:
            with self.path.open("r", encoding="utf-8") as f:
                return AlertState.from_dict(json.load(f))
        except (json.JSONDecodeError, TypeError, KeyError) as e:
            log.warning("state file corrupt (%s); starting fresh", e)
            return AlertState()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(self.state.to_dict(), f, indent=2)
        tmp.replace(self.path)

    # -------- convenience ----------------------------------------------------
    def has_position(self) -> bool:
        return self.state.position is not None

    def open_position(self, direction: str, tier: str, price: float, ts: datetime) -> None:
        self.state.position = Position(
            direction=direction,
            tier=tier,
            entry_price=price,
            entry_time=ts.astimezone(timezone.utc).isoformat(),
        )
        self.state.last_entry_alert_ts[direction] = ts.astimezone(timezone.utc).isoformat()
        self.state.phase = f"IN_{direction}"
        self.save()

    def close_position(self, ts: datetime) -> None:
        self.state.position = None
        self.state.last_exit_alert_ts = ts.astimezone(timezone.utc).isoformat()
        self.state.phase = "NEUTRAL"
        self.save()

    def cooldown_elapsed(self, direction: str, now: datetime, minutes: int) -> bool:
        last = self.state.last_entry_alert_ts.get(direction)
        if not last:
            return True
        last_dt = datetime.fromisoformat(last)
        delta = (now.astimezone(timezone.utc) - last_dt.astimezone(timezone.utc)).total_seconds() / 60.0
        return delta >= minutes

    # -------- v7.1.0 phase tracking -----------------------------------------
    def get_phase(self) -> str:
        return self.state.phase

    def set_phase(self, phase: str) -> None:
        """Set the v7.1.0 state-machine phase and persist.

        Valid values are listed in ``VALID_PHASES``. Unknown values are
        accepted (logged at WARNING) so future schema changes don't crash
        a running process; the state machine itself is the source of
        truth for what phase strings are meaningful.
        """
        if phase not in VALID_PHASES:
            log.warning("set_phase: unknown phase %r (allowed: %s)", phase, VALID_PHASES)
        self.state.phase = phase
        self.save()
