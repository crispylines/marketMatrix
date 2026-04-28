from __future__ import annotations

import pandas as pd

from research.massive_spy_spx.bot import (
    BotConfig,
    build_common_indicator_summary,
    detect_significant_moves,
    prepare_market_hours,
    simulate_spx_0dte_return,
)


def _make_bars() -> pd.DataFrame:
    idx = pd.date_range("2025-10-15 13:30:00+00:00", periods=40, freq="1min")
    closes = [100.0 + i * 0.1 for i in range(40)]
    return pd.DataFrame(
        {
            "timestamp": idx,
            "open": closes,
            "high": [c + 0.15 for c in closes],
            "low": [c - 0.15 for c in closes],
            "close": closes,
            "volume": [1000 + (i % 5) * 10 for i in range(40)],
        }
    )


def test_prepare_market_hours_includes_rth_window():
    raw = _make_bars()
    out = prepare_market_hours(raw, regular_hours_only=True)
    assert not out.empty
    assert out["timestamp_et"].dt.hour.min() >= 9
    assert out["timestamp_et"].dt.hour.max() <= 16


def test_detect_significant_moves_finds_up_move():
    cfg = BotConfig(sequence_len=3, lookahead_minutes=5, significant_move_pct=0.1)
    df = _make_bars()
    df = prepare_market_hours(df, regular_hours_only=False)
    moves = detect_significant_moves(df, cfg)
    assert not moves.empty
    assert "CALL" in set(moves["direction"].tolist())


def test_simulate_return_respects_profit_target():
    cfg = BotConfig(profit_target_pct=5.0, synthetic_theta_decay_per_min=0.0)
    future = pd.Series([100.5, 101.5, 102.0, 103.0])
    result = simulate_spx_0dte_return(100.0, future, "CALL", cfg)
    assert result["target_hit"] is True
    assert result["hold_minutes"] >= 1


def test_common_indicator_summary_shape():
    profiles = pd.DataFrame(
        [
            {"direction": "CALL", "explosive": False, "rsi_now": 60.0, "move_pct": 0.3},
            {"direction": "CALL", "explosive": False, "rsi_now": 65.0, "move_pct": 0.5},
            {"direction": "PUT", "explosive": True, "rsi_now": 35.0, "move_pct": 0.6},
        ]
    )
    summary = build_common_indicator_summary(profiles)
    assert not summary.empty
    assert "direction" in summary.columns
    assert "explosive" in summary.columns
