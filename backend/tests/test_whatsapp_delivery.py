import inspect
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import whatsapp_delivery as wa

TOKEN = "EAAtest-token-value"


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("MW_WHATSAPP_ENABLED", "1")
    monkeypatch.setenv("MW_WHATSAPP_PHONE_NUMBER_ID", "123456789012345")
    monkeypatch.setenv("MW_WHATSAPP_ACCESS_TOKEN", TOKEN)
    monkeypatch.setenv("MW_WHATSAPP_TO", "+1 (555) 010-0199")
    for name in ("MW_WHATSAPP_TEMPLATE", "MW_WHATSAPP_TEMPLATE_LANG", "MW_WHATSAPP_GRAPH_VERSION"):
        monkeypatch.delenv(name, raising=False)


def test_needs_every_setting(monkeypatch, env):
    assert wa.WhatsAppSender().configured() is True
    monkeypatch.setenv("MW_WHATSAPP_ENABLED", "0")
    sender = wa.WhatsAppSender()
    assert sender.configured() is False
    assert sender.status()["missing"] == ["MW_WHATSAPP_ENABLED"]
    assert sender.send_text("hi") == (False, "not_configured")


def test_bad_recipient_is_not_configured(monkeypatch, env):
    monkeypatch.setenv("MW_WHATSAPP_TO", "call me")
    assert wa.WhatsAppSender().configured() is False


def test_sends_template_to_the_configured_number_only(env):
    calls = []

    def post(url, body, token):
        calls.append((url, body, token))
        return 200, {"messages": [{"id": "wamid.x"}]}

    ok, detail = wa.WhatsAppSender(post=post).send_text("SOL near stop\n95.00")
    assert (ok, detail) == (True, "sent")
    [(url, body, token)] = calls
    assert url == "https://graph.facebook.com/v23.0/123456789012345/messages"
    assert token == TOKEN
    assert body["to"] == "15550100199"
    assert body["type"] == "template"
    assert body["template"]["name"] == "holdings_brief_update"
    assert body["template"]["language"] == {"code": "en_US"}
    [component] = body["template"]["components"]
    assert component["parameters"] == [{"type": "text", "text": "SOL near stop 95.00"}]


def test_no_public_method_accepts_a_recipient():
    for name, method in inspect.getmembers(wa.WhatsAppSender, inspect.isfunction):
        if name.startswith("_"):
            continue
        params = set(inspect.signature(method).parameters)
        assert not params & {"to", "recipient", "phone", "number"}, name


def test_rejection_detail_never_contains_the_token(env, caplog):
    def post(url, body, token):
        return 401, {"error": {"code": 190, "message": f"Invalid token {token[:4]}"}}

    ok, detail = wa.WhatsAppSender(post=post).send_text("x")
    assert ok is False and detail == "http401:190"
    assert TOKEN not in caplog.text and TOKEN not in detail


def test_network_failure_is_reported(env):
    def post(url, body, token):
        raise TimeoutError()

    assert wa.WhatsAppSender(post=post).send_text("x") == (False, "network:TimeoutError")


def test_status_hides_secrets(env):
    status = wa.WhatsAppSender().status()
    assert status["recipient_last4"] == "0199"
    assert TOKEN not in str(status) and "15550100199" not in str(status)


def test_invalid_template_settings_fall_back(monkeypatch, env):
    monkeypatch.setenv("MW_WHATSAPP_TEMPLATE", "Bad Name!")
    monkeypatch.setenv("MW_WHATSAPP_GRAPH_VERSION", "latest")
    calls = []
    wa.WhatsAppSender(post=lambda u, b, t: calls.append((u, b)) or (200, {"messages": [{}]})).send_text("x")
    url, body = calls[0]
    assert "/v23.0/" in url and body["template"]["name"] == "holdings_brief_update"
