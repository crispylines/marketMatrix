"""Bar feed abstractions.

Three implementations:

- `CsvBarFeed`: reads a CSV of 1-minute OHLCV bars. Useful for ad-hoc replay.
- `AlpacaHistoricalFeed`: pulls 1-minute bars via the Alpaca Markets REST API.
- `AlpacaLiveFeed`: subscribes to Alpaca Markets WebSocket for closed 1m bars.

All feeds produce pandas Series whose name is the bar's close timestamp
(timezone-aware UTC). Columns: open, high, low, close, volume.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Callable, Iterator

import pandas as pd

log = logging.getLogger(__name__)

RAW_BAR_COLUMNS = ["open", "high", "low", "close", "volume"]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _normalize(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize a raw bar DataFrame to UTC DatetimeIndex with lowercase OHLCV."""
    df = df.copy()
    cols_lower = {c.lower(): c for c in df.columns}

    ts_col = None
    for candidate in ("timestamp", "time", "ts", "datetime", "date"):
        if candidate in cols_lower:
            ts_col = cols_lower[candidate]
            break

    if ts_col is not None:
        df.index = pd.to_datetime(df[ts_col], utc=True)
        df = df.drop(columns=[ts_col])
    else:
        if not isinstance(df.index, pd.DatetimeIndex):
            raise ValueError("CSV must have a timestamp column or a DatetimeIndex")
        if df.index.tz is None:
            df.index = df.index.tz_localize("UTC")
        else:
            df.index = df.index.tz_convert("UTC")

    df.columns = [c.lower() for c in df.columns]
    missing = [c for c in RAW_BAR_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"Feed is missing required columns: {missing}")
    df = df[RAW_BAR_COLUMNS].sort_index()
    return df


# ---------------------------------------------------------------------------
# Interfaces
# ---------------------------------------------------------------------------

class HistoricalBarFeed(ABC):
    """Pulls a finite range of bars for replay."""

    @abstractmethod
    def load(self, start: date | None = None, end: date | None = None) -> pd.DataFrame:
        ...


class LiveBarFeed(ABC):
    """Pushes closed 1-minute bars to a callback."""

    @abstractmethod
    def run(self, on_bar: Callable[[pd.Series], None]) -> None:
        ...


def iter_bars(df: pd.DataFrame) -> Iterator[pd.Series]:
    """Yield bars one at a time (for replay)."""
    for ts, row in df.iterrows():
        row.name = ts
        yield row


# ---------------------------------------------------------------------------
# CSV feed
# ---------------------------------------------------------------------------

class CsvBarFeed(HistoricalBarFeed):
    """Reads 1-minute bars from a CSV file on disk."""

    def __init__(self, csv_path: str | Path):
        self.csv_path = Path(csv_path)

    def load(self, start: date | None = None, end: date | None = None) -> pd.DataFrame:
        if not self.csv_path.exists():
            raise FileNotFoundError(self.csv_path)
        df = pd.read_csv(self.csv_path)
        df = _normalize(df)
        if start is not None:
            df = df[df.index.date >= start]
        if end is not None:
            df = df[df.index.date <= end]
        return df


# ---------------------------------------------------------------------------
# Alpaca Markets feeds
# ---------------------------------------------------------------------------

def _alpaca_data_feed(name: str):
    """Map 'iex'/'sip' string to the alpaca-py DataFeed enum."""
    from alpaca.data.enums import DataFeed
    return DataFeed.SIP if name.lower() == "sip" else DataFeed.IEX


class AlpacaHistoricalFeed(HistoricalBarFeed):
    """Historical 1-minute bars via Alpaca Markets REST API."""

    def __init__(
        self,
        api_key_id: str,
        api_secret_key: str,
        symbol: str = "SPY",
        feed: str = "iex",
        cache_dir: Path | None = None,
    ):
        if not api_key_id or not api_secret_key:
            raise ValueError("AlpacaHistoricalFeed requires both API key id and secret")
        self.api_key_id = api_key_id
        self.api_secret_key = api_secret_key
        self.symbol = symbol
        self.feed = feed
        self.cache_dir = cache_dir

    def load(self, start: date | None = None, end: date | None = None) -> pd.DataFrame:
        from alpaca.data.historical import StockHistoricalDataClient
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame

        if start is None:
            raise ValueError("AlpacaHistoricalFeed.load requires a start date")
        end = end or start

        start_dt = datetime.combine(start, time.min, tzinfo=timezone.utc)
        end_dt = datetime.combine(end, time.max, tzinfo=timezone.utc)

        client = StockHistoricalDataClient(self.api_key_id, self.api_secret_key)
        req = StockBarsRequest(
            symbol_or_symbols=self.symbol,
            timeframe=TimeFrame.Minute,
            start=start_dt,
            end=end_dt,
            feed=_alpaca_data_feed(self.feed),
        )
        resp = client.get_stock_bars(req)
        df: pd.DataFrame = resp.df
        if df is None or df.empty:
            return pd.DataFrame(columns=RAW_BAR_COLUMNS)

        # alpaca-py returns a MultiIndex (symbol, timestamp); flatten.
        if isinstance(df.index, pd.MultiIndex):
            df = df.droplevel(0)
        df.index = pd.to_datetime(df.index, utc=True)
        df.index.name = "timestamp"
        df = df[[c for c in RAW_BAR_COLUMNS if c in df.columns]]
        return df.sort_index()


class AlpacaLiveFeed(LiveBarFeed):
    """Live 1-minute closed bars via Alpaca Markets WebSocket.

    Uses alpaca-py's `StockDataStream`. The async bar handler bridges into the
    synchronous `on_bar` callback used by the rest of the pipeline.
    """

    def __init__(
        self,
        api_key_id: str,
        api_secret_key: str,
        symbol: str = "SPY",
        feed: str = "iex",
    ):
        if not api_key_id or not api_secret_key:
            raise ValueError("AlpacaLiveFeed requires both API key id and secret")
        self.api_key_id = api_key_id
        self.api_secret_key = api_secret_key
        self.symbol = symbol
        self.feed = feed

    def run(self, on_bar: Callable[[pd.Series], None]) -> None:
        from alpaca.data.live import StockDataStream

        stream = StockDataStream(
            self.api_key_id,
            self.api_secret_key,
            feed=_alpaca_data_feed(self.feed),
        )

        async def handler(bar) -> None:
            ts = pd.Timestamp(bar.timestamp)
            if ts.tz is None:
                ts = ts.tz_localize("UTC")
            else:
                ts = ts.tz_convert("UTC")
            series = pd.Series(
                {
                    "open": float(bar.open),
                    "high": float(bar.high),
                    "low": float(bar.low),
                    "close": float(bar.close),
                    "volume": float(bar.volume),
                },
                name=ts,
            )
            try:
                on_bar(series)
            except Exception:  # noqa: BLE001
                log.exception("on_bar callback failed")

        stream.subscribe_bars(handler, self.symbol)
        log.info("Alpaca stream subscribed: symbol=%s feed=%s", self.symbol, self.feed)
        stream.run()
