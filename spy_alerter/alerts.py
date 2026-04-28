"""Discord alerting layer.

Builds color-coded embeds for ENTRY_CALL / ENTRY_PUT / EXIT signals and POSTs
them to a webhook. Webhook URL is passed in so the replay harness can target a
separate test webhook.

Duck-types on the Signal: works with both v6.4.3.1 ``Signal`` (which has a
``tier`` attribute) and v7.1.0 ``Signal`` (which doesn't). The v7.1.0 EXIT
signal additionally exposes ``entry_price`` / ``exit_price`` / ``pnl_pct``
on its ``snapshot``; those are rendered on the embed when present.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import requests

from .strategy_v710 import Signal

log = logging.getLogger(__name__)

COLOR_CALL = 0x2ECC71      # green
COLOR_PUT = 0xE74C3C       # red
COLOR_EXIT = 0x95A5A6      # gray
COLOR_EXIT_WIN = 0x27AE60  # darker green for profitable exits
COLOR_EXIT_LOSS = 0xC0392B # darker red for losing exits
COLOR_DIAG = 0xF1C40F      # yellow

FOOTER_VERSION = "SPY v7.1.0"


def _fmt_pct(a: float | None, b: float | None) -> str:
    if a is None or b is None or b == 0:
        return "n/a"
    return f"{(a - b) / b * 100:+.2f}%"


def _fmt_num(x: float | None, digits: int = 2) -> str:
    if x is None:
        return "n/a"
    return f"{x:.{digits}f}"


def _fmt_signed_pct(x: float | None, digits: int = 3) -> str:
    if x is None:
        return "n/a"
    return f"{x:+.{digits}f}%"


def build_embed(signal: Signal, bar_time: datetime | None = None) -> dict[str, Any]:
    snap = signal.snapshot or {}
    ts = bar_time or datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)

    tier = getattr(signal, "tier", "") or ""
    tier_suffix = f" ({tier.upper()})" if tier else ""

    if signal.action == "ENTRY_CALL":
        title = f"ENTRY CALL{tier_suffix}"
        color = COLOR_CALL
    elif signal.action == "ENTRY_PUT":
        title = f"ENTRY PUT{tier_suffix}"
        color = COLOR_PUT
    elif signal.action == "EXIT":
        pnl = snap.get("pnl_pct")
        if pnl is None:
            title = f"EXIT {signal.direction.upper()}"
            color = COLOR_EXIT
        else:
            title = f"EXIT {signal.direction.upper()} ({_fmt_signed_pct(pnl)})"
            color = COLOR_EXIT_WIN if pnl > 0 else COLOR_EXIT_LOSS
    else:
        title = "DIAGNOSTIC"
        color = COLOR_DIAG

    price = snap.get("price")
    vwap = snap.get("vwap")
    ema9 = snap.get("ema9")

    fields: list[dict[str, Any]] = [
        {"name": "Price", "value": _fmt_num(price), "inline": True},
        {"name": "EMA9 dist", "value": _fmt_pct(price, ema9), "inline": True},
        {"name": "VWAP dist", "value": _fmt_pct(price, vwap), "inline": True},
        {"name": "RSI",
         "value": f"{_fmt_num(snap.get('rsi'), 1)} "
                  f"(Δ {_fmt_num(snap.get('rsi_roc'), 2)})",
         "inline": True},
        {"name": "MACD hist",
         "value": f"{_fmt_num(snap.get('hist'), 4)} "
                  f"(roc {_fmt_num(snap.get('hist_roc'), 4)})",
         "inline": True},
        {"name": "RVOL / ROC3",
         "value": f"{_fmt_num(snap.get('rvol'), 2)} / "
                  f"{_fmt_num(snap.get('roc3'), 4)}",
         "inline": True},
    ]

    # On EXIT, surface entry/exit prices and the PnL.
    if signal.action == "EXIT":
        ep = snap.get("entry_price")
        xp = snap.get("exit_price")
        pnl = snap.get("pnl_pct")
        if ep is not None or xp is not None or pnl is not None:
            fields.append({
                "name": "Trade",
                "value": (
                    f"Entry {_fmt_num(ep)} -> Exit {_fmt_num(xp)} "
                    f"({_fmt_signed_pct(pnl)})"
                ),
                "inline": False,
            })

    if signal.reasons:
        fields.append({
            "name": "Why",
            "value": "\n".join(f"- {r}" for r in signal.reasons),
            "inline": False,
        })

    embed = {
        "title": title,
        "color": color,
        "timestamp": ts.isoformat(),
        "fields": fields,
        "footer": {
            "text": f"{FOOTER_VERSION} - "
                    f"{ts.astimezone().strftime('%Y-%m-%d %H:%M %Z')}"
        },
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
