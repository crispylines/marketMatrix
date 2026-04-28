"""Tests for the Config loader, especially the v7.1.0 strategy params bridge."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from spy_alerter.config import Config
from spy_alerter.strategy_v710 import StrategyV710Params


# Keys in .env that we'll want to clear/restore around each test so values
# from a real .env on disk don't leak into the assertions.
V710_ENV_KEYS = (
    "V710_ROC3_WATCH", "V710_RVOL_WATCH",
    "V710_RSI_WATCH_CALL_MIN", "V710_RSI_WATCH_PUT_MAX",
    "V710_ROC3_ENTRY", "V710_RVOL_ENTRY",
    "V710_RSI_ENTRY_CALL_MIN", "V710_RSI_ENTRY_PUT_MAX",
    "V710_BODY_PCT_MIN", "V710_WICK_MAX", "V710_RANGE_SHRINK_MAX",
    "V710_CHOP_EMA_DIST", "V710_CHOP_BODY_MAX", "V710_CHOP_RVOL_MAX",
    "V710_LATE_EXT_LOOKBACK", "V710_LATE_EXT_RANGE_MULT",
    "V710_LATE_EXT_MIN_EXPANDED",
    "V710_EXIT_BODY_MAX", "V710_EXIT_RVOL_MAX",
    "V710_EXIT_RSI_DELTA_MIN", "V710_EXIT_HIST_ROC_FLOOR",
)


@pytest.fixture
def empty_dotenv(tmp_path: Path, monkeypatch):
    """Point Config.load() at an empty dotenv file and clear any V710_*
    vars from the real environment. Yields the dotenv path so individual
    tests can write their own contents into it."""
    for k in V710_ENV_KEYS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.delenv("ALERT_COOLDOWN_MIN", raising=False)
    monkeypatch.delenv("LOG_DIR", raising=False)
    monkeypatch.delenv("STRATEGY_VERSION", raising=False)
    dotenv = tmp_path / ".env"
    dotenv.write_text("", encoding="utf-8")
    yield dotenv


def test_defaults_match_strategy_spec(empty_dotenv):
    """Config defaults and StrategyV710Params defaults must stay in sync.
    If you legitimately change one, change the other in the same commit."""
    cfg = Config.load(dotenv_path=empty_dotenv)
    spec = StrategyV710Params()
    out = cfg.to_v710_params()
    assert out == spec


def test_calibrated_defaults_for_spy_1min(empty_dotenv):
    """Pin the calibrated values explicitly so a future spec-style commit
    can't silently revert them. These come from the Task 8 baseline analysis
    on 2026-04-22. The previous (stricter) v7.1.0 spec defaults were
    roc3_watch=0.0015 / roc3_entry=0.002 / rvol_watch=1.20 etc., which
    proved unreachable on routine SPY 1-min sessions."""
    cfg = Config.load(dotenv_path=empty_dotenv)
    p = cfg.to_v710_params()
    assert p.roc3_watch == pytest.approx(0.0005)
    assert p.roc3_entry == pytest.approx(0.0008)
    assert p.rvol_watch == pytest.approx(1.10)
    assert p.rvol_entry == pytest.approx(1.20)
    assert p.body_pct_min == pytest.approx(0.40)


def test_to_v710_params_returns_dataclass_instance(empty_dotenv):
    cfg = Config.load(dotenv_path=empty_dotenv)
    out = cfg.to_v710_params()
    assert isinstance(out, StrategyV710Params)


def test_env_overrides_propagate_to_params(empty_dotenv):
    empty_dotenv.write_text(
        "V710_ROC3_WATCH=0.005\n"
        "V710_RVOL_ENTRY=2.50\n"
        "V710_RSI_ENTRY_CALL_MIN=60\n"
        "V710_LATE_EXT_LOOKBACK=5\n"
        "V710_EXIT_RSI_DELTA_MIN=4.5\n",
        encoding="utf-8",
    )
    cfg = Config.load(dotenv_path=empty_dotenv)
    p = cfg.to_v710_params()
    assert p.roc3_watch == pytest.approx(0.005)
    assert p.rvol_entry == pytest.approx(2.50)
    assert p.rsi_entry_call_min == pytest.approx(60.0)
    assert p.late_ext_lookback == 5
    assert p.exit_rsi_delta_min == pytest.approx(4.5)
    # Untouched fields should still be at the spec default.
    spec = StrategyV710Params()
    assert p.body_pct_min == spec.body_pct_min
    assert p.exit_hist_roc_floor == spec.exit_hist_roc_floor


def test_legacy_v643_fields_still_load(empty_dotenv):
    """Legacy v6.4.3.1 keys must still load into the legacy fields so the
    old strategy module's tests keep passing."""
    empty_dotenv.write_text(
        "RSI_CALL_ENTRY=57\n"
        "RSI_PUT_ENTRY=43\n"
        "MACD_SLOPE_THRESHOLD=0.05\n",
        encoding="utf-8",
    )
    cfg = Config.load(dotenv_path=empty_dotenv)
    assert cfg.rsi_call_entry == 57
    assert cfg.rsi_put_entry == 43
    assert cfg.macd_slope_threshold == pytest.approx(0.05)


