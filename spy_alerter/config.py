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

    rsi_call_entry: float = 55.0
    rsi_put_entry: float = 45.0
    rsi_confirmed_call_min: float = 58.0
    rsi_confirmed_put_max: float = 42.0

    macd_slope_threshold: float = 0.02
    rsi_slope_threshold: float = 0.5
    ema_separation_min: float = 0.0005

    alert_cooldown_min: int = 5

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

        cfg = cls(
            alpaca_api_key_id=os.getenv("ALPACA_API_KEY_ID", ""),
            alpaca_api_secret_key=os.getenv("ALPACA_API_SECRET_KEY", ""),
            alpaca_data_feed=os.getenv("ALPACA_DATA_FEED", "iex").lower(),
            discord_webhook_url=os.getenv("DISCORD_WEBHOOK_URL", ""),
            discord_test_webhook_url=os.getenv("DISCORD_TEST_WEBHOOK_URL", ""),
            rsi_call_entry=_f("RSI_CALL_ENTRY", 55.0),
            rsi_put_entry=_f("RSI_PUT_ENTRY", 45.0),
            rsi_confirmed_call_min=_f("RSI_CONFIRMED_CALL_MIN", 58.0),
            rsi_confirmed_put_max=_f("RSI_CONFIRMED_PUT_MAX", 42.0),
            macd_slope_threshold=_f("MACD_SLOPE_THRESHOLD", 0.02),
            rsi_slope_threshold=_f("RSI_SLOPE_THRESHOLD", 0.5),
            ema_separation_min=_f("EMA_SEPARATION_MIN", 0.0005),
            alert_cooldown_min=_i("ALERT_COOLDOWN_MIN", 5),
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
