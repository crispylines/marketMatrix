"""Configuration loader.

Reads settings from environment variables (optionally via a .env file).
Provides a single `Config` dataclass consumed by the rest of the package.
"""
from __future__ import annotations

import logging
import logging.handlers
import os
from dataclasses import dataclass, field
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*_args, **_kwargs):
        return False


PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    alpaca_api_key_id: str = ""
    alpaca_api_secret_key: str = ""
    alpaca_data_feed: str = "iex"  # "iex" (free) or "sip" (paid)

    discord_webhook_url: str = ""
    discord_test_webhook_url: str = ""

    # ---- Legacy v6.4.3.1 strategy thresholds (read by spy_alerter.strategy
    # only; the live pipeline is on v7.1.0 and ignores these). Kept so
    # existing .env files don't break and so the v6.4.3.1 module's tests
    # keep passing until Task 9 retires it. ----
    rsi_call_entry: float = 55.0
    rsi_put_entry: float = 45.0
    rsi_confirmed_call_min: float = 58.0
    rsi_confirmed_put_max: float = 42.0
    macd_slope_threshold: float = 0.02
    rsi_slope_threshold: float = 0.5
    ema_separation_min: float = 0.0005

    # ---- Operational ----
    alert_cooldown_min: int = 5

    # ---- Strategy selection ----
    # "v710" (default, calibrated state-machine model) or "v643" (legacy
    # Hybrid Momentum Model). See README "Strategy versions" section.
    strategy_version: str = "v710"

    # ---- v7.1.0 strategy thresholds (consumed by MomentumStateMachine) ----
    # Defaults calibrated for SPY 1-min low-vol sessions (Task 8 analysis).
    # See `.env.example` for the original v7.1.0 spec values.
    # Watch (loose - first half of two-bar confirmation)
    v710_roc3_watch: float = 0.0005
    v710_rvol_watch: float = 1.10
    v710_rsi_watch_call_min: float = 45.0
    v710_rsi_watch_put_max: float = 55.0
    # Entry (strict - second bar confirmation)
    v710_roc3_entry: float = 0.0008
    v710_rvol_entry: float = 1.20
    v710_rsi_entry_call_min: float = 48.0
    v710_rsi_entry_put_max: float = 52.0
    v710_body_pct_min: float = 0.40
    v710_wick_max: float = 0.35
    v710_range_shrink_max: float = 0.80
    # Chop filter
    v710_chop_ema_dist: float = 0.001
    v710_chop_body_max: float = 0.40
    v710_chop_rvol_max: float = 1.00
    # Late-extension filter
    v710_late_ext_lookback: int = 3
    v710_late_ext_range_mult: float = 1.30
    v710_late_ext_min_expanded: int = 2
    # Exit
    v710_exit_body_max: float = 0.30
    v710_exit_rvol_max: float = 1.00
    v710_exit_rsi_delta_min: float = 3.0
    v710_exit_hist_roc_floor: float = 0.001

    log_level: str = "INFO"
    log_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "logs")
    cache_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "cache")
    state_path: Path = field(default_factory=lambda: PROJECT_ROOT / "state.json")

    @classmethod
    def load(cls, dotenv_path: Path | None = None) -> "Config":
        load_dotenv(dotenv_path or (PROJECT_ROOT / ".env"))

        def _f(name: str, default: float) -> float:
            raw = os.getenv(name)
            return float(raw) if raw not in (None, "") else default

        def _i(name: str, default: int) -> int:
            raw = os.getenv(name)
            return int(raw) if raw not in (None, "") else default

        raw_version = os.getenv("STRATEGY_VERSION", "v710").strip().lower()
        if raw_version not in ("v710", "v643"):
            logging.getLogger(__name__).warning(
                "Unknown STRATEGY_VERSION=%r; falling back to 'v710'. "
                "Valid values: 'v710' (default) or 'v643'.",
                raw_version,
            )
            raw_version = "v710"

        cfg = cls(
            alpaca_api_key_id=os.getenv("ALPACA_API_KEY_ID", ""),
            alpaca_api_secret_key=os.getenv("ALPACA_API_SECRET_KEY", ""),
            alpaca_data_feed=os.getenv("ALPACA_DATA_FEED", "iex").lower(),
            discord_webhook_url=os.getenv("DISCORD_WEBHOOK_URL", ""),
            discord_test_webhook_url=os.getenv("DISCORD_TEST_WEBHOOK_URL", ""),
            strategy_version=raw_version,
            # legacy v6.4.3.1
            rsi_call_entry=_f("RSI_CALL_ENTRY", 55.0),
            rsi_put_entry=_f("RSI_PUT_ENTRY", 45.0),
            rsi_confirmed_call_min=_f("RSI_CONFIRMED_CALL_MIN", 58.0),
            rsi_confirmed_put_max=_f("RSI_CONFIRMED_PUT_MAX", 42.0),
            macd_slope_threshold=_f("MACD_SLOPE_THRESHOLD", 0.02),
            rsi_slope_threshold=_f("RSI_SLOPE_THRESHOLD", 0.5),
            ema_separation_min=_f("EMA_SEPARATION_MIN", 0.0005),
            alert_cooldown_min=_i("ALERT_COOLDOWN_MIN", 5),
            # v7.1.0 (calibrated defaults; see strategy_v710.StrategyV710Params)
            v710_roc3_watch=_f("V710_ROC3_WATCH", 0.0005),
            v710_rvol_watch=_f("V710_RVOL_WATCH", 1.10),
            v710_rsi_watch_call_min=_f("V710_RSI_WATCH_CALL_MIN", 45.0),
            v710_rsi_watch_put_max=_f("V710_RSI_WATCH_PUT_MAX", 55.0),
            v710_roc3_entry=_f("V710_ROC3_ENTRY", 0.0008),
            v710_rvol_entry=_f("V710_RVOL_ENTRY", 1.20),
            v710_rsi_entry_call_min=_f("V710_RSI_ENTRY_CALL_MIN", 48.0),
            v710_rsi_entry_put_max=_f("V710_RSI_ENTRY_PUT_MAX", 52.0),
            v710_body_pct_min=_f("V710_BODY_PCT_MIN", 0.40),
            v710_wick_max=_f("V710_WICK_MAX", 0.35),
            v710_range_shrink_max=_f("V710_RANGE_SHRINK_MAX", 0.80),
            v710_chop_ema_dist=_f("V710_CHOP_EMA_DIST", 0.001),
            v710_chop_body_max=_f("V710_CHOP_BODY_MAX", 0.40),
            v710_chop_rvol_max=_f("V710_CHOP_RVOL_MAX", 1.00),
            v710_late_ext_lookback=_i("V710_LATE_EXT_LOOKBACK", 3),
            v710_late_ext_range_mult=_f("V710_LATE_EXT_RANGE_MULT", 1.30),
            v710_late_ext_min_expanded=_i("V710_LATE_EXT_MIN_EXPANDED", 2),
            v710_exit_body_max=_f("V710_EXIT_BODY_MAX", 0.30),
            v710_exit_rvol_max=_f("V710_EXIT_RVOL_MAX", 1.00),
            v710_exit_rsi_delta_min=_f("V710_EXIT_RSI_DELTA_MIN", 3.0),
            v710_exit_hist_roc_floor=_f("V710_EXIT_HIST_ROC_FLOOR", 0.001),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        )
        log_dir = os.getenv("LOG_DIR")
        if log_dir:
            cfg.log_dir = Path(log_dir)
            if not cfg.log_dir.is_absolute():
                cfg.log_dir = PROJECT_ROOT / cfg.log_dir
        return cfg

    def ensure_dirs(self) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def to_v710_params(self):
        """Build a ``StrategyV710Params`` from the v710_* fields on this Config.

        Imported lazily to keep ``config.py`` free of strategy-layer deps
        (config is imported by lots of modules; strategy_v710 pulls in
        pandas/numpy unconditionally).
        """
        from .strategy_v710 import StrategyV710Params
        return StrategyV710Params(
            roc3_watch=self.v710_roc3_watch,
            rvol_watch=self.v710_rvol_watch,
            rsi_watch_call_min=self.v710_rsi_watch_call_min,
            rsi_watch_put_max=self.v710_rsi_watch_put_max,
            roc3_entry=self.v710_roc3_entry,
            rvol_entry=self.v710_rvol_entry,
            rsi_entry_call_min=self.v710_rsi_entry_call_min,
            rsi_entry_put_max=self.v710_rsi_entry_put_max,
            body_pct_min=self.v710_body_pct_min,
            wick_max=self.v710_wick_max,
            range_shrink_max=self.v710_range_shrink_max,
            chop_ema_dist=self.v710_chop_ema_dist,
            chop_body_max=self.v710_chop_body_max,
            chop_rvol_max=self.v710_chop_rvol_max,
            late_ext_lookback=self.v710_late_ext_lookback,
            late_ext_range_mult=self.v710_late_ext_range_mult,
            late_ext_min_expanded=self.v710_late_ext_min_expanded,
            exit_body_max=self.v710_exit_body_max,
            exit_rvol_max=self.v710_exit_rvol_max,
            exit_rsi_delta_min=self.v710_exit_rsi_delta_min,
            exit_hist_roc_floor=self.v710_exit_hist_roc_floor,
        )


def setup_logging(cfg: Config) -> logging.Logger:
    """Configure root logger: console + rotating file."""
    cfg.ensure_dirs()
    level = getattr(logging, cfg.log_level, logging.INFO)

    fmt = logging.Formatter(
        "%(asctime)s %(levelname)s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()

    ch = logging.StreamHandler()
    ch.setFormatter(fmt)
    root.addHandler(ch)

    fh = logging.handlers.RotatingFileHandler(
        cfg.log_dir / "spy_alerter.log",
        maxBytes=5_000_000,
        backupCount=5,
        encoding="utf-8",
    )
    fh.setFormatter(fmt)
    root.addHandler(fh)

    return logging.getLogger("spy_alerter")
