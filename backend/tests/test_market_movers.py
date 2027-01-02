import threading
import time

import pytest

import app as backend_app
import holdings_brief
import market_movers as mm

NOW = 1_800_000_000.0
POLL = 150


def product(pair, pct=0.0, *, price=1.0, volume=5_000_000, **extra):
    base, quote = pair.rsplit("-", 1)
    return {
        "product_id": pair,
        "base_currency_id": base,
        "quote_currency_id": quote,
        "price": str(price),
        "price_percentage_change_24h": str(pct),
        "approximate_quote_24h_volume": str(volume),
        "status": "online",
        **extra,
    }


class Sender:
    topic = "MOVERS"

    def __init__(self, results=()):
        self.sent = []
        self.results = list(results)
        self.on = True

    def configured(self):
        return self.on

    def dispatch(self, text, topic, markup=None):
        self.sent.append((text, topic, markup))
        return self.results.pop(0) if self.results else (True, "sent")


@pytest.fixture
def store(tmp_path):
    return mm.MoverStore(tmp_path / "movers.sqlite")


@pytest.fixture
def scan(store, monkeypatch):
    monkeypatch.delenv("MW_MOVER_MIN_VOLUME_USD", raising=False)
    scanner, sender = mm.MoverScanner(store), Sender()

    def run(*products, at=NOW, held=(), watched=()):
        return scanner.tick(
            fetch=lambda: list(products),
            sender=sender,
            holdings=lambda: (None if held is None else set(held), set(watched)),
            now=at,
        )

    run.sender, run.scanner = sender, scanner
    return run


# ---------------------------------------------------- tradability and volume


@pytest.mark.parametrize("flag", mm.BLOCKING_FLAGS)
def test_untradable_pairs_never_alert(scan, flag):
    result = scan(product("META-USD", 58, **{flag: True}), product("BTC-USD"))
    assert result["alerts"] == [] and scan.sender.sent == []


@pytest.mark.parametrize(
    "row",
    [
        product("META-USD", 58, status="delisted"),
        product("META-EUR", 58),
        product("META-BTC", 58),
        product("USDT-USD", 58),
        product("EURC-USDC", 58),
        product("USD1-USD", 58),
        product("GBP-USD", 58),
        product("META-USD", 58, price="0"),
        product("META-USD", 58, price="nan"),
        product("META-USD", ""),
        {},
        None,
    ],
)
def test_other_quotes_stables_fiat_and_broken_rows_are_ignored(scan, row):
    assert scan(row, product("BTC-USD"))["alerts"] == []


def test_a_healthy_usdc_pair_survives_a_halted_usd_pair(scan):
    scan(
        product("META-USD", 58, trading_disabled=True),
        product("META-USDC", 58),
    )
    assert "META " in scan.sender.sent[0][0]


def test_volume_floor_defaults_to_one_million_and_is_configurable(scan, monkeypatch):
    assert scan(product("AAA-USD", 58, volume=999_999))["alerts"] == []
    assert len(scan(product("BBB-USD", 58, volume=1_000_000))["alerts"]) == 1
    monkeypatch.setenv("MW_MOVER_MIN_VOLUME_USD", "200000")
    # A coin that ran while thin still alerts once it clears the floor.
    assert len(scan(product("AAA-USD", 58, volume=217_000))["alerts"]) == 1


def test_volume_falls_back_to_base_volume_times_price(scan):
    thin = product("AAA-USD", 58, price=2, volume=None, volume_24h="400000")
    thick = product("BBB-USD", 58, price=2, volume=None, volume_24h="600000")
    assert [a["symbol"] for a in scan(thin, thick)["alerts"]] == ["BBB"]


def test_usd_and_usdc_books_alert_once_as_usd(scan):
    result = scan(product("META-USDC", 58), product("META-USD", 58))
    assert len(result["alerts"]) == 1
    assert "META " in scan.sender.sent[0][0]
    assert "META-USDC" not in scan.sender.sent[0][0]


def test_the_pair_with_volume_wins_when_usd_is_thin():
    coins = mm.tradable_coins(
        [product("X-USD", volume=10), product("X-USDC", volume=2e6)], 1e6
    )
    assert coins["X"]["pair"] == "X-USDC"


