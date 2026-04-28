"""Live run loop.

Subscribes to Alpaca Markets' Live data WebSocket for closed 1-minute SPY
bars and pushes each one through the shared `BarPipeline`. Market-hours gated
to 09:30-16:00 America/New_York, weekdays.

Usage::

    python -m spy_alerter.main --dry-run   # print config and exit
    python -m spy_alerter.main             # run (requires Alpaca API keys)
"""
from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from datetime import datetime

import pytz

from .config import Config, setup_logging
from .feed import AlpacaLiveFeed
from .pipeline import BarPipeline
from .state import StateStore

log = logging.getLogger(__name__)

ET = pytz.timezone("America/New_York")


def _is_market_open(now: datetime | None = None) -> bool:
    now = now or datetime.now(ET)
    if now.tzinfo is None:
        now = ET.localize(now)
    now_et = now.astimezone(ET)
    if now_et.weekday() >= 5:  # Sat/Sun
        return False
    open_t = now_et.replace(hour=9, minute=30, second=0, microsecond=0)
    close_t = now_et.replace(hour=16, minute=0, second=0, microsecond=0)
    return open_t <= now_et <= close_t


def _install_signal_handlers() -> dict:
    flags = {"stop": False}

    def _handle(signum, _frame):
        log.info("received signal %s; shutting down", signum)
        flags["stop"] = True

    signal.signal(signal.SIGINT, _handle)
    try:
        signal.signal(signal.SIGTERM, _handle)
    except (AttributeError, ValueError):
        pass
    return flags


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="SPY Alerter live run loop")
    p.add_argument("--dry-run", action="store_true", help="Load config, print, and exit")
    return p


def run(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    cfg = Config.load()
    setup_logging(cfg)

    log.info("SPY Alerter starting (dry_run=%s)", args.dry_run)
    log.info("  discord webhook set:  %s", bool(cfg.discord_webhook_url))
    log.info("  alpaca key id set:    %s", bool(cfg.alpaca_api_key_id))
    log.info("  alpaca secret set:    %s", bool(cfg.alpaca_api_secret_key))
    log.info("  alpaca data feed:     %s", cfg.alpaca_data_feed)
    log.info("  strategy version:     %s", cfg.strategy_version)
    log.info("  log dir:              %s", cfg.log_dir)
    log.info("  state path:           %s", cfg.state_path)

    if args.dry_run:
        log.info("Dry run complete.")
        return 0

    if not cfg.discord_webhook_url:
        log.error("DISCORD_WEBHOOK_URL not set; aborting")
        return 2
    if not cfg.alpaca_api_key_id or not cfg.alpaca_api_secret_key:
        log.error("ALPACA_API_KEY_ID and ALPACA_API_SECRET_KEY must both be set; aborting")
        return 2

    state = StateStore(cfg.state_path)
    pipeline = BarPipeline(
        cfg=cfg,
        state=state,
        webhook_url=cfg.discord_webhook_url,
        send_to_discord=True,
    )

    flags = _install_signal_handlers()
    feed = AlpacaLiveFeed(
        cfg.alpaca_api_key_id,
        cfg.alpaca_api_secret_key,
        symbol="SPY",
        feed=cfg.alpaca_data_feed,
    )

    backoff = 2
    while not flags["stop"]:
        if not _is_market_open():
            log.info("market closed; sleeping 60s")
            time.sleep(60)
            continue
        try:
            log.info("connecting Alpaca Live feed (feed=%s)...", cfg.alpaca_data_feed)
            feed.run(pipeline.on_bar)
            backoff = 2
        except Exception:  # noqa: BLE001
            log.exception("feed error; reconnecting in %ds", backoff)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)

    log.info("shutdown complete")
    return 0


if __name__ == "__main__":
    sys.exit(run())
