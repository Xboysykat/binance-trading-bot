"""Logging setup: rotating text log + JSON-lines trade log + console."""

from __future__ import annotations

import logging
import os
import time
from logging.handlers import RotatingFileHandler


def setup_logging(log_dir: str, level: int = logging.INFO) -> logging.Logger:
    os.makedirs(log_dir, exist_ok=True)

    plain = logging.Formatter(
        "%(asctime)s UTC | %(levelname)-8s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    plain.converter = time.gmtime

    logger = logging.getLogger("futures_bot")
    logger.setLevel(level)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    file_handler = RotatingFileHandler(
        os.path.join(log_dir, "bot.log"), maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(plain)
    logger.addHandler(file_handler)

    console = logging.StreamHandler()
    console.setFormatter(plain)
    logger.addHandler(console)

    # Trades get their own machine-readable file: one JSON object per line.
    trades = logging.getLogger("futures_bot.trades")
    trades.setLevel(logging.INFO)
    trades.propagate = False
    for handler in list(trades.handlers):
        trades.removeHandler(handler)
        handler.close()
    trade_handler = RotatingFileHandler(
        os.path.join(log_dir, "trades.jsonl"), maxBytes=5 * 1024 * 1024, backupCount=10, encoding="utf-8"
    )
    trade_handler.setFormatter(logging.Formatter("%(message)s"))
    trades.addHandler(trade_handler)

    return logger
