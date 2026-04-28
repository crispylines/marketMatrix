"""Tests for state persistence including v7.1.0 phase tracking."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from spy_alerter.state import AlertState, Position, StateStore


# ---------------------------------------------------------------------------
# AlertState dataclass
# ---------------------------------------------------------------------------

def test_default_phase_is_neutral():
    s = AlertState()
    assert s.phase == "NEUTRAL"


def test_state_dict_roundtrip_preserves_all_fields():
    s = AlertState(
        position=Position(
            direction="CALL", tier="confirmed",
            entry_price=502.18,
            entry_time="2026-04-22T14:30:00+00:00",
        ),
        last_entry_alert_ts={"CALL": "2026-04-22T14:30:00+00:00"},
        last_exit_alert_ts="2026-04-22T14:35:00+00:00",
        phase="IN_CALL",
    )
    s2 = AlertState.from_dict(s.to_dict())
    assert s2.phase == "IN_CALL"
    assert s2.position is not None
    assert s2.position.direction == "CALL"
    assert s2.position.entry_price == 502.18
    assert s2.last_entry_alert_ts == {"CALL": "2026-04-22T14:30:00+00:00"}
    assert s2.last_exit_alert_ts == "2026-04-22T14:35:00+00:00"


# ---------------------------------------------------------------------------
# Backward compatibility / robustness
# ---------------------------------------------------------------------------

def test_legacy_state_file_without_phase_loads_as_neutral(tmp_path: Path):
    """State files written before phase was introduced must still load."""
    p = tmp_path / "state.json"
    p.write_text(json.dumps({
        "position": None,
        "last_entry_alert_ts": {"CALL": "2025-10-15T15:00:00+00:00"},
        "last_exit_alert_ts": "2025-10-15T15:20:00+00:00",
    }))
    store = StateStore(p)
    assert store.get_phase() == "NEUTRAL"
    assert store.state.last_exit_alert_ts == "2025-10-15T15:20:00+00:00"
    assert store.state.last_entry_alert_ts == {"CALL": "2025-10-15T15:00:00+00:00"}


def test_corrupt_state_file_falls_back_to_fresh(tmp_path: Path, caplog):
    p = tmp_path / "state.json"
    p.write_text("not valid json {{")
    with caplog.at_level(logging.WARNING):
        store = StateStore(p)
    assert store.get_phase() == "NEUTRAL"
    assert store.state.position is None
    assert any("corrupt" in r.message for r in caplog.records)


def test_missing_state_file_starts_fresh(tmp_path: Path):
    p = tmp_path / "no_such_file.json"
    store = StateStore(p)
    assert store.get_phase() == "NEUTRAL"
    assert store.state.position is None


# ---------------------------------------------------------------------------
# Phase persistence end-to-end
# ---------------------------------------------------------------------------

def test_set_phase_persists_through_save_reload(tmp_path: Path):
    p = tmp_path / "state.json"
    StateStore(p).set_phase("CALL_WATCH")
    assert StateStore(p).get_phase() == "CALL_WATCH"


def test_set_phase_accepts_all_valid_v710_phases(tmp_path: Path):
    p = tmp_path / "state.json"
    store = StateStore(p)
    for ph in ("NEUTRAL", "CALL_WATCH", "PUT_WATCH", "IN_CALL", "IN_PUT"):
        store.set_phase(ph)
        assert store.get_phase() == ph
        assert StateStore(p).get_phase() == ph  # also reload-verified


def test_set_phase_warns_on_unknown_value(tmp_path: Path, caplog):
    p = tmp_path / "state.json"
    store = StateStore(p)
    with caplog.at_level(logging.WARNING):
        store.set_phase("MOON_MODE")
    assert store.get_phase() == "MOON_MODE"  # accepted but warned
    assert any("unknown phase" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# open_position / close_position keep phase in sync (back-compat for v6.4.3.1
# pipeline and forward-compat for v7.1.0)
# ---------------------------------------------------------------------------

def test_open_position_call_sets_phase_to_in_call(tmp_path: Path):
    p = tmp_path / "state.json"
    store = StateStore(p)
    ts = datetime(2026, 4, 22, 14, 30, tzinfo=timezone.utc)
    store.open_position("CALL", "confirmed", 502.18, ts)
    assert store.get_phase() == "IN_CALL"
    assert StateStore(p).get_phase() == "IN_CALL"


def test_open_position_put_sets_phase_to_in_put(tmp_path: Path):
    p = tmp_path / "state.json"
    store = StateStore(p)
    ts = datetime(2026, 4, 22, 14, 30, tzinfo=timezone.utc)
    store.open_position("PUT", "confirmed", 502.18, ts)
    assert store.get_phase() == "IN_PUT"


def test_close_position_resets_phase_to_neutral(tmp_path: Path):
    p = tmp_path / "state.json"
    store = StateStore(p)
    ts = datetime(2026, 4, 22, 14, 30, tzinfo=timezone.utc)
    store.open_position("CALL", "confirmed", 502.18, ts)
    assert store.get_phase() == "IN_CALL"
    store.close_position(ts)
    assert store.get_phase() == "NEUTRAL"
    assert store.state.position is None


# ---------------------------------------------------------------------------
# Cooldown still works (regression check)
# ---------------------------------------------------------------------------

def test_cooldown_elapsed_after_grace(tmp_path: Path):
    p = tmp_path / "state.json"
    store = StateStore(p)
    ts0 = datetime(2026, 4, 22, 14, 30, tzinfo=timezone.utc)
    store.open_position("CALL", "confirmed", 502.18, ts0)

    ts_within = datetime(2026, 4, 22, 14, 33, tzinfo=timezone.utc)
    assert store.cooldown_elapsed("CALL", ts_within, minutes=5) is False

    ts_after = datetime(2026, 4, 22, 14, 36, tzinfo=timezone.utc)
    assert store.cooldown_elapsed("CALL", ts_after, minutes=5) is True


def test_cooldown_unrelated_direction_returns_true(tmp_path: Path):
    p = tmp_path / "state.json"
    store = StateStore(p)
    ts = datetime(2026, 4, 22, 14, 30, tzinfo=timezone.utc)
    store.open_position("CALL", "confirmed", 502.18, ts)
    # No PUT entry has happened, so PUT cooldown is always elapsed.
    assert store.cooldown_elapsed("PUT", ts, minutes=5) is True
