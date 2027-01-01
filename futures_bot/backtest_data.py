"""Fetch real Binance USDⓈ-M futures klines for backtests. Needs NO API key.

Source: the Binance public data portal (data.binance.vision). Monthly archives
are used for complete months, daily archives for the other days. Files are
cached under ``.cache/binance_vision`` so repeated runs are fast.
"""

from __future__ import annotations

import csv
import io
import math
import os
import time
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional

import requests

from .exchange import SymbolRules
from .indicators import Candle

VISION_BASE = "https://data.binance.vision/data/futures/um"

BARS_PER_DAY = {
    "1m": 1440, "3m": 480, "5m": 288, "15m": 96, "30m": 48,
    "1h": 24, "2h": 12, "4h": 6, "6h": 4, "8h": 3, "12h": 2,
    "1d": 1, "3d": 1, "1w": 1, "1M": 1,
}

# Approximate exchange filters (tick size, lot step, minimums). The backtest
# does not call the exchange, so these defaults stand in for exchangeInfo.
DEFAULT_RULES = {
    "BTCUSDT": SymbolRules(
        symbol="BTCUSDT", status="TRADING", tick_size=0.10, step_size=0.001,
        min_qty=0.001, max_qty=1000.0, min_notional=100.0,
    ),
    "ETHUSDT": SymbolRules(
        symbol="ETHUSDT", status="TRADING", tick_size=0.01, step_size=0.001,
        min_qty=0.001, max_qty=10000.0, min_notional=20.0,
    ),
}


def default_rules(symbol: str) -> SymbolRules:
    symbol = symbol.upper()
    if symbol in DEFAULT_RULES:
        return DEFAULT_RULES[symbol]
    return SymbolRules(
        symbol=symbol, status="TRADING", tick_size=0.01, step_size=0.001,
        min_qty=0.001, max_qty=1_000_000.0, min_notional=5.0,
    )


@dataclass(frozen=True)
class MarketData:
    symbol: str
    interval: str
    candles: List[Candle]
    start_day: date          # first day of the tested window (warmup is before it)
    end_day: date            # last day of the tested window
    window_start_ms: int
    window_end_ms: int
    files_used: int


def parse_end_date(value: Optional[str]) -> date:
    """Last complete UTC day to test. Default: yesterday (UTC)."""
    if not value:
        return datetime.now(timezone.utc).date() - timedelta(days=1)
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ValueError("use YYYY-MM-DD, for example 2026-12-29") from None


def _day_start_ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)


def _day_end_ms(day: date) -> int:
    return _day_start_ms(day) + 86_400_000 - 1


def warmup_days_for(interval: str, min_candles: int) -> int:
    bars = BARS_PER_DAY.get(interval, 1)
    # A candle at a time; add 2 extra days so enough closed candles exist.
    return max(2, int(math.ceil(min_candles / bars)) + 2)


def parse_kline_csv(raw: bytes) -> List[Candle]:
    """Parse a Binance futures kline CSV (with or without header)."""
    text = raw.decode("utf-8", errors="replace")
    out: List[Candle] = []
    for row in csv.reader(io.StringIO(text)):
        if not row or len(row) < 7:
            continue
        try:
            open_time = int(float(row[0].strip()))
        except ValueError:
            continue  # header line
        try:
            close_time = int(float(row[6].strip()))
            open_p = float(row[1])
            high = float(row[2])
            low = float(row[3])
            close = float(row[4])
            volume = float(row[5])
        except ValueError:
            continue
        # Some archives use microseconds. Normalise to milliseconds.
        if open_time > 10 ** 14:
            open_time //= 1000
            close_time //= 1000
        out.append(
            Candle(
                open_time=open_time, open=open_p, high=high, low=low,
                close=close, volume=volume, close_time=close_time, closed=True,
            )
        )
    return out


def _read_zip_candles(path: str) -> List[Candle]:
    with zipfile.ZipFile(path) as archive:
        names = [n for n in archive.namelist() if n.lower().endswith(".csv")]
        if not names:
            return []
        return parse_kline_csv(archive.read(names[0]))


