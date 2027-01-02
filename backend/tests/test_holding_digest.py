"""Correlated-dip digest: three coins slipping together send one message."""

import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import holding_digest as hd
import holdings_brief as hb
import holdings_watch as hw


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("MW_WATCH_SMALL_TELEGRAM", "1")
    for name in (
        "MW_WATCH_COOLDOWN_SECONDS",
        "MW_WATCH_MAX_MINOR_PER_DAY",
        "MW_WATCH_MAX_URGENT_PER_HOUR",
        "MW_WATCH_DIGEST_WINDOW_SECONDS",
        "MW_WATCH_DIGEST_MIN_COINS",
        "MW_WATCH_DIGEST_ENABLED",
        "MW_WATCH_STATE_HOLD_SECONDS",
        "MW_HOLDINGS_TELEGRAM_ENABLED",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MW_WATCH_PROXIMITY_MODE", "state")
    monkeypatch.setenv("SELL_LEVELS_MODE", "v1")
    monkeypatch.setenv("COINBASE_WS_ENABLED", "false")


@pytest.fixture
def store(tmp_path):
    return hb.HoldingsBriefStore(tmp_path / "digest.sqlite")


class Sender:
    """Telegram stand-in that records sends and in-place edits."""

    def __init__(self):
        self.sent, self.edits = [], []
        self.local = threading.local()
        self.next_id = 100

    def configured(self):
        return True

    def dispatch(self, text, topic, edit=None, markup=None, loud=False):
        self.local.receipt = None
        if edit:
            self.edits.append((edit[2], text))
            self.local.receipt = (edit[0], None, edit[2])
            return True, "sent"
        self.next_id += 1
        self.sent.append((topic, text))
        self.local.receipt = ("-100", None, self.next_id)
        return True, "sent"


def _event(symbol, kind="support_broken", value=2_000, **extra):
    price = 10.0
    event = dict(
        symbol=symbol,
        kind=kind,
        tier="large",
        price=price,
        value_usd=value,
        share_pct=12.0,
        stop=9.5,
        trim=12.0,
        stop_dist=5.0,
        trim_dist=20.0,
        support_low=10.1,
        support_high=10.4,
        atr_pct=1.0,
        move_15m=-2.0,
        severity=1.0,
        urgent=hw.is_urgent(kind, "large"),
        transition=True,
        lines=dict(near_stop=9.6, near_trim=11.8),
    )
    event.update(extra)
    return event


def _deliver(store, sender, events, now, market=None):
    return hw.deliver(events, store=store, sender=sender, now=now, market=market)


def test_third_coin_in_fifteen_minutes_opens_one_digest(store):
    sender = Sender()
    _deliver(store, sender, [_event("AMP")], 1000)
    _deliver(store, sender, [_event("SOL")], 1300)
    out = _deliver(store, sender, [_event("ADA")], 1600)
    assert [r["delivery"] for r in out] == ["DIGEST_BUNDLED", "sent"]
    assert len(sender.sent) == 3  # AMP, SOL alone, then the digest
    digest = sender.sent[-1][1]
    assert "PORTFOLIO DIP · 3 holdings in 15 min" in digest
    assert "Already sent on its own: AMP, SOL" in digest
    assert "ADA" in digest and sender.sent[-1][0] == "STOPS"


def test_later_dips_edit_the_digest_instead_of_pinging(store):
    sender = Sender()
    _deliver(store, sender, [_event(s) for s in ("AMP", "SOL", "ADA")], 1000)
    assert len(sender.sent) == 1  # same tick: digest only, nobody alone
    _deliver(store, sender, [_event("DOT")], 1400)
    _deliver(store, sender, [_event("LINK", kind="near_stop")], 1700)
    assert len(sender.sent) == 1
    assert len(sender.edits) == 2
    assert "5 holdings" in sender.edits[-1][1] and "LINK" in sender.edits[-1][1]
    assert hd.snapshot(store)["members"] == ["AMP", "SOL", "ADA", "DOT", "LINK"]


def test_stop_hit_still_goes_out_alone_and_joins_the_digest(store):
    sender = Sender()
    _deliver(store, sender, [_event(s) for s in ("AMP", "SOL", "ADA")], 1000)
    out = _deliver(store, sender, [_event("SOL", kind="stop_hit", severity=2.5)], 1100)
    assert out[0] == dict(symbol="SOL", kind="stop_hit", delivery="sent")
    assert "at or below its stop" in sender.sent[1][1]
    assert "stop hit" in sender.edits[-1][1]


def test_spread_out_dips_never_bundle(store):
    sender = Sender()
    for i, symbol in enumerate(("AMP", "SOL", "ADA", "DOT")):
        _deliver(store, sender, [_event(symbol)], 1000 + i * 1000)
    assert len(sender.sent) == 4
    assert not any("PORTFOLIO DIP" in text for _, text in sender.sent)


def test_digest_closes_after_a_quiet_window(store):
    sender = Sender()
    _deliver(store, sender, [_event(s) for s in ("AMP", "SOL", "ADA")], 1000)
    assert hd.snapshot(store)
    _deliver(store, sender, [_event("DOT")], 1000 + 901)
    assert hd.snapshot(store) is None
    assert "slipped below its support zone" in sender.sent[-1][1]


def test_upside_and_volume_alerts_are_never_bundled(store):
    sender = Sender()
    _deliver(store, sender, [_event(s) for s in ("AMP", "SOL", "ADA")], 1000)
    out = _deliver(store, sender, [_event("DOT", kind="near_trim")], 1100)
    assert out[0]["delivery"] == "sent"


def test_bundled_coin_keeps_its_cooldown(store):
    sender = Sender()
    _deliver(store, sender, [_event(s) for s in ("AMP", "SOL", "ADA")], 1000)
    # Digest window over, but AMP's support_broken cooldown (30 min) is not.
    out = _deliver(store, sender, [_event("AMP")], 1000 + 1000)
    assert out == []


def test_digest_can_be_switched_off(store, monkeypatch):
    monkeypatch.setenv("MW_WATCH_DIGEST_ENABLED", "0")
    sender = Sender()
    _deliver(store, sender, [_event(s) for s in ("AMP", "SOL", "ADA")], 1000)
    assert len(sender.sent) == 3


def test_digest_is_recorded_once_and_members_point_at_it(store):
    sender = Sender()
    _deliver(store, sender, [_event(s) for s in ("AMP", "SOL", "ADA")], 1000)
    _deliver(store, sender, [_event("DOT")], 1100)
    db = store._connect()
    try:
        rows = db.execute(
            "SELECT alert_id, severity_metric, sent_at_ms, edited_at_ms FROM unified_alerts "
            "WHERE event_type='DIP_DIGEST'"
        ).fetchall()
        assert len(rows) == 1 and rows[0][1] == 4.0 and rows[0][2] and rows[0][3]
        members = db.execute(
            "SELECT symbol, suppressed_reason FROM unified_alerts "
            "WHERE bundled_into_alert_id=? ORDER BY symbol",
            (rows[0][0],),
        ).fetchall()
    finally:
        db.close()
    assert [tuple(r) for r in members] == [
        ("ADA", "DIGEST_BUNDLED"),
        ("AMP", "DIGEST_BUNDLED"),
        ("DOT", "DIGEST_BUNDLED"),
        ("SOL", "DIGEST_BUNDLED"),
    ]


def _saved(store):
    return [(a["symbol"], a["kind"]) for a in reversed(store.recent_alerts(50))]


def test_a_warning_held_back_after_three_stop_hits_is_sent_and_saved(store):
    """It was held for a digest that never went out, and its refused record kept
    every later alert from being saved."""
    sender = Sender()
    for at, symbol in enumerate(("AMP", "SOL", "ADA")):
        _deliver(store, sender, [_event(symbol, "stop_hit")], 1000 + at)
    assert len(sender.sent) == 3
    _deliver(store, sender, [_event("AMP", "support_broken")], 1100)
    assert len(sender.sent) == 4 and "PORTFOLIO DIP" in sender.sent[-1][1]
    _deliver(store, sender, [_event("DOT", "stop_hit")], 9000)
    assert not store.pending_alerts
    assert _saved(store)[-2:] == [("AMP", "support_broken"), ("DOT", "stop_hit")]


def test_alerts_are_saved_even_when_their_digest_is_not(store, monkeypatch):
    def refuse(*_):
        raise OSError("no room")

    monkeypatch.setattr(hd, "_save", refuse)
    _deliver(store, Sender(), [_event(s) for s in ("AMP", "SOL", "ADA")], 1000)
    assert not store.pending_alerts and len(_saved(store)) == 3


# --- market read -------------------------------------------------------------


def test_market_wide_when_btc_is_falling():
    market = {"BTC": {"15m": -1.2, "1h": -2.0}, "ETH": {"15m": -1.5, "1h": -2.6}}
    assert hd.market_read(market, [dict(move_15m=-3.0)]).startswith("Market-wide")
    assert hd.market_line(market) == [
        "BTC -1.2% 15m · -2.0% 1h",
        "ETH -1.5% 15m · -2.6% 1h",
    ]


def test_coin_specific_when_btc_is_flat():
    market = {"BTC": {"15m": 0.1, "1h": -0.3}}
    assert hd.market_read(market, [dict(move_15m=-3.0)]) == (
        "BTC is flat: this is your coins, not the market."
    )


def test_no_btc_read_says_so():
    assert "unclear" in hd.market_read({"BTC": {"15m": None, "1h": None}}, [])


# --- end to end through the watcher ------------------------------------------


def _entry(symbol, quantity):
    return dict(
        symbol=symbol,
        available=True,
        stop_trigger=9.0,
        first_trim=13.0,
        support_low=10.0,
        support_high=10.3,
        atr_pct=1.0,
        quantity=quantity,
    )


@pytest.mark.parametrize(
    "total_usd, messages",
    [
        (100_000, 1),  # mid-sized holdings: the fourth is added by an edit
        (20_000, 2),  # large holdings: the fourth one's drop sends it again
    ],
)
def test_watcher_sell_off_sends_one_digest_with_btc_context(store, total_usd, messages):
    coins = ("AAA", "BBB", "CCC", "DDD")
    store.record(
        [_entry(s, 300) for s in coins],
        [],
        now=1,
        meta={"portfolio_total_usd": total_usd},
    )
    watcher = hw.HoldingsWatcher()
    sender = Sender()
    t = 1000.0
    btc = 100_000.0

    def run(seconds, prices, btc_move):
        nonlocal t, btc
        end = t + seconds
        while t < end:
            btc *= 1 + btc_move
            watcher.tick(
                store=store,
                sender=sender,
                prices={**prices, "BTC": btc, "ETH": btc / 30},
                prices_ts=t,
                now=t,
                volume_ratios={},
            )
            t += 8

    above = {s: 10.6 for s in coins}
    run(3700, above, 0)  # an hour of calm: first sight, BTC history
    broke = dict(above)
    for symbol in coins:  # one coin slips below support every two minutes
        broke[symbol] = 9.85
        run(120, broke, -0.0004)
    digests = [text for _, text in sender.sent if "PORTFOLIO DIP" in text]
    alone = [text for _, text in sender.sent if "PORTFOLIO DIP" not in text]
    assert len(digests) == messages
    assert "DDD" in (sender.edits[-1][1] if messages == 1 else digests[1])
    # Only the first two coins had messages of their own (a drop and a break).
    assert {text.split("<b>")[1].split()[0] for text in alone} == {"AAA", "BBB"}
    assert "Market-wide" in (sender.edits[-1][1] if sender.edits else digests[0])
    assert "BTC -" in digests[0]
    assert hd.snapshot(store)["members"] == list(coins)


def test_three_stop_hits_send_no_extra_digest(store):
    sender = Sender()
    for i, symbol in enumerate(("AMP", "SOL", "ADA")):
        _deliver(
            store, sender, [_event(symbol, kind="stop_hit", severity=2.5)], 1000 + i
        )
    assert len(sender.sent) == 3
    assert not any("PORTFOLIO DIP" in text for _, text in sender.sent)
    _deliver(store, sender, [_event("DOT")], 1100)  # now it replaces a message
    assert "4 holdings" in sender.sent[-1][1]