def test_alert_cooldown_loaded_as_int(empty_dotenv):
    empty_dotenv.write_text("ALERT_COOLDOWN_MIN=12\n", encoding="utf-8")
    cfg = Config.load(dotenv_path=empty_dotenv)
    assert cfg.alert_cooldown_min == 12
    assert isinstance(cfg.alert_cooldown_min, int)


def test_pipeline_uses_config_v710_params(tmp_path: Path, empty_dotenv):
    """End-to-end: BarPipeline constructed without an explicit
    strategy_params should pick up the values from Config."""
    from spy_alerter.pipeline import BarPipeline
    from spy_alerter.state import StateStore

    empty_dotenv.write_text("V710_ROC3_WATCH=0.99\n", encoding="utf-8")
    cfg = Config.load(dotenv_path=empty_dotenv)
    cfg.state_path = tmp_path / "state.json"
    state = StateStore(cfg.state_path)

    pipeline = BarPipeline(cfg, state, webhook_url="", send_to_discord=False)
    assert pipeline.model.p.roc3_watch == pytest.approx(0.99)


# ---------------------------------------------------------------------------
# Strategy version toggle
# ---------------------------------------------------------------------------


def test_strategy_version_default_is_v710(empty_dotenv):
    cfg = Config.load(dotenv_path=empty_dotenv)
    assert cfg.strategy_version == "v710"


def test_strategy_version_v643_loaded_from_env(empty_dotenv):
    empty_dotenv.write_text("STRATEGY_VERSION=v643\n", encoding="utf-8")
    cfg = Config.load(dotenv_path=empty_dotenv)
    assert cfg.strategy_version == "v643"


def test_strategy_version_normalizes_case(empty_dotenv):
    empty_dotenv.write_text("STRATEGY_VERSION=V643\n", encoding="utf-8")
    cfg = Config.load(dotenv_path=empty_dotenv)
    assert cfg.strategy_version == "v643"


def test_strategy_version_invalid_falls_back(empty_dotenv, caplog):
    empty_dotenv.write_text("STRATEGY_VERSION=v999\n", encoding="utf-8")
    import logging
    with caplog.at_level(logging.WARNING):
        cfg = Config.load(dotenv_path=empty_dotenv)
    assert cfg.strategy_version == "v710"
    assert any("Unknown STRATEGY_VERSION" in r.message for r in caplog.records)


def test_pipeline_uses_v710_model_by_default(tmp_path: Path, empty_dotenv):
    from spy_alerter.pipeline import BarPipeline
    from spy_alerter.state import StateStore
    from spy_alerter.strategy_v710 import MomentumStateMachine

    cfg = Config.load(dotenv_path=empty_dotenv)
    cfg.state_path = tmp_path / "state.json"
    state = StateStore(cfg.state_path)
    pipeline = BarPipeline(cfg, state, webhook_url="", send_to_discord=False)
    assert isinstance(pipeline.model, MomentumStateMachine)


def test_pipeline_uses_v643_adapter_when_configured(tmp_path: Path, empty_dotenv):
    from spy_alerter.pipeline import BarPipeline
    from spy_alerter.state import StateStore
    from spy_alerter.strategy_v643_adapter import V643Adapter

    empty_dotenv.write_text("STRATEGY_VERSION=v643\n", encoding="utf-8")
    cfg = Config.load(dotenv_path=empty_dotenv)
    cfg.state_path = tmp_path / "state.json"
    state = StateStore(cfg.state_path)
    pipeline = BarPipeline(cfg, state, webhook_url="", send_to_discord=False)
    assert isinstance(pipeline.model, V643Adapter)


def test_pipeline_explicit_model_arg_overrides_config(tmp_path: Path, empty_dotenv):
    """Even with STRATEGY_VERSION=v643 in env, an explicit ``model=`` kwarg
    must win - this is what the test suite relies on for synthetic models."""
    from spy_alerter.pipeline import BarPipeline
    from spy_alerter.state import StateStore
    from spy_alerter.strategy_v710 import MomentumStateMachine

    empty_dotenv.write_text("STRATEGY_VERSION=v643\n", encoding="utf-8")
    cfg = Config.load(dotenv_path=empty_dotenv)
    cfg.state_path = tmp_path / "state.json"
    state = StateStore(cfg.state_path)
    explicit = MomentumStateMachine()
    pipeline = BarPipeline(
        cfg, state, webhook_url="", send_to_discord=False, model=explicit,
    )
    assert pipeline.model is explicit
