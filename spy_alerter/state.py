"""JSON-backed position and alert state.

Tracks the current open alert (if any) and the timestamp of the last alert
sent per direction, for dedupe/cooldown purposes.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)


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

    def to_dict(self) -> dict:
        return {
            "position": self.position.to_dict() if self.position else None,
            "last_entry_alert_ts": self.last_entry_alert_ts,
            "last_exit_alert_ts": self.last_exit_alert_ts,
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
        self.save()

    def close_position(self, ts: datetime) -> None:
        self.state.position = None
        self.state.last_exit_alert_ts = ts.astimezone(timezone.utc).isoformat()
        self.save()

    def cooldown_elapsed(self, direction: str, now: datetime, minutes: int) -> bool:
        last = self.state.last_entry_alert_ts.get(direction)
        if not last:
            return True
        last_dt = datetime.fromisoformat(last)
        delta = (now.astimezone(timezone.utc) - last_dt.astimezone(timezone.utc)).total_seconds() / 60.0
        return delta >= minutes
