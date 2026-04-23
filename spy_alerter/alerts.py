"""Discord alerting layer.

Builds color-coded embeds for ENTRY_CALL / ENTRY_PUT / EXIT signals and POSTs
them to a webhook. Webhook URL is passed in so the replay harness can target a
separate test webhook.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import requests

from .strategy import Signal

log = logging.getLogger(__name__)

COLOR_CALL = 0x2ECC71      # green
COLOR_PUT = 0xE74C3C       # red
COLOR_EXIT = 0x95A5A6      # gray
COLOR_DIAG = 0xF1C40F      # yellow


def _fmt_pct(a: float | None, b: float | None) -> str:
    if a is None or b is None or b == 0:
        return "n/a"
    return f"{(a - b) / b * 100:+.2f}%"


def _fmt_num(x: float | None, digits: int = 2) -> str:
    if x is None:
        return "n/a"
    return f"{x:.{digits}f}"


def build_embed(signal: Signal, bar_time: datetime | None = None) -> dict[str, Any]:
    snap = signal.snapshot or {}
    ts = bar_time or datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)

    if signal.action == "ENTRY_CALL":
        title = f"ENTRY CALL ({signal.tier.upper()})"
        color = COLOR_CALL
    elif signal.action == "ENTRY_PUT":
        title = f"ENTRY PUT ({signal.tier.upper()})"
        color = COLOR_PUT
    elif signal.action == "EXIT":
        title = f"EXIT {signal.direction.upper()}"
        color = COLOR_EXIT
    else:
        title = "DIAGNOSTIC"
        color = COLOR_DIAG

    price = snap.get("price")
    vwap = snap.get("vwap")
    ema9 = snap.get("ema9")

    fields = [
        {"name": "Price", "value": _fmt_num(price), "inline": True},
        {"name": "VWAP dist", "value": _fmt_pct(price, vwap), "inline": True},
        {"name": "EMA9 dist", "value": _fmt_pct(price, ema9), "inline": True},
        {"name": "RSI", "value": f"{_fmt_num(snap.get('rsi'), 1)} (slope {_fmt_num(snap.get('rsi_slope'), 2)})", "inline": True},
        {"name": "MACD hist", "value": f"{_fmt_num(snap.get('hist'), 4)} [{snap.get('macd_state', 'n/a')}]", "inline": True},
        {"name": "ATR", "value": _fmt_num(snap.get("atr"), 3), "inline": True},
    ]
    if signal.reasons:
        fields.append({"name": "Why", "value": "\n".join(f"- {r}" for r in signal.reasons), "inline": False})

    embed = {
        "title": title,
        "color": color,
        "timestamp": ts.isoformat(),
        "fields": fields,
        "footer": {"text": f"SPY v6.4.3.1 - {ts.astimezone().strftime('%Y-%m-%d %H:%M %Z')}"},
    }
    return embed


def send_embed(webhook_url: str, embed: dict[str, Any], *, timeout: float = 5.0) -> bool:
    if not webhook_url:
        log.warning("send_embed called with empty webhook URL; skipping")
        return False
    try:
        r = requests.post(webhook_url, json={"embeds": [embed]}, timeout=timeout)
        if 200 <= r.status_code < 300:
            return True
        log.warning("Discord returned %s: %s", r.status_code, r.text[:200])
        return False
    except requests.RequestException as e:
        log.warning("Discord POST failed: %s", e)
        return False


def send_signal(webhook_url: str, signal: Signal, bar_time: datetime | None = None) -> bool:
    """Convenience wrapper used by replay and live loops."""
    embed = build_embed(signal, bar_time=bar_time)
    return send_embed(webhook_url, embed)
