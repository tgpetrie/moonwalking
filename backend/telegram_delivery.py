"""Telegram delivery for holdings alerts, through the Telegram Bot API.

Messages go to exactly one chat: ``MW_TELEGRAM_CHAT_ID``. The chat id comes
from the server's environment only; nothing here accepts a chat id from a
caller, a request or the database, and nothing reads what other people send to
the bot. The bot token is part of the request URL, so it is never logged,
returned or included in an error detail.

Settings (in the server's .env, entered by the owner):

- ``MW_TELEGRAM_BOT_TOKEN``           the token @BotFather gave
- ``MW_TELEGRAM_CHAT_ID``             your own chat id (see scripts/telegram_chat_id.py)
- ``MW_HOLDINGS_TELEGRAM_ENABLED``    default 1; set 0 to stop holdings messages
- ``MW_NEWS_TELEGRAM_ENABLED``        default 1; set 0 to stop news and buzz messages

The same token and chat id names are used by the older signal-alert
dispatcher, which stays off unless ``MW_ALERT_NOTIFY_ENABLED=1``.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Callable
from urllib.error import HTTPError
from urllib.request import Request, urlopen

API_BASE = "https://api.telegram.org"
TIMEOUT_SECONDS = 10
MAX_MESSAGE_CHARS = 4000  # Telegram's limit is 4096 after entity parsing

_TOKEN_RE = re.compile(r"[0-9]{5,15}:[A-Za-z0-9_-]{30,64}")
_CHAT_RE = re.compile(r"-?[0-9]{3,20}")

_TEST_TEXT = (
    "<b>✅ BHABIT holdings alerts</b>\n"
    "\n"
    "Test message from the BHABIT server. Delivery works.\n"
    "\n"
    "<b>You'll hear from me when a held coin:</b>\n"
    "• nears or hits its stop\n"
    "• nears or reaches its first trim\n"
    "• moves sharply in 5 or 15 minutes\n"
    "• trades on unusual volume"
)


def _env(name: str) -> str:
    return str(os.getenv(name, "") or "").strip()


def _token() -> str | None:
    value = _env("MW_TELEGRAM_BOT_TOKEN")
    return value if _TOKEN_RE.fullmatch(value) else None


def _chat_id() -> str | None:
    value = _env("MW_TELEGRAM_CHAT_ID")
    return value if _CHAT_RE.fullmatch(value) else None


def _enabled(name: str = "MW_HOLDINGS_TELEGRAM_ENABLED") -> bool:
    return (_env(name) or "1") in {"1", "true", "yes", "on"}


def _post_json(url: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    request = Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            return response.status, json.loads(response.read() or b"{}")
    except HTTPError as exc:
        try:
            payload = json.loads(exc.read() or b"{}")
        except Exception:
            payload = {}
        return exc.code, payload


class TelegramSender:
    """HTML messages to the single configured chat.

    ``enabled_env`` names the on/off switch, so holdings and news alerts can be
    turned off separately while sharing one bot and one chat.
    """

    def __init__(
        self,
        post: Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]] | None = None,
        *,
        enabled_env: str = "MW_HOLDINGS_TELEGRAM_ENABLED",
        test_text: str | None = None,
    ):
        self._post = post or _post_json
        self.enabled_env = enabled_env
        self._test_text = test_text or _TEST_TEXT

    def configured(self) -> bool:
        return bool(_enabled(self.enabled_env) and _token() and _chat_id())

    def status(self) -> dict[str, Any]:
        """Readiness without secrets: only the chat id's last 4 digits."""
        chat = _chat_id()
        missing = [
            name
            for name, ok in (
                ("MW_TELEGRAM_BOT_TOKEN", bool(_token())),
                ("MW_TELEGRAM_CHAT_ID", bool(chat)),
                (self.enabled_env, _enabled(self.enabled_env)),
            )
            if not ok
        ]
        return {
            "channel": "telegram",
            "configured": not missing,
            "missing": missing,
            "chat_last4": chat[-4:] if chat else None,
        }

    def send_html(self, text: str) -> tuple[bool, str]:
        """Send ``text`` (Telegram HTML). Returns ``(ok, short safe detail)``."""
        if not self.configured():
            return False, "not_configured"
        text = str(text or "").strip()
        if not text:
            return False, "empty"
        if len(text) > MAX_MESSAGE_CHARS:
            text = text[: MAX_MESSAGE_CHARS - 1] + "…"
        body = {
            "chat_id": _chat_id(),
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        url = f"{API_BASE}/bot{_token()}/sendMessage"
        try:
            status, payload = self._post(url, body)
        except Exception as exc:  # network errors can carry the URL: log the type only
            logging.warning("Telegram send failed: %s", type(exc).__name__)
            return False, f"network:{type(exc).__name__}"
        if 200 <= status < 300 and payload.get("ok"):
            return True, "sent"
        code = payload.get("error_code") or status
        description = str(payload.get("description") or "")[:120]
        logging.warning("Telegram send rejected: http %s %s", code, description)
        return False, f"http{code}"

    def send_test(self) -> tuple[bool, str]:
        return self.send_html(self._test_text)


sender = TelegramSender()
