"""Minimal Telegram sendMessage client.

The bot token is part of the Telegram URL, so it must never appear in logs or
error text. Every error message is passed through ``redact`` before it leaves
this module.
"""

from __future__ import annotations

import logging
from typing import Optional

import requests

TELEGRAM_API = "https://api.telegram.org"


def redact(text: str, secret: str) -> str:
    """Remove the secret from text (used for error messages and logs)."""
    out = str(text)
    if secret:
        out = out.replace(secret, "***")
    return out


class TelegramClient:
    def __init__(self, token: str, chat_id: str, timeout: float = 10.0, session: Optional[requests.Session] = None):
        self._token = token
        self._chat_id = chat_id
        self._timeout = timeout
        self._session = session

    def __repr__(self) -> str:
        return "TelegramClient(chat_id=***, token=***)"

    def send(self, text: str, log: Optional[logging.Logger] = None) -> bool:
        """Send one message. Returns True on success. Never logs the token."""
        url = f"{TELEGRAM_API}/bot{self._token}/sendMessage"
        payload = {"chat_id": self._chat_id, "text": text, "disable_web_page_preview": True}
        try:
            if self._session is not None:
                response = self._session.post(url, data=payload, timeout=self._timeout)
            else:
                response = requests.post(url, data=payload, timeout=self._timeout)
            ok = response.status_code == 200 and bool(response.json().get("ok"))
            if not ok:
                detail = redact(f"HTTP {response.status_code}", self._token)
                try:
                    detail += " " + redact(str(response.json().get("description", "")), self._token)
                except ValueError:
                    pass
                if log is not None:
                    log.warning("Telegram send failed: %s", detail)
                return False
            return True
        except requests.RequestException as exc:
            if log is not None:
                log.warning("Telegram send failed: %s", redact(f"{type(exc).__name__}: {exc}", self._token))
            return False
        except ValueError:
            if log is not None:
                log.warning("Telegram send failed: unreadable response")
            return False
