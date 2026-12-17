import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as backend_app
import paper_execution_store as store
from paper_loop_watch import PaperLoopWatch

T0 = 1_800_000_000.0
HOUR = 3600
WITHHELD = {"BTC-USD": ["source:news:outlet:unavailable"]}


class Dispatcher:
    def __init__(self, enabled=False, works=True):
        self.enabled, self.works, self.events = enabled, works, []

    def status(self):
        return {"enabled": self.enabled, "channels": {"email": self.enabled}}

    def dispatch(self, events, now=None):
        self.events += events
        return len(events) if self.works else 0


@pytest.fixture(autouse=True)
def no_channels(monkeypatch):
    monkeypatch.delenv("MW_NTFY_URL", raising=False)


def _pass(withheld=None, mode="autonomous", **over):
    return {
        "mode": mode,
        "broker": {"errors": [], "no_candles": []},
        "inputs": {"status": "attached", "sentiment_withheld": withheld or {}},
        "decisions": {"status": "unchanged"},
        **over,
    }


def _run(watch, outcome, start=T0, seconds=HOUR, step=60):
    """Every message sent over ``seconds`` of identical timer passes."""
    times = range(0, int(seconds) + 1, step)
    sent = [(t, watch.observe(outcome, start + t)) for t in times]
    return [(t, message) for t, message in sent if message]


def test_healthy_loop_says_nothing():
    assert _run(PaperLoopWatch(), _pass(), seconds=48 * HOUR) == []


def test_a_withheld_reading_alerts_once_after_an_hour_then_daily():
    sent = _run(PaperLoopWatch(), _pass(WITHHELD), seconds=26 * HOUR)
    assert [t for t, _ in sent] == [HOUR, 25 * HOUR]
    assert "BTC-USD sentiment withheld: source:news:outlet:unavailable" in sent[0][1]
    assert "blocked for 1h" in sent[0][1] and "blocked for 25h" in sent[1][1]


def test_a_short_problem_or_one_that_clears_starts_the_hour_again():
    watch = PaperLoopWatch()
    assert _run(watch, _pass(WITHHELD), seconds=HOUR - 60) == []
    assert watch.observe(_pass(), T0 + HOUR) is None
    assert _run(watch, _pass(WITHHELD), T0 + HOUR + 60, HOUR - 60) == []


def test_time_asleep_is_not_time_blocked():
    watch = PaperLoopWatch()
    watch.observe(_pass(WITHHELD), T0)
    woke = T0 + 8 * HOUR
    assert [t for t, _ in _run(watch, _pass(WITHHELD), woke)] == [HOUR]


@pytest.mark.parametrize(
    "outcome, text",
    [
        ({"status": "invalid_config"}, "invalid_config"),
        ({"status": "error"}, "loop status: error"),
        (_pass(inputs={"status": "feed_not_running"}), "feed_not_running"),
        (_pass(inputs=None), "no market data: error"),
        (_pass(broker={"status": "error"}), "fills and exits"),
        (_pass(broker={"no_candles": ["ETH-USD"]}), "no candles to manage ETH-USD"),
        (_pass(broker={"history_gaps": ["ETH-USD"]}), "too short to manage ETH-USD"),
        (_pass(decisions={"status": "error"}), "decisions are failing"),
    ],
)
def test_other_blockages_alert_too(outcome, text):
    ((when, message),) = _run(PaperLoopWatch(), outcome)
    assert when == HOUR and text in message


def test_failed_decisions_still_count_between_candles():
    watch = PaperLoopWatch()
    failing = _pass(decisions={"status": "ok", "evaluation_errors": 1})
    watch.observe(failing, T0)
    # Until the next candle the loop only reports that nothing changed.
    assert len(_run(watch, _pass(), T0 + 60)) == 1
    watch.observe(_pass(decisions={"status": "ok"}), T0 + 2 * HOUR)
    assert _run(watch, _pass(), T0 + 2 * HOUR + 60, 30 * HOUR) == []


def test_sentiment_only_matters_in_autonomous_mode_and_off_means_silent():
    assert _run(PaperLoopWatch(), _pass(WITHHELD, mode="guardian")) == []
    watch = PaperLoopWatch()
    watch.observe(_pass(WITHHELD), T0)
    assert watch.observe(None, T0 + HOUR) is None
    assert watch.observe(_pass(WITHHELD), T0 + HOUR + 60) is None


