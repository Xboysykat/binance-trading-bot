"""Public market data helpers: REST warm-up and WebSocket kline parsing.

No API key is used here. Only public endpoints:
  * GET  {rest}/fapi/v1/klines   - warm-up history
  * wss  {ws}/stream?streams=... - live klines
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional, Sequence

import requests

from futures_bot.indicators import Candle


def stream_name(symbol: str, timeframe: str) -> str:
    """Binance stream name, for example btcusdt@kline_4h."""
    return f"{symbol.lower()}@kline_{timeframe.lower()}"


def stream_key(symbol: str, timeframe: str) -> str:
    """Key used in the state file: BTCUSDT@4h."""
    return f"{symbol.upper()}@{timeframe.lower()}"


def combined_stream_url(ws_url: str, streams: Sequence[str]) -> str:
    base = ws_url.rstrip("/")
    if "/stream" in base:
        return f"{base}?streams={'/'.join(streams)}"
    return f"{base}/stream?streams={'/'.join(streams)}"


def parse_kline_message(raw: Any) -> Optional[Dict[str, Any]]:
    """Parse one combined-stream message. Returns None for non-kline or bad messages.

    Result: {"key": "BTCUSDT@4h", "symbol": "BTCUSDT", "timeframe": "4h",
             "candle": Candle(...)}
    """
    if isinstance(raw, (str, bytes, bytearray)):
        try:
            message = json.loads(raw)
        except (ValueError, TypeError):
            return None
    elif isinstance(raw, dict):
        message = raw
    else:
        return None
    if not isinstance(message, dict):
        return None
    data = message.get("data") if isinstance(message.get("data"), dict) else message
    if not isinstance(data, dict) or data.get("e") != "kline":
        return None
    k = data.get("k")
    symbol = str(data.get("s", "")).upper()
    if not isinstance(k, dict) or not symbol:
        return None
    interval = str(k.get("i") or "")
    if not interval and isinstance(message.get("stream"), str) and "_" in message["stream"]:
        interval = message["stream"].split("_", 1)[1]
    try:
        candle = Candle(
            open_time=int(k["t"]),
            open=float(k["o"]),
            high=float(k["h"]),
            low=float(k["l"]),
            close=float(k["c"]),
            volume=float(k["v"]),
            close_time=int(k.get("T", int(k["t"]) + 1)),
            closed=bool(k.get("x", False)),
        )
    except (KeyError, TypeError, ValueError):
        return None
    return {
        "key": stream_key(symbol, interval),
        "symbol": symbol,
        "timeframe": interval.lower(),
        "candle": candle,
    }


def fetch_closed_klines(
    rest_url: str,
    symbol: str,
    timeframe: str,
    limit: int = 160,
    session: Optional[requests.Session] = None,
    timeout: float = 15.0,
    now_ms: Optional[int] = None,
) -> List[Candle]:
    """REST warm-up: recent klines for one symbol, newest last.

    Only candles that are already closed are returned, so indicators never see
    a forming candle. Raises RuntimeError on a network or API problem.
    """
    limit = max(2, min(int(limit), 1500))
    url = rest_url.rstrip("/") + "/fapi/v1/klines"
    params = {"symbol": symbol.upper(), "interval": timeframe.lower(), "limit": limit}
    try:
        if session is not None:
            response = session.get(url, params=params, timeout=timeout)
        else:
            response = requests.get(url, params=params, timeout=timeout)
    except requests.RequestException as exc:
        raise RuntimeError(f"warm-up request failed for {symbol} {timeframe}: {type(exc).__name__}") from None
    if response.status_code != 200:
        raise RuntimeError(f"warm-up request failed for {symbol} {timeframe}: HTTP {response.status_code}")
    try:
        rows = response.json()
    except ValueError:
        raise RuntimeError(f"warm-up answer for {symbol} {timeframe} is not JSON") from None
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    candles: List[Candle] = []
    for row in rows if isinstance(rows, list) else []:
        try:
            close_time = int(row[6])
            candles.append(
                Candle(
                    open_time=int(row[0]),
                    open=float(row[1]),
                    high=float(row[2]),
                    low=float(row[3]),
                    close=float(row[4]),
                    volume=float(row[5]),
                    close_time=close_time,
                    closed=close_time < now,
                )
            )
        except (IndexError, TypeError, ValueError):
            continue
    candles = [c for c in candles if c.closed]
    candles.sort(key=lambda c: c.open_time)
    return candles