# ------------------------------------------------------------- 24h breakouts


def test_unheld_meta_breakout_fires_once(scan):
    meta = product("META-USD", 58.25, price=2.839, volume=1_330_000)
    first = scan(meta)
    assert first["alerts"] == [
        {
            "symbol": "META",
            "kind": "breakout",
            "tier": 50,
            "tag": "Unheld Opportunity",
            "delivery": "sent",
        }
    ]
    # Still up all day: past the 12 h cooldown too, never a repeat.
    for step in range(1, int(23.9 * 3600 / POLL)):
        assert scan(meta, at=NOW + step * POLL)["alerts"] == []
    text, topic, markup = scan.sender.sent[0]
    assert len(scan.sender.sent) == 1 and topic == "MOVERS"
    assert "META +58.2% today" in text and len(text.splitlines()) == 2
    assert "$2.84 now · $1.3M traded" in text
    link = "https://bhabit.net/app/portfolio?focus=META"
    assert f'href="{link}"' in text
    assert markup["inline_keyboard"][0][0]["url"] == link


def test_each_higher_tier_alerts_once_and_a_fall_stays_quiet(scan):
    path = [29.9, 30, 45, 50, 49, 31, 55, 80, 119, 120, 300, 60, 130]
    fired = []
    for i, pct in enumerate(path):
        fired += [a["tier"] for a in scan(product("A-USD", pct), at=NOW + i)["alerts"]]
    assert fired == [30, 50, 80, 120]


def test_a_second_run_alerts_only_after_the_cooldown(scan):
    def tiers(pct, hours):
        result = scan(product("A-USD", pct), at=NOW + hours * 3600)
        return [a["tier"] for a in result["alerts"]]

    assert tiers(55, 0) == [50]
    assert tiers(10, 6) == []
    assert tiers(55, 11.9) == []  # inside 12 h: same tier, quiet
    assert tiers(10, 12.1) == []  # memory steps down with the coin
    assert tiers(35, 13) == [30]


def test_a_run_that_repeats_a_day_later_is_new(scan):
    assert len(scan(product("A-USD", 55))["alerts"]) == 1
    assert len(scan(product("A-USD", 55), at=NOW + 24 * 3600)["alerts"]) == 1


def test_tier_memory_steps_down_while_volume_is_thin(scan):
    scan(product("A-USD", 55))
    scan(product("A-USD", 5, volume=10), at=NOW + 13 * 3600)
    result = scan(product("A-USD", 31), at=NOW + 14 * 3600)
    assert [a["tier"] for a in result["alerts"]] == [30]


# --------------------------------------------------------------- 1h bursts


def test_exactly_fifteen_percent_in_an_hour_fires_once(scan):
    scan(product("A-USD", 1, price=100))
    result = scan(product("A-USD", 16, price=115), at=NOW + 3600)
    assert [a["kind"] for a in result["alerts"]] == ["burst"]
    assert "+15.0% in 1 hour" in scan.sender.sent[0][0]
    later = scan(product("A-USD", 20, price=119), at=NOW + 3600 + POLL)
    assert later["alerts"] == []


def test_under_fifteen_percent_stays_quiet(scan):
    scan(product("A-USD", 1, price=100))
    assert scan(product("A-USD", 15, price=114.9), at=NOW + 3600)["alerts"] == []


def test_a_burst_with_little_history_shows_its_real_window(scan):
    scan(product("A-USD", 1, price=100))
    scan(product("A-USD", 20, price=120), at=NOW + 1200)
    assert "+20.0% in 20 min" in scan.sender.sent[0][0]


def test_the_hour_uses_the_price_an_hour_ago_not_an_older_one(scan):
    scan(product("A-USD", 1, price=100))
    scan(product("A-USD", 14, price=114), at=NOW + 600)
    result = scan(product("A-USD", 20, price=120), at=NOW + 4200)
    assert result["alerts"] == []  # +5% on the hour, +20% on 70 minutes


