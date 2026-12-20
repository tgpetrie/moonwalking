"""WhatsApp delivery through Meta's WhatsApp Business Platform (Cloud API).

Sends one approved *utility* message template with a single body parameter to
exactly one recipient: ``MW_WHATSAPP_TO``. The recipient comes from the server's
environment only; nothing here accepts a recipient from a caller, a request or
the database, so code cannot be pointed at another number.

Settings (all in the server's .env, entered by the owner):

- ``MW_WHATSAPP_ENABLED=1``           turn sending on
- ``MW_WHATSAPP_PHONE_NUMBER_ID``     the sending number's id in WhatsApp Manager
- ``MW_WHATSAPP_ACCESS_TOKEN``        a permanent system-user token
- ``MW_WHATSAPP_TO``                  the one recipient, digits with country code
- ``MW_WHATSAPP_TEMPLATE``            approved template name (default below)
- ``MW_WHATSAPP_TEMPLATE_LANG``       template language code (default en_US)
- ``MW_WHATSAPP_GRAPH_VERSION``       Graph API version (default below)

The access token is never logged or returned.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_TEMPLATE = "holdings_brief_update"
DEFAULT_LANG = "en_US"
DEFAULT_GRAPH_VERSION = "v23.0"
TIMEOUT_SECONDS = 15

_TEST_TEXT = (
    "test message from the BHABIT server. Delivery is set up; "
    "real updates arrive only when a level moves or price nears a stop or trim"
)


def _env(name: str) -> str:
    return str(os.getenv(name, "") or "").strip()


def _recipient() -> str | None:
    digits = re.sub(r"[\s+\-()]", "", _env("MW_WHATSAPP_TO"))
    return digits if re.fullmatch(r"[1-9][0-9]{7,14}", digits) else None


def _phone_number_id() -> str | None:
    value = _env("MW_WHATSAPP_PHONE_NUMBER_ID")
    return value if re.fullmatch(r"[0-9]{5,30}", value) else None


def _graph_version() -> str:
    value = _env("MW_WHATSAPP_GRAPH_VERSION") or DEFAULT_GRAPH_VERSION
    return value if re.fullmatch(r"v[0-9]{1,3}\.[0-9]{1,2}", value) else DEFAULT_GRAPH_VERSION


def _template() -> str:
    value = _env("MW_WHATSAPP_TEMPLATE") or DEFAULT_TEMPLATE
    return value if re.fullmatch(r"[a-z0-9_]{1,512}", value) else DEFAULT_TEMPLATE


def _lang() -> str:
    value = _env("MW_WHATSAPP_TEMPLATE_LANG") or DEFAULT_LANG
    return value if re.fullmatch(r"[a-z]{2,3}(_[A-Z]{2})?", value) else DEFAULT_LANG


def _post_json(url: str, body: dict[str, Any], token: str) -> tuple[int, dict[str, Any]]:
    request = Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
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


class WhatsAppSender:
    """Template sends to the single configured recipient."""

    def __init__(self, post: Callable[..., tuple[int, dict[str, Any]]] | None = None):
        self._post = post or _post_json

    def configured(self) -> bool:
        return bool(
            _env("MW_WHATSAPP_ENABLED") in {"1", "true", "yes", "on"}
            and _env("MW_WHATSAPP_ACCESS_TOKEN")
            and _phone_number_id()
            and _recipient()
        )

    def status(self) -> dict[str, Any]:
        """Readiness without secrets: the recipient shows only its last 4 digits."""
        recipient = _recipient()
        missing = [
            name
            for name, ok in (
                ("MW_WHATSAPP_ENABLED", _env("MW_WHATSAPP_ENABLED") in {"1", "true", "yes", "on"}),
                ("MW_WHATSAPP_PHONE_NUMBER_ID", bool(_phone_number_id())),
                ("MW_WHATSAPP_ACCESS_TOKEN", bool(_env("MW_WHATSAPP_ACCESS_TOKEN"))),
                ("MW_WHATSAPP_TO", bool(recipient)),
            )
            if not ok
        ]
        return {
            "configured": not missing,
            "missing": missing,
            "recipient_last4": recipient[-4:] if recipient else None,
            "template": _template(),
            "language": _lang(),
        }

    def send_text(self, text: str) -> tuple[bool, str]:
        """Send ``text`` as the template's one body parameter.

        Returns ``(ok, detail)``; ``detail`` is a short code safe to store.
        """
        if not self.configured():
            return False, "not_configured"
        from holdings_brief import sanitize_param

        param = sanitize_param(text)
        if not param:
            return False, "empty"
        body = {
            "messaging_product": "whatsapp",
            "to": _recipient(),
            "type": "template",
            "template": {
                "name": _template(),
                "language": {"code": _lang()},
                "components": [
                    {"type": "body", "parameters": [{"type": "text", "text": param}]}
                ],
            },
        }
        url = (
            f"https://graph.facebook.com/{_graph_version()}/"
            f"{_phone_number_id()}/messages"
        )
        try:
            status, payload = self._post(url, body, _env("MW_WHATSAPP_ACCESS_TOKEN"))
        except (URLError, TimeoutError, OSError) as exc:
            logging.warning("WhatsApp send failed: %s", type(exc).__name__)
            return False, f"network:{type(exc).__name__}"
        if 200 <= status < 300 and (payload.get("messages") or []):
            return True, "sent"
        error = payload.get("error") or {}
        code = error.get("code")
        message = str(error.get("message") or "")[:160]
        logging.warning("WhatsApp send rejected: http %s code %s %s", status, code, message)
        return False, f"http{status}:{code}" if code else f"http{status}"

    def send_test(self) -> tuple[bool, str]:
        return self.send_text(_TEST_TEXT)


sender = WhatsAppSender()
