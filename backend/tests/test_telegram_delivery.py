import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import telegram_delivery as td

TOKEN = "123456789:AAEexampleexampleexampleexample_x-1"
CHAT = "987654321"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("MW_TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("MW_TELEGRAM_CHAT_ID", CHAT)
    monkeypatch.delenv("MW_HOLDINGS_TELEGRAM_ENABLED", raising=False)


def _sender(status=200, payload=None, exc=None):
    calls = []

    def post(url, body):
        calls.append((url, body))
        if exc:
            raise exc
        return status, payload if payload is not None else {"ok": True}

    sender = td.TelegramSender(post=post)
    sender.calls = calls
    return sender


def test_sends_html_to_the_configured_chat_only():
    sender = _sender()
    assert sender.send_html("<b>hi</b>") == (True, "sent")
    url, body = sender.calls[0]
    assert url == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert body == {
        "chat_id": CHAT,
        "text": "<b>hi</b>",
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
        "disable_notification": True,
    }


def test_a_message_is_silent_unless_it_or_its_sender_is_loud():
    sender = _sender()
    sender.send_html("now", loud=True)
    sender.loud = True
    sender.send_html("too")
    assert [body["disable_notification"] for _, body in sender.calls] == [False, False]


def test_send_has_no_recipient_parameter():
    import inspect

    assert list(inspect.signature(td.TelegramSender.send_html).parameters) == [
        "self",
        "text",
        "loud",
    ]


def test_status_never_shows_the_token():
    status = _sender().status()
    assert status == {
        "channel": "telegram",
        "configured": True,
        "missing": [],
        "chat_last4": "4321",
    }
    assert TOKEN not in str(status)


def test_missing_or_malformed_settings_are_not_configured(monkeypatch):
    monkeypatch.setenv("MW_TELEGRAM_BOT_TOKEN", "not-a-token")
    monkeypatch.delenv("MW_TELEGRAM_CHAT_ID")
    sender = _sender()
    assert sender.configured() is False
    assert sender.status()["missing"] == [
        "MW_TELEGRAM_BOT_TOKEN",
        "MW_TELEGRAM_CHAT_ID",
    ]
    assert sender.send_html("x") == (False, "not_configured") and sender.calls == []


def test_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("MW_HOLDINGS_TELEGRAM_ENABLED", "0")
    assert _sender().configured() is False


def test_rejection_detail_has_code_but_no_token(caplog):
    sender = _sender(
        status=400,
        payload={"ok": False, "error_code": 400, "description": "chat not found"},
    )
    with caplog.at_level(logging.WARNING):
        assert sender.send_html("x") == (False, "http400")
    assert TOKEN not in caplog.text


def test_network_error_logs_type_only(caplog):
    sender = _sender(
        exc=OSError(f"failed to reach https://api.telegram.org/bot{TOKEN}/sendMessage")
    )
    with caplog.at_level(logging.WARNING):
        assert sender.send_html("x") == (False, "network:OSError")
    assert TOKEN not in caplog.text


def test_long_text_is_truncated():
    sender = _sender()
    sender.send_html("a" * 5000)
    assert len(sender.calls[0][1]["text"]) == td.MAX_MESSAGE_CHARS


def test_test_message_goes_through_send_html():
    sender = _sender()
    assert sender.send_test() == (True, "sent")
    assert "Delivery works" in sender.calls[0][1]["text"]
