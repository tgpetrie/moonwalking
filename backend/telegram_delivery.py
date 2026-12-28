"""Telegram delivery for holdings alerts, through the Telegram Bot API.

Messages go to exactly one chat: ``MW_TELEGRAM_CHAT_ID``. The chat id comes
from the server's environment only; nothing here accepts a chat id from a
caller, a request or the database. The only thing read back from the bot is
a button press (:func:`poll_callbacks`), and only when it comes from that same
chat and from the owner; anything else is ignored. The bot token is part of
the request URL, so it is never logged, returned or included in an error
detail.

Settings (in the server's .env, entered by the owner):

- ``MW_TELEGRAM_BOT_TOKEN``           the token @BotFather gave
- ``MW_TELEGRAM_CHAT_ID``             your own chat id (see scripts/telegram_chat_id.py)
- ``MW_HOLDINGS_TELEGRAM_ENABLED``    default 1; set 0 to stop holdings messages
- ``MW_NEWS_TELEGRAM_ENABLED``        default 1; set 0 to stop news and buzz messages
- ``MW_TELEGRAM_BUTTONS``             default 1; set 0 to drop Open/Snooze buttons
- ``MW_TELEGRAM_OWNER_USER_ID``       only needed when the chat is a group: the
                                      Telegram user id allowed to press Snooze

The same token and chat id names are used by the older signal-alert
dispatcher, which stays off unless ``MW_ALERT_NOTIFY_ENABLED=1``.
"""

from __future__ import annotations

import json
import time
import threading
from concurrent.futures import ThreadPoolExecutor

_outbound = ThreadPoolExecutor(max_workers=1, thread_name_prefix="telegram")
_next = {}


_backoff = {}


def schedule(post, url, body, attempt):
    def retry():
        try:
            status, _ = queued_post(post, url, body, attempt)
            if status >= 400:
                logging.warning("Telegram background request failed: HTTP %s", status)
        except Exception as exc:
            logging.warning("Telegram retry failed: %s", type(exc).__name__)

    wait = max(0, _backoff[body["chat_id"]] - time.monotonic())
    timer = threading.Timer(wait, _outbound.submit, args=(retry,))
    timer.daemon = True
    timer.start()
    return 202, {"ok": True, "queued": True}


def queued_post(post, url, body, attempt=0):
    chat = body["chat_id"]
    if _backoff.get(chat, 0) > time.monotonic():
        return schedule(post, url, body, attempt)
    time.sleep(max(0, _next.get(chat, 0) - time.monotonic()))
    _next[chat] = time.monotonic() + 1
    status, payload = post(url, dict(body))
    description = str(payload.get("description", "")).lower()
    if (
        status == 400
        and "message_id" in body
        and "message is not modified" in description
    ):
        return 200, {"ok": True}
    if (
        status == 400
        and "message_thread_id" in body
        and ("thread" in description or "topic" in description)
    ):
        logging.warning("Telegram topic unavailable, retrying in General")
        body.pop("message_thread_id")
        return queued_post(post, url, body, attempt)
    if status == 429:
        delay = (payload.get("parameters") or {}).get("retry_after", 1)
        _backoff[chat] = time.monotonic() + max(1, float(delay))
        if attempt < 2:
            return schedule(post, url, body, attempt + 1)
    return status, payload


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


def _buttons_enabled() -> bool:
    return (_env("MW_TELEGRAM_BUTTONS") or "1") in {"1", "true", "yes", "on"}


def owner_ids() -> set[str]:
    """Telegram user ids allowed to press buttons: the private chat itself
    (a private chat's id is the user's id) and ``MW_TELEGRAM_OWNER_USER_ID``."""
    ids = set()
    chat = _chat_id()
    if chat and not chat.startswith("-"):
        ids.add(chat)
    extra = _env("MW_TELEGRAM_OWNER_USER_ID")
    if re.fullmatch("[1-9][0-9]{2,19}", extra):
        ids.add(extra)
    return ids


