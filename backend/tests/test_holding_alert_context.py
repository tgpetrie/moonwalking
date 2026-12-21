"""Alert context lines, Open/Snooze buttons, owner-only presses, snoozes."""

import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import holding_alert_context as hac
import holdings_brief as hb
import holdings_watch as hw
import telegram_delivery as td

TOKEN = "123456789:" + "A" * 35
HOUR = 3600
NOW = 1_000 * HOUR


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for name in (
        "MW_WATCH_COOLDOWN_SECONDS",
        "MW_WATCH_DIGEST_ENABLED",
        "MW_TELEGRAM_OWNER_USER_ID",
        "MW_TELEGRAM_BUTTONS",
        "MW_APP_BASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MW_WATCH_PROXIMITY_MODE", "state")
    monkeypatch.setenv("COINBASE_WS_ENABLED", "false")
    monkeypatch.setattr(hac, "candle_source", None)


@pytest.fixture
def store(tmp_path):
    return hb.HoldingsBriefStore(tmp_path / "ctx.sqlite")


def _bars(closes, lows=None, end=NOW):
    """Hourly bars ending one hour before ``end``, oldest first."""
    n = len(closes)
    lows = lows or closes
    return [
        [
            end - (n - i) * HOUR,
            lows[i],
            max(closes[i], lows[i]) * 1.01,
            closes[i],
            closes[i],
            1.0,
        ]
        for i in range(n)
    ]


# --- structure ---------------------------------------------------------------


def test_zone_touches_counts_runs_and_holds():
    lows = [11, 10.2, 10.1, 11, 11, 10.25, 11, 11, 9.8, 9.7]
    closes = [11, 10.6, 10.5, 11, 11, 10.6, 11, 11, 9.9, 9.8]
    read = hac.zone_touches(_bars(closes, lows), 10.0, 10.3)
    assert read["touches"] == 3
    assert read["held"] == 2  # the third run closed under the zone
    assert read["closes_below"] == 2


def test_zone_touches_needs_a_zone_and_bars():
    assert hac.zone_touches([], 10, 11) is None
    assert hac.zone_touches(_bars([10]), None, 11) is None


def test_structure_line_reads_like_a_person():
    lows = [11, 10.2, 11, 10.1, 11]
    candles = _bars([11, 10.5, 11, 10.4, 11], lows)
    event = dict(support_low=10.0, support_high=10.3, price=9.9)
    line = hac.structure_line(event, candles)
    assert line.startswith("Support 10")
    assert "tested 2 times in 5 h, held each time; price is below it now." in line


# --- trend vs BTC --------------------------------------------------------------


def test_trend_line_compares_with_btc(monkeypatch):
    coin = _bars([100.0] * 30)
    btc = _bars([50_000.0] * 30)
    monkeypatch.setattr(hac, "candle_source", lambda s: btc if s == "BTC" else coin)
    event = dict(symbol="AMP", price=94.0)
    line = hac.trend_line(event, coin, {"BTC": {"price": 49_500.0}}, NOW)
    assert line == "1h -6.0% vs BTC -1.0% · 24h -6.0% vs BTC -1.0%: weaker than BTC."


def test_trend_line_without_candles_is_dropped():
    assert hac.trend_line(dict(symbol="AMP", price=1.0), None, {}, NOW) is None


# --- catalyst -----------------------------------------------------------------