def test_a_gap_in_polling_never_stretches_the_hour(scan):
    scan(product("A-USD", 1, price=100))
    assert scan(product("A-USD", 20, price=120), at=NOW + 3 * 3600)["alerts"] == []


def test_burst_then_breakout_alerts_but_breakout_mutes_the_burst(scan):
    scan(product("A-USD", 1, price=100), product("B-USD", 1, price=100))
    first = scan(
        product("A-USD", 18, price=118), product("B-USD", 31, price=110), at=NOW + 3600
    )
    assert {(a["symbol"], a["kind"]) for a in first["alerts"]} == {
        ("A", "burst"),
        ("B", "breakout"),
    }
    second = scan(
        product("A-USD", 32, price=131),
        product("B-USD", 40, price=118),
        at=NOW + 3600 + POLL,
    )
    assert [(a["symbol"], a["tier"]) for a in second["alerts"]] == [("A", 30)]


def test_one_message_when_both_lines_are_crossed_together(scan):
    scan(product("A-USD", 1, price=100))
    result = scan(product("A-USD", 58, price=158), at=NOW + 3600)
    assert [(a["kind"], a["tier"]) for a in result["alerts"]] == [("breakout", 50)]


# ------------------------------------------------------ tags, state, failures


def test_tags(scan):
    rows = [product(f"{s}-USD", 58) for s in ("HELD", "BOTH", "WATCH", "NEW")]
    result = scan(*rows, held={"HELD", "BOTH"}, watched={"BOTH", "WATCH"})
    assert {a["symbol"]: a["tag"] for a in result["alerts"]} == {
        "HELD": "In Portfolio",
        "BOTH": "In Portfolio",
        "WATCH": "On Watchlist",
        "NEW": "Unheld Opportunity",
    }


def test_unknown_holdings_are_not_called_unheld(scan):
    assert (
        scan(product("A-USD", 58), held=None)["alerts"][0]["tag"]
        == "Holdings not checked"
    )


def test_restart_keeps_tiers_and_price_history(scan, store):
    scan(product("A-USD", 58), product("B-USD", 1, price=100))
    sender = Sender()
    result = mm.MoverScanner(store).tick(
        fetch=lambda: [product("A-USD", 58), product("B-USD", 17, price=117)],
        sender=sender,
        holdings=lambda: (set(), set()),
        now=NOW + 3600,
    )
    assert [(a["symbol"], a["kind"]) for a in result["alerts"]] == [("B", "burst")]


def test_storage_failure_does_not_repeat_or_block_alerts(scan, store, monkeypatch):
    def broken():
        raise OSError("disk full")

    monkeypatch.setattr(store, "_connect", broken)
    assert len(scan(product("A-USD", 58))["alerts"]) == 1
    assert scan(product("A-USD", 58), at=NOW + POLL)["alerts"] == []


def test_coinbase_outage_fails_open(scan):
    def down():
        raise TimeoutError

    result = scan.scanner.tick(
        fetch=down, sender=scan.sender, holdings=lambda: (set(), set()), now=NOW
    )
    assert result == {"skipped": "coinbase_unavailable"}
    assert scan() == {"skipped": "coinbase_unavailable"}
    assert len(scan(product("A-USD", 58), at=NOW + POLL)["alerts"]) == 1


def test_rejected_send_retries_until_delivered(scan):
    scan.sender.results = [(False, "http500")] * 5
    for i in range(7):
        scan(product("A-USD", 58), at=NOW + i * POLL)
    assert len(scan.sender.sent) == 6


def test_send_timeouts_stop_after_three_tries(scan):
    scan.sender.results = [(False, "network:TimeoutError")] * 9
    for i in range(7):
        scan(product("A-USD", 58), at=NOW + i * POLL)
    assert len(scan.sender.sent) == mm.MAX_NETWORK_ATTEMPTS


def test_nothing_is_used_up_while_telegram_is_off(scan):
    scan.sender.on = False
    assert scan(product("A-USD", 58))["skipped"] == "telegram_not_configured"
    scan.sender.on = True
    assert len(scan(product("A-USD", 58), at=NOW + POLL)["alerts"]) == 1