def _post_json(
    url: str, body: dict[str, Any], timeout: float = None
) -> tuple[int, dict[str, Any]]:
    request = Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(
            request, timeout=timeout or TIMEOUT_SECONDS
        ) as response:  # noqa: S310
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
        topic: str = "DIGEST",
        loud: bool = False,
    ):
        self._post = post or _post_json
        self.enabled_env = enabled_env
        self._test_text = test_text or _TEST_TEXT
        self.topic = topic
        self.loud = loud
        self.local = threading.local()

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

    def send_html(self, text: str, *, loud: bool = False) -> tuple[bool, str]:
        return self.dispatch(text, self.topic, loud=loud)

    def dispatch(self, text, topic, edit=None, markup=None, *, loud=False):
        """A message arrives without sound unless it, or its sender, is ``loud``."""
        self.local.receipt = None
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
        if not edit:
            body["disable_notification"] = not (loud or self.loud)
        if markup and _buttons_enabled():
            body["reply_markup"] = markup
        thread = _env(f"TELEGRAM_TOPIC_{topic}_ID")
        if edit:
            if edit[0] != body["chat_id"] or not edit[2]:
                return False, "chat_changed"
            body["message_id"] = edit[2]
        elif (
            body["chat_id"].startswith("-100")
            and re.fullmatch("[1-9][0-9]{0,14}", thread or "")
            and int(thread) > 1
        ):
            body["message_thread_id"] = int(thread)
        method = "editMessageText" if edit else "sendMessage"
        url = f"{API_BASE}/bot{_token()}/{method}"
        try:
            status, payload = _outbound.submit(
                queued_post, self._post, url, body
            ).result()
        except Exception as exc:  # network errors can carry the URL: log the type only
            logging.warning("Telegram send failed: %s", type(exc).__name__)
            return False, f"network:{type(exc).__name__}"
        if 200 <= status < 300 and payload.get("ok"):
            if payload.get("queued"):
                return True, "queued"
            result = payload.get("result")
            if isinstance(result, dict) and result.get("message_id"):
                self.local.receipt = (
                    body["chat_id"],
                    body.get("message_thread_id"),
                    result["message_id"],
                )
            return True, "sent"
        code = payload.get("error_code") or status
        description = str(payload.get("description") or "")[:120]
        logging.warning("Telegram send rejected: http %s %s", code, description)
        return False, f"http{code}"

    def send_test(self) -> tuple[bool, str]:
        return self.send_html(self._test_text)


sender = TelegramSender()

POLL_SECONDS = 25


def allowed_press(query: dict[str, Any]) -> bool:
    """A button press counts only from the configured chat and the owner."""
    chat = _chat_id()
    message = query.get("message") or {}
    pressed_in = str((message.get("chat") or {}).get("id", ""))
    pressed_by = str((query.get("from") or {}).get("id", ""))
    return bool(chat) and pressed_in == chat and pressed_by in owner_ids()


def poll_callbacks(handle, stop_event, post=None) -> None:
    """Long-poll the bot for Snooze presses until ``stop_event`` is set.

    ``handle(data) -> str`` applies a press and returns the short reply shown
    in Telegram. Presses from anyone but the owner, or from another chat, are
    answered "Not allowed" and otherwise ignored. Only ``callback_query``
    updates are requested, so ordinary messages to the bot are never read.
    Two servers polling the same bot token conflict (HTTP 409): run this on
    one server only (``MW_TELEGRAM_BUTTONS=0`` elsewhere).
    """
    post = post or _post_json
    offset = None
    while not stop_event.is_set():
        token = _token()
        if not (token and _chat_id() and _buttons_enabled()):
            stop_event.wait(60)
            continue
        body = {"timeout": POLL_SECONDS, "allowed_updates": ["callback_query"]}
        if offset is not None:
            body["offset"] = offset
        try:
            status, payload = post(
                f"{API_BASE}/bot{token}/getUpdates", body, POLL_SECONDS + 10
            )
        except Exception as exc:
            logging.warning("Telegram button poll failed: %s", type(exc).__name__)
            stop_event.wait(15)
            continue
        if status != 200 or not payload.get("ok"):
            logging.warning("Telegram button poll rejected: http %s", status)
            stop_event.wait(60 if status == 409 else 15)
            continue
        for update in payload.get("result") or []:
            offset = max(offset or 0, int(update.get("update_id", 0)) + 1)
            query = update.get("callback_query")
            if not isinstance(query, dict) or not query.get("id"):
                continue
            if allowed_press(query):
                try:
                    reply = handle(str(query.get("data") or ""))
                except Exception as exc:
                    logging.warning("Telegram button failed: %s", type(exc).__name__)
                    reply = "Could not apply that. Try again."
            else:
                reply = "Not allowed."
            try:
                post(
                    f"{API_BASE}/bot{token}/answerCallbackQuery",
                    {"callback_query_id": query["id"], "text": str(reply)[:190]},
                )
            except Exception as exc:
                logging.warning("Telegram button reply failed: %s", type(exc).__name__)
