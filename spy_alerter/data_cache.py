"""Parquet cache for historical bar pulls.

Keeps per-date files so repeated replay runs are free.
"""
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

import pandas as pd

log = logging.getLogger(__name__)


def cache_path(cache_dir: Path, symbol: str, d: date) -> Path:
    return cache_dir / f"{symbol}_1m_{d.isoformat()}.parquet"


def load(cache_dir: Path, symbol: str, d: date) -> pd.DataFrame | None:
    p = cache_path(cache_dir, symbol, d)
    if p.exists():
        try:
            return pd.read_parquet(p)
        except Exception as e:
            log.warning("failed to read cache %s: %s", p, e)
    return None


def save(cache_dir: Path, symbol: str, d: date, df: pd.DataFrame) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    p = cache_path(cache_dir, symbol, d)
    try:
        df.to_parquet(p)
    except Exception as e:
        log.warning("failed to write cache %s: %s", p, e)