def test_evidence_that_went_stale_alerts_in_every_mode():
    stale = {
        "status": "attached",
        "evidence_unusable": {"BTC-USD": "evidence_expired"},
    }
    for mode in ("advisory", "guardian", "autonomous"):
        ((when, message),) = _run(PaperLoopWatch(), _pass(mode=mode, inputs=stale))
        assert when == HOUR
        assert "BTC-USD chart read unusable: evidence_expired" in message


def test_a_second_product_alerts_after_its_own_hour():
    watch = PaperLoopWatch()
    assert len(_run(watch, _pass(broker={"no_candles": ["BTC-USD"]}))) == 1
    # A gap replaces the failed fetch: the same outage, so no new message yet.
    both = _pass(broker={"history_gaps": ["BTC-USD", "ETH-USD"]})
    ((when, message),) = _run(watch, both, T0 + HOUR + 60, 2 * HOUR)
    assert when == HOUR and "ETH-USD" in message


def test_message_reaches_every_configured_channel(monkeypatch):
    monkeypatch.setenv("MW_NTFY_URL", "https://ntfy.example.test/topic")
    posts, dispatcher = [], Dispatcher(enabled=True)
    watch = PaperLoopWatch(
        dispatcher=dispatcher, ntfy_post=lambda *args: posts.append(args)
    )
    ((_, message),) = _run(watch, _pass(WITHHELD))
    assert posts[0][:2] == ("https://ntfy.example.test/topic", message)
    assert [event["message"] for event in dispatcher.events] == [message]


def test_a_failed_send_is_retried_without_logging_the_topic(monkeypatch, caplog):
    monkeypatch.setenv("MW_NTFY_URL", "https://ntfy.example.test/private-topic")

    def down(url, *_):
        raise RuntimeError(url)

    watch = PaperLoopWatch(dispatcher=Dispatcher(), ntfy_post=down)
    sent = _run(watch, _pass(WITHHELD), seconds=HOUR + 1800)
    assert [t for t, _ in sent] == [HOUR, HOUR + 900, HOUR + 1800]
    assert "private-topic" not in caplog.text


def test_dispatcher_accepts_the_event(monkeypatch):
    from alert_delivery import AlertDeliveryDispatcher

    monkeypatch.setenv("MW_ALERT_NOTIFY_ENABLED", "1")
    monkeypatch.setenv("MW_DISCORD_WEBHOOK_URL", "https://discord.example.test/hook")
    dispatcher, posted = AlertDeliveryDispatcher(), []
    monkeypatch.setattr(
        dispatcher, "_post_json", lambda url, payload: posted.append(payload["content"])
    )
    assert len(_run(PaperLoopWatch(dispatcher=dispatcher), _pass(WITHHELD))) == 1
    assert len(posted) == 1 and "BTC-USD sentiment withheld" in posted[0]


def test_tick_reports_the_mode_and_the_timer_feeds_the_watch(monkeypatch, tmp_path):
    monkeypatch.setenv("MW_PAPER_EXECUTION_DB", str(tmp_path / "paper.sqlite"))
    monkeypatch.setenv("COINBASE_PAPER_LOOP_ENABLED", "1")
    monkeypatch.delenv("COINBASE_PAPER_LOOP_MODE", raising=False)
    monkeypatch.delenv("COINBASE_PAPER_LOOP_OWNER_ID", raising=False)
    monkeypatch.setattr(backend_app, "_PAPER_LOOP_FEED", None)
    store.set_mode(-1, "autonomous")
    assert backend_app._paper_loop_tick()["mode"] == "autonomous"

    seen = []

    class Watch:
        def observe(self, outcome):
            seen.append(outcome)
            raise RuntimeError("a broken alert must not stop the timer")

    class Stop:
        waits = iter([False, False, True])

        def wait(self, _seconds):
            return next(self.waits)

    ticks = iter([{"mode": "autonomous"}, None])
    monkeypatch.setattr(backend_app, "_PAPER_LOOP_WATCH", Watch())
    monkeypatch.setattr(backend_app, "_PAPER_LOOP_TICK_LAST", None)
    monkeypatch.setattr(backend_app, "_paper_loop_tick", lambda: next(ticks))
    backend_app._paper_loop_ticker_run(Stop())
    assert seen == [{"mode": "autonomous"}, None]
