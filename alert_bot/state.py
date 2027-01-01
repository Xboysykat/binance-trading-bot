"""Small JSON state file for the alert bot, so restarts do not lose position tracking.

Structure:
{
  "streams": {
    "BTCUSDT@4h": {
      "position": "NONE" | "LONG" | "SHORT",
      "trade": null | {entry, stop, take, qty, leverage, ...},
      "last_candle_open_time": 0,
      "last_alert_ms": 0,
      "paper_balance": 1000.0,
      "last_signal": null | "BUY" | "SELL"
    }
  }
}
"""

from __future__ import annotations

import json
import os
from typing import Dict, Optional


def default_stream_state(start_balance: float = 1000.0) -> dict:
    return {
        "position": "NONE",
        "trade": None,
        "last_candle_open_time": 0,
        "last_alert_ms": 0,
        "paper_balance": float(start_balance),
        "last_signal": None,
    }


class AlertStateStore:
    """Load and save the alert bot state with an atomic write."""

    def __init__(self, path: str):
        self.path = path

    def load(self) -> dict:
        if not os.path.exists(self.path):
            return {"streams": {}}
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict) or not isinstance(data.get("streams", {}), dict):
                raise ValueError("unexpected state format")
            data.setdefault("streams", {})
            return data
        except (OSError, ValueError):
            # Keep the broken file aside for inspection and start clean.
            try:
                os.replace(self.path, self.path + ".broken")
            except OSError:
                pass
            return {"streams": {}}

    def save(self, state: dict) -> None:
        folder = os.path.dirname(self.path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
        os.replace(tmp, self.path)


def ensure_stream(state: dict, key: str, start_balance: float = 1000.0) -> dict:
    streams = state.setdefault("streams", {})
    if key not in streams or not isinstance(streams[key], dict):
        streams[key] = default_stream_state(start_balance)
    else:
        # Fill missing keys in place so existing references stay valid.
        for field, value in default_stream_state(start_balance).items():
            streams[key].setdefault(field, value)
    return streams[key]


def get_price_text(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value:,.4f}".rstrip("0").rstrip(".")