def _cluster(store, symbol, status, minutes_ago, origin="EXOGENOUS"):
    with store._connect() as db:
        db.execute(
            """INSERT INTO market_event_clusters (cluster_id, stream_origin, category,
            headline, verification_status, source_tier, lineage_count, is_rumor_capped,
            source_urls_json, importance_score, urgency_tier, affected_symbols_json,
            first_seen_ms, updated_at_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                f"c-{symbol}-{status}",
                origin,
                "LISTING",
                f"{symbol} news ({status})",
                status,
                1,
                1,
                int(status == "UNVERIFIED"),
                "[]",
                70,
                "HIGH",
                json.dumps([symbol]),
                int((NOW - minutes_ago * 60) * 1000),
                int(NOW * 1000),
            ),
        )


def test_catalyst_line_uses_verified_reports_only(store):
    assert hac.catalyst_line(store, "AMP", NOW).startswith("No verified news")
    _cluster(store, "AMP", "UNVERIFIED", 5)
    assert hac.catalyst_line(store, "AMP", NOW).startswith("No verified news")
    _cluster(store, "AMP", "VERIFIED", 12)
    assert hac.catalyst_line(store, "AMP", NOW) == (
        "Catalyst (report, verified, 12 min ago): AMP news (VERIFIED)"
    )


# --- buttons and snooze --------------------------------------------------------


def test_buttons_open_the_focused_coin_and_snooze():
    markup = hac.buttons(dict(symbol="AMP", kind="support_broken"))
    row = markup["inline_keyboard"][0]
    assert row[0] == {
        "text": "Open AMP",
        "url": "https://bhabit.net/app/portfolio?focus=AMP",
    }
    assert [b["callback_data"] for b in row[1:]] == ["snz:AMP:3600", "snz:AMP:14400"]


def test_stop_hits_have_no_snooze_button():
    row = hac.buttons(dict(symbol="AMP", kind="stop_hit"))["inline_keyboard"][0]
    assert [b["text"] for b in row] == ["Open AMP"]


def test_callback_rejects_unknown_buttons(store):
    assert hac.handle_callback(store, "snz:AMP:999", NOW) == "Unknown button."
    assert hac.handle_callback(store, "rm -rf", NOW) == "Unknown button."
    assert hac.active_snoozes(store, NOW) == {}


class Sender:
    def __init__(self):
        self.sent = []
        self.local = threading.local()

    def configured(self):
        return True

    def dispatch(self, text, topic, edit=None, markup=None):
        self.sent.append(dict(text=text, topic=topic, markup=markup))
        self.local.receipt = ("1", None, len(self.sent))
        return True, "sent"


def _event(kind="support_broken", symbol="AMP"):
    return dict(
        symbol=symbol,
        kind=kind,
        tier="large",
        price=9.9,
        value_usd=2_000,
        share_pct=12.0,
        stop=9.5,
        trim=12.0,
        stop_dist=4.0,
        trim_dist=21.0,
        support_low=10.0,
        support_high=10.3,
        atr_pct=1.0,
        move_15m=-2.0,
        severity=2.5 if kind == "stop_hit" else 1.0,
        urgent=True,
        transition=True,
        lines=dict(near_stop=9.6, near_trim=11.8),
    )


def test_alert_has_context_and_buttons(store, monkeypatch):
    lows = [11, 10.2, 11, 10.1, 11]
    monkeypatch.setattr(
        hac, "candle_source", lambda s: _bars([11, 10.5, 11, 10.4, 11], lows)
    )
    sender = Sender()
    hw.deliver([_event()], store=store, sender=sender, now=NOW)
    message = sender.sent[0]
    assert "Support 10" in message["text"] and "held each time" in message["text"]
    assert "No verified news" in message["text"]
    assert "Why this alert" not in message["text"]
    assert message["markup"]["inline_keyboard"][0][0]["text"] == "Open AMP"


def test_snoozed_coin_is_recorded_not_sent_but_stop_hit_gets_through(store):
    assert hac.handle_callback(store, "snz:AMP:3600", NOW).startswith(
        "AMP snoozed until"
    )
    sender = Sender()
    out = hw.deliver([_event()], store=store, sender=sender, now=NOW + 60)
    assert out == [dict(symbol="AMP", kind="support_broken", delivery="SNOOZED")]
    assert sender.sent == []
    out = hw.deliver([_event("stop_hit")], store=store, sender=sender, now=NOW + 120)
    assert out[0]["delivery"] == "sent"
    out = hw.deliver(
        [_event("near_stop")], store=store, sender=sender, now=NOW + 3600 + 10
    )
    assert out[0]["delivery"] == "sent"  # snooze over


def test_snoozed_alert_stays_on_the_page(store):
    hac.handle_callback(store, "snz:AMP:3600", NOW)
    hw.deliver([_event()], store=store, sender=Sender(), now=NOW + 60)
    assert [r["delivery"] for r in store.recent_alerts(5)] == ["SNOOZED"]


# --- Telegram: markup and owner-only presses -----------------------------------


def _telegram(monkeypatch, chat="555123"):
    monkeypatch.setenv("MW_TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("MW_TELEGRAM_CHAT_ID", chat)
    monkeypatch.setenv("MW_HOLDINGS_TELEGRAM_ENABLED", "1")


def test_dispatch_sends_reply_markup(monkeypatch):
    _telegram(monkeypatch)
    calls = []

    def post(url, body):
        calls.append(body)
        return 200, {"ok": True, "result": {"message_id": 7}}

    markup = hac.buttons(dict(symbol="AMP", kind="near_stop"))
    assert td.TelegramSender(post=post).dispatch("hi", "STOPS", markup=markup)[0]
    assert calls[0]["reply_markup"] == markup
    monkeypatch.setenv("MW_TELEGRAM_BUTTONS", "0")
    td.TelegramSender(post=post).dispatch("hi", "STOPS", markup=markup)
    assert "reply_markup" not in calls[1]


def _press(update_id, chat, user, data="snz:AMP:3600"):
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"q{update_id}",
            "data": data,
            "from": {"id": user},
            "message": {"chat": {"id": chat}},
        },
    }


def _poll(monkeypatch, updates, chat="555123"):
    _telegram(monkeypatch, chat)
    stop = threading.Event()
    pressed, answers, bodies = [], [], []

    def post(url, body, timeout=None):
        if url.endswith("/getUpdates"):
            bodies.append(body)
            if len(bodies) > 1:
                stop.set()
                return 200, {"ok": True, "result": []}
            return 200, {"ok": True, "result": updates}
        answers.append(body)
        return 200, {"ok": True}

    def handle(data):
        pressed.append(data)
        return "done"

    td.poll_callbacks(handle, stop, post=post)
    return pressed, answers, bodies


def test_only_the_owner_in_the_owner_chat_can_press(monkeypatch):
    pressed, answers, bodies = _poll(
        monkeypatch,
        [
            _press(1, 555123, 555123),  # owner, own chat
            _press(2, 555123, 999),  # someone else
            _press(3, 777, 555123),  # owner, other chat
        ],
    )
    assert pressed == ["snz:AMP:3600"]
    assert [a["text"] for a in answers] == ["done", "Not allowed.", "Not allowed."]
    assert bodies[0]["allowed_updates"] == ["callback_query"]
    assert bodies[1]["offset"] == 4


def test_group_chat_needs_an_owner_user_id(monkeypatch):
    pressed, _, _ = _poll(monkeypatch, [_press(1, -100123, 555)], chat="-100123")
    assert pressed == []
    monkeypatch.setenv("MW_TELEGRAM_OWNER_USER_ID", "555")
    pressed, _, _ = _poll(monkeypatch, [_press(1, -100123, 555)], chat="-100123")
    assert pressed == ["snz:AMP:3600"]