def _download(path: str, url: str, session: requests.Session, retries: int = 3) -> bool:
    """Download ``url`` into ``path`` (cached). Returns False if not available."""
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return True
    for attempt in range(retries):
        try:
            response = session.get(url, timeout=30)
            if response.status_code == 200 and response.content:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tmp = path + ".part"
                with open(tmp, "wb") as fh:
                    fh.write(response.content)
                os.replace(tmp, path)
                return True
            if response.status_code == 404:
                return False  # not published (yet)
        except requests.RequestException:
            time.sleep(0.5 * (attempt + 1))
    return False


def fetch_klines(
    symbol: str,
    interval: str,
    days: int,
    end_date: Optional[date] = None,
    min_warmup_candles: int = 60,
    cache_dir: str = ".cache/binance_vision",
    base_url: str = VISION_BASE,
    log=print,
) -> MarketData:
    """Download and parse klines for the last ``days`` complete UTC days + warmup.

    Returns candles from ``start_day - warmup`` up to ``end_day`` 23:59:59.999 UTC.
    """
    if days < 1:
        raise ValueError("days must be 1 or more")
    if interval not in BARS_PER_DAY:
        raise ValueError(f"unknown timeframe {interval!r}")
    symbol = symbol.upper()
    end_day = end_date or (datetime.now(timezone.utc).date() - timedelta(days=1))
    start_day = end_day - timedelta(days=days - 1)
    warmup = warmup_days_for(interval, min_warmup_candles)
    fetch_start = start_day - timedelta(days=warmup)
    today = datetime.now(timezone.utc).date()

    session = requests.Session()
    session.headers.update({"User-Agent": "futures-bot-backtest/1.0"})
    symbol_cache = os.path.join(cache_dir, symbol, interval)
    candles: Dict[int, Candle] = {}
    files_used = 0
    missing: List[str] = []
    failed_months = set()
    base_url = base_url.rstrip("/")

    day = fetch_start
    while day <= end_day:
        month_start = day.replace(day=1)
        next_month = (month_start + timedelta(days=32)).replace(day=1)
        month_end = next_month - timedelta(days=1)
        full_past_month = (day == month_start) and (month_end <= end_day) and (month_end < today)

        if full_past_month and month_start not in failed_months:
            name = f"{symbol}-{interval}-{month_start.strftime('%Y-%m')}.zip"
            path = os.path.join(symbol_cache, name)
            url = f"{base_url}/monthly/klines/{symbol}/{interval}/{name}"
            if _download(path, url, session):
                for candle in _read_zip_candles(path):
                    candles[candle.open_time] = candle
                files_used += 1
                day = next_month
                continue
            failed_months.add(month_start)

        name = f"{symbol}-{interval}-{day.isoformat()}.zip"
        path = os.path.join(symbol_cache, name)
        url = f"{base_url}/daily/klines/{symbol}/{interval}/{name}"
        if _download(path, url, session):
            for candle in _read_zip_candles(path):
                candles[candle.open_time] = candle
            files_used += 1
        else:
            missing.append(day.isoformat())
        day += timedelta(days=1)

    ordered = [candles[key] for key in sorted(candles)]
    if not ordered:
        raise RuntimeError(
            f"no kline data found for {symbol} {interval} between {fetch_start} and {end_day}. "
            "Check the symbol, the timeframe and your internet connection."
        )
    # The newest day's archive is published some hours after the day ends.
    # If it is not there yet, move the window back to the last published day.
    last_day_with_data = datetime.fromtimestamp(ordered[-1].open_time / 1000.0, tz=timezone.utc).date()
    if last_day_with_data < end_day:
        end_day = last_day_with_data
        start_day = end_day - timedelta(days=days - 1)
    # Only warn about gaps inside the tested window; trailing unpublished days are expected.
    missing = [m for m in missing if m <= end_day.isoformat()]
    if missing:
        shown = ", ".join(missing[:5]) + (" ..." if len(missing) > 5 else "")
        log(f"  warning: {symbol}: {len(missing)} day(s) inside the window had no archive: {shown}")
    log(
        f"  {symbol} {interval}: {len(ordered)} candles, {files_used} archive file(s); "
        f"tested window {start_day} .. {end_day} (latest published day {last_day_with_data})"
    )
    return MarketData(
        symbol=symbol,
        interval=interval,
        candles=ordered,
        start_day=start_day,
        end_day=end_day,
        window_start_ms=_day_start_ms(start_day),
        window_end_ms=_day_end_ms(end_day),
        files_used=files_used,
    )