def test_old_prices_are_dropped(scan, store):
    for i in range(60):
        scan(product("A-USD", 1), at=NOW + i * POLL)
    prices, _ = store.load(0)
    keep = mm.HOUR + mm.REFERENCE_SLACK_SECONDS
    assert len(prices) == len(scan.scanner.prices) == keep // POLL + 1


# --------------------------------------------------------------- app wiring


@pytest.fixture
def wired(monkeypatch, tmp_path, store):
    brief = holdings_brief.HoldingsBriefStore(tmp_path / "brief.sqlite")
    monkeypatch.setattr(holdings_brief, "get_store", lambda: brief)
    monkeypatch.setattr(mm, "scanner", mm.MoverScanner(store))
    monkeypatch.setattr(mm, "mover_sender", Sender())
    monkeypatch.setattr(mm, "volumes", mm.DollarVolumes())
    monkeypatch.setattr(backend_app, "_owner_watchlist_symbols", lambda: {"WATCH"})
    return brief


def test_app_tick_makes_one_request_and_tags_from_the_brief(wired, monkeypatch):
    calls = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "products": [
                    product("META-USD", 58),
                    product("SOL-USD", 58),
                    product("WATCH-USD", 58),
                ]
            }

    class Http:
        def get(self, url, params, timeout):
            calls.append((url, params["product_type"]))
            return Response()

    monkeypatch.setattr(backend_app, "_coinbase_http", Http)
    wired.record([{"symbol": "SOL", "available": True}], [], now=int(NOW))
    result = backend_app._market_movers_tick(NOW)
    assert {a["symbol"]: a["tag"] for a in result["alerts"]} == {
        "META": "Unheld Opportunity",
        "SOL": "In Portfolio",
        "WATCH": "On Watchlist",
    }
    assert calls == [
        ("https://api.coinbase.com/api/v3/brokerage/market/products", "SPOT")
    ]
    # The same answer tells the signal engine how much each coin trades.
    assert mm.volumes.by_symbol(time.time()) == dict.fromkeys(
        ("META", "SOL", "WATCH"), 5_000_000
    )


def test_app_tick_never_raises(wired, monkeypatch):
    monkeypatch.setattr(
        mm.scanner, "tick", lambda **_: (_ for _ in ()).throw(RuntimeError())
    )
    assert backend_app._market_movers_tick(NOW) == {"error": "RuntimeError"}


def test_loop_scans_on_the_configured_interval(monkeypatch):
    waits, ticks = [], []

    class Stop:
        def wait(self, seconds):
            waits.append(seconds)
            return False

        def is_set(self):
            return len(ticks) >= 2

    monkeypatch.delenv("MW_MOVER_INTERVAL_SECONDS", raising=False)
    monkeypatch.setattr(backend_app, "_market_movers_tick", lambda: ticks.append(1))
    backend_app._market_movers_loop(Stop())
    assert waits == [120, 150, 150]


# ------------------------------------- 24-hour volume, for the signal engine


def test_the_last_list_says_how_much_each_coin_trades():
    volumes = mm.DollarVolumes()
    volumes.remember(
        [
            product("AAA-USD", volume=4_000_000),
            product("BBB-USDC", volume=12_000),  # a thin coin is known to be thin
            product("CCC-USD", volume=9_000_000, trading_disabled=True),
        ],
        NOW,
    )
    assert volumes.by_symbol(NOW + 60) == {"AAA": 4_000_000, "BBB": 12_000}
    assert volumes.age(NOW + 60) == 60


@pytest.mark.parametrize("floor", ["0", "200000"])
def test_a_coin_without_a_reported_volume_stays_unknown(monkeypatch, floor):
    """Unknown may never notify, so it must not turn into a zero that meets a zero floor."""
    monkeypatch.setenv("MW_MOVER_MIN_VOLUME_USD", floor)
    silent = {"approximate_quote_24h_volume": None}
    volumes = mm.DollarVolumes()
    volumes.remember(
        [
            product("AAA-USD", **silent),
            product("BBB-USD", volume=0),
            product("CCC-USD", price=2.0, **silent, volume_24h="500000"),
            product("DDD-USD", **silent),
            product("DDD-USDC", volume=7_000),
        ],
        NOW,
    )
    assert volumes.by_symbol(NOW) == {"BBB": 0, "CCC": 1_000_000, "DDD": 7_000}


