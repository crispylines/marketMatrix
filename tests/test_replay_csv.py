"""Tests for the trade_log / state_log CSV writers in replay.py."""
from __future__ import annotations

import csv
from pathlib import Path

import pandas as pd

from spy_alerter.replay import (
    STATE_COLUMNS,
    TRADE_COLUMNS,
    _date_slug,
    _print_trade_summary,
    _write_state_csv,
    _write_trades_csv,
)


def test_date_slug_single_day():
    bars = pd.DataFrame(
        {"close": [1.0, 1.0, 1.0]},
        index=pd.date_range("2025-10-15 13:30", periods=3, freq="1min", tz="UTC"),
    )
    assert _date_slug(bars) == "2025-10-15"


def test_date_slug_range():
    bars = pd.DataFrame(
        {"close": [1.0, 1.0]},
        index=pd.to_datetime(["2025-10-15 13:30", "2025-10-17 19:00"], utc=True),
    )
    assert _date_slug(bars) == "2025-10-15_to_2025-10-17"


def test_write_trades_csv_roundtrip(tmp_path: Path):
    trades = [
        {
            "entry_time": "2025-10-15T13:30:00+00:00",
            "exit_time": "2025-10-15T13:45:00+00:00",
            "direction": "CALL",
            "entry_price": 500.0,
            "exit_price": 502.5,
            "pnl_pct": 0.5,
            "hold_minutes": 15.0,
            "entry_reasons": "watch confirmed",
            "exit_reasons": "structure break",
        },
    ]
    path = tmp_path / "trades.csv"
    _write_trades_csv(path, trades)

    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    assert len(rows) == 1
    assert rows[0]["direction"] == "CALL"
    assert float(rows[0]["entry_price"]) == 500.0
    assert float(rows[0]["pnl_pct"]) == 0.5
    # All declared columns are present.
    assert set(rows[0].keys()) == set(TRADE_COLUMNS)


def test_write_trades_csv_empty(tmp_path: Path):
    path = tmp_path / "trades.csv"
    _write_trades_csv(path, [])
    text = path.read_text(encoding="utf-8")
    # Header only.
    assert text.splitlines()[0] == ",".join(TRADE_COLUMNS)
    assert len(text.splitlines()) == 1


def test_write_state_csv_roundtrip(tmp_path: Path):
    transitions = [
        {
            "time": "2025-10-15T13:30:00+00:00",
            "prev_phase": "NEUTRAL",
            "next_phase": "CALL_WATCH",
            "action": "WATCH_CALL",
            "price": 500.0,
            "rsi": 60.0,
            "rsi_roc": 0.5,
            "rvol": 1.5,
            "roc3": 0.002,
            "hist": 0.05,
            "hist_roc": 0.01,
            "body_pct": 0.7,
            "ema9": 500.1,
            "vwap": 499.5,
            "reasons": "watch ok",
        },
    ]
    path = tmp_path / "state.csv"
    _write_state_csv(path, transitions)

    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    assert len(rows) == 1
    assert rows[0]["next_phase"] == "CALL_WATCH"
    assert float(rows[0]["rsi"]) == 60.0
    assert set(rows[0].keys()) == set(STATE_COLUMNS)


def test_write_state_csv_handles_missing_keys(tmp_path: Path):
    """If a transition dict is missing optional indicator keys, write empty
    strings rather than crashing."""
    path = tmp_path / "state.csv"
    _write_state_csv(path, [{
        "time": "2025-10-15T13:30:00+00:00",
        "prev_phase": "NEUTRAL",
        "next_phase": "NEUTRAL",
        "action": "NONE",
    }])
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    assert len(rows) == 1
    assert rows[0]["price"] == ""
    assert rows[0]["rsi"] == ""


def test_print_trade_summary_no_trades(capsys):
    _print_trade_summary([])
    captured = capsys.readouterr()
    assert "No completed trades." in captured.out


def test_print_trade_summary_mixed(capsys):
    trades = [
        {"pnl_pct": 0.5},
        {"pnl_pct": -0.2},
        {"pnl_pct": 0.3},
    ]
    _print_trade_summary(trades)
    captured = capsys.readouterr().out
    assert "Trades: 3" in captured
    assert "Wins: 2" in captured
    assert "Losses: 1" in captured
    # Total = 0.5 - 0.2 + 0.3 = 0.6
    assert "+0.600%" in captured