def test_a_coins_volume_is_unknown_without_a_recent_list():
    volumes = mm.DollarVolumes()
    assert volumes.age(NOW) is None
    assert volumes.by_symbol(NOW) == {}

    volumes.remember([product("AAA-USD")], NOW)
    assert volumes.by_symbol(NOW + 3600) == {"AAA": 5_000_000}
    assert volumes.by_symbol(NOW + 3601) == {}

    # An empty answer says nothing, so it neither clears nor renews the list.
    volumes.remember([], NOW + 60)
    assert volumes.by_symbol(NOW + 60) == {"AAA": 5_000_000}
    assert volumes.age(NOW + 60) == 60


@pytest.fixture
def coinbase(monkeypatch):
    """Coinbase's product list, counting how often it is asked for."""

    class Coinbase:
        asked = 0
        down = False

        def get(self, url, params, timeout):
            self.asked += 1
            if self.down:
                raise OSError("no network")
            return self

        def raise_for_status(self):
            pass

        def json(self):
            return {"products": [product("AAA-USD"), product("BBB-USD")]}

    fake = Coinbase()
    monkeypatch.setattr(mm, "volumes", mm.DollarVolumes())
    monkeypatch.setattr(backend_app, "_coinbase_http", lambda: fake)
    return fake


def test_one_request_covers_every_coin_and_only_when_nobody_else_asked(coinbase):
    now = time.time()
    assert backend_app._spot_volume_tick(now) is True
    assert mm.volumes.by_symbol(now) == {"AAA": 5_000_000, "BBB": 5_000_000}

    backend_app._fetch_spot_products()  # the mover scan reads the same list
    assert backend_app._spot_volume_tick(now + 200) is False
    assert coinbase.asked == 2

    assert backend_app._spot_volume_tick(now + 400) is True
    assert coinbase.asked == 3


def test_a_failed_read_keeps_the_last_volumes(coinbase):
    now = time.time()
    backend_app._spot_volume_tick(now)
    coinbase.down = True
    assert backend_app._spot_volume_tick(now + 400) is False
    assert mm.volumes.by_symbol(now + 400) == {"AAA": 5_000_000, "BBB": 5_000_000}


def test_the_volume_loop_reads_at_once_and_then_checks_every_minute(monkeypatch):
    done = []

    class Stop:
        def wait(self, seconds):
            done.append(seconds)

        def is_set(self):
            return len(done) >= 4

    monkeypatch.setattr(backend_app, "_spot_volume_tick", lambda: done.append("read"))
    backend_app._spot_volume_loop(Stop())
    assert done == ["read", 60, "read", 60]


@pytest.mark.parametrize("switch, started", [(None, True), ("1", True), ("0", False)])
def test_scanner_starts_with_the_holdings_alerts(monkeypatch, switch, started):
    names = []

    class Thread:
        def __init__(self, target=None, args=(), name="", daemon=None):
            self.name = name

        def start(self):
            names.append(self.name)

        def is_alive(self):
            return False

    monkeypatch.setenv("COINBASE_PORTFOLIO_OWNER_EMAIL", "owner@example.com")
    monkeypatch.delenv("MW_HOLDINGS_BRIEF_ENABLED", raising=False)
    if switch is None:
        monkeypatch.delenv("MW_MARKET_MOVERS_ENABLED", raising=False)
    else:
        monkeypatch.setenv("MW_MARKET_MOVERS_ENABLED", switch)
    monkeypatch.setattr(backend_app, "_HOLDINGS_BRIEF_THREAD", None)
    monkeypatch.setattr(backend_app, "_HOLDINGS_BRIEF_STOP", threading.Event())
    monkeypatch.setattr(backend_app.threading, "Thread", Thread)
    backend_app._maybe_start_holdings_brief()
    assert ("mw-market-movers" in names) is started
    assert "mw-holdings-brief" in names
