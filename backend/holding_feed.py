"""Background candle seeding and optional public Advanced Trade quotes."""

import json
import logging
import math
import os
import re
import threading
import time
import urllib.request
from datetime import datetime, timezone

from holding_levels import stats, mode

lock = threading.RLock()
products = set()
quotes, statuses, buckets, hourly = {}, {}, {}, {}
# A price older than this is not live.
MAX_QUOTE_AGE_S = 60
# A price can land while a request that started just before it is still running.
CLOCK_SLACK_S = 5
# symbol -> (price, ts, product): each coin's own newest price, whichever request
# got it, and the pair it is from.
spot = {}
# symbol -> ts: when Coinbase last answered without an open market for the coin.
no_market = {}
started = False
heartbeat = 0
reseed = threading.Event()
HEADERS = {"User-Agent": "Moonwalking-BHABIT/2.0", "Accept": "application/json"}
failures = {}
last_warning = {}


def warn(scope, exc):
    now = time.monotonic()
    with lock:
        failures[scope] = failures.get(scope, 0) + 1
        if now - last_warning.get(scope, -math.inf) < 300:
            return
        last_warning[scope] = now
    logging.warning(
        "Holdings %s failed (%s, HTTP %s), failures=%d",
        scope,
        type(exc).__name__,
        getattr(exc, "code", "-"),
        failures[scope],
    )


def health():
    with lock:
        return dict(failures)


def enabled():
    return os.getenv("COINBASE_WS_ENABLED", "").lower() in ("true", "1", "yes")


def seed(product, seconds, now):
    start = int(now // seconds - (36 if seconds == 300 else 50)) * seconds
    since = (
        datetime.fromtimestamp(start, timezone.utc).isoformat().replace("+00:00", "Z")
    )
    url = f"https://api.exchange.coinbase.com/products/{product}/candles?granularity={seconds}&start={since}&end={datetime.fromtimestamp(now,timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}"
    with urllib.request.urlopen(
        urllib.request.Request(url, headers=HEADERS), timeout=5
    ) as response:
        rows = [tuple(map(float, r)) for r in json.load(response)]
    with lock:
        if seconds == 3600:
            data = stats(rows, now)
            if not data:
                raise ValueError("Incomplete hourly backfill")
            hourly[product] = data
        else:
            # Only a successful REST response establishes coverage for empty buckets.
            history = dict.fromkeys(range(start, int(now // 300) * 300, 300), 0.0)
            history.update(
                {int(r[0] // 300) * 300: r[5] for r in rows if start <= r[0] <= now}
            )
            history.update(
                {
                    k: v
                    for k, v in buckets.get(product, {}).items()
                    if k >= now // 300 * 300
                }
            )
            buckets[product] = dict(sorted(history.items())[-37:])


def history(symbol, now):
    product = symbol + "-USD"
    with lock:
        data = hourly.get(product)
        end = int(now // 300) * 300
        try:
            values = [buckets[product][t] for t in range(end - 7200, end, 300)]
        except KeyError:
            return data, None
        return data, (sum(values[12:]), sum(values[:12]))


def receive(packet, now):
    global heartbeat
    with lock:
        for event in packet.get("events", []):
            if packet.get("channel") == "heartbeats":
                heartbeat = now
            for item in event.get("tickers", []):
                price = float(item["price"])
                if math.isfinite(price) and price > 0:
                    quotes[item["product_id"]] = (price, now)
            for item in event.get("products", []):
                if item.get("status"):
                    statuses[item["id"]] = (item["status"], now)
            for item in event.get("candles", []):
                product = item["product_id"]
                series = buckets.setdefault(product, {})
                series[int(item["start"]) // 300 * 300] = float(item["volume"])
                while len(series) > 37:
                    del series[min(series)]


def stream():
    global heartbeat
    import websocket
    from contextlib import closing

    while True:
        with lock:
            ids = sorted(products)
        if not ids:
            time.sleep(3)
            continue
        try:
            with closing(
                websocket.create_connection(
                    "wss://advanced-trade-ws.coinbase.com", timeout=10
                )
            ) as ws:
                for channel in ("heartbeats", "ticker", "candles", "status"):
                    ws.send(
                        json.dumps(
                            dict(type="subscribe", channel=channel, product_ids=ids)
                        )
                    )
                while ids == sorted(products):
                    packet = json.loads(ws.recv())
                    if packet.get("type") == "error":
                        raise ValueError("subscription rejected")
                    receive(packet, time.time())
        except Exception as exc:
            logging.warning("Holdings socket reconnect: %s", type(exc).__name__)
        finally:
            with lock:
                quotes.clear()
                statuses.clear()
                heartbeat = 0
            reseed.set()
        time.sleep(5)


def refresh():
    done = {}
    while True:
        if reseed.is_set():
            done.clear()
            reseed.clear()
        for product in sorted(products):
            for seconds in (3600, 300):
                now = time.time()
                key = product, seconds
                if done.get(key) == int(now // seconds):
                    continue
                try:
                    seed(product, seconds, now)
                    done[key] = int(now // seconds)
                except Exception as exc:
                    warn(f"candle backfill {seconds}s", exc)
                time.sleep(0.2)
        time.sleep(10)


def halted(product):
    """Coinbase's status feed says that this one pair is not trading."""
    return statuses.get(product, (None, 0))[0] not in (None, "", "online")


def remember(prices, ts, pairs=None):
    """Keep each coin's newest price, so a round that is late or misses a coin
    costs that coin nothing until its own price is a minute old. ``pairs`` says
    which pair each price is from; without it, the coin's USD pair."""
    latest = time.time() + CLOCK_SLACK_S
    with lock:
        for symbol, price in prices.items():
            kept = spot.get(symbol, (None, 0, None))[1]
            # An answer never replaces a newer price, however late it comes. A
            # price from ahead of the clock was kept before the clock was set back.
            if price and (kept <= ts or kept > latest):
                product = (pairs or {}).get(symbol, symbol + "-USD")
                spot[symbol] = (price, ts, product)
                no_market.pop(symbol, None)


def without_market(symbols, ts):
    """Coinbase answered, and none of these has an open USD or USDC pair."""
    with lock:
        no_market.update(dict.fromkeys(symbols, ts))


def newest(symbol, prices, ts, now):
    """``(price, ts, product)`` of one coin's newest quote: socket, shared round or
    its own, and the pair it is from. The price and its time are None for a coin
    that none of them has priced."""
    usd = symbol + "-USD"
    found = [(prices.get(symbol), ts or 0, usd), spot.get(symbol, (None, 0, usd))]
    if now - heartbeat <= MAX_QUOTE_AGE_S:
        found.insert(0, (*quotes.get(usd, (None, 0)), usd))
    price, stamp, product = max(
        (q for q in found if q[0] and q[1] - now <= CLOCK_SLACK_S),
        key=lambda q: q[1],
        default=(None, None, usd),
    )
    return price, min(stamp, now) if stamp else stamp, product


def behind(symbols, prices, ts, now, seconds):
    """The coins whose newest price is over ``seconds`` old. One that Coinbase
    says has no open market is asked about once a minute."""
    late = []
    with lock:
        for symbol in symbols:
            price, stamp, _ = newest(symbol, prices, ts, now)
            if price and now - stamp <= seconds:
                continue
            if not 0 <= now - no_market.get(symbol, -math.inf) < MAX_QUOTE_AGE_S:
                late.append(symbol)
    return late


def merge(entries, prices, ts, now, start=False):
    global products, started
    result = []
    live = {}
    with lock:
        if start and (
            enabled() or mode() != "v1" or os.getenv("VOLUME_FEED_MODE") == "v2"
        ):
            products = {
                e["symbol"] + "-USD"
                for e in entries
                if re.fullmatch("[A-Z0-9]{1,20}", e["symbol"])
            }
            if os.getenv("KRAKEN_WS_ENABLED", "").lower() in ("true", "1"):
                products.update(("USDC-USD", "USDT-USD"))
            if not started:
                started = True
                threading.Thread(target=refresh, daemon=True).start()
                if enabled():
                    threading.Thread(target=stream, daemon=True).start()
        for e in entries:
            s = e["symbol"]
            p, stamp, product = newest(s, prices, ts, now)
            current = p and stamp and 0 <= now - stamp <= MAX_QUOTE_AGE_S
            # A halt is one pair's: a coin whose live price is from its USDC pair
            # still trades. Without a live price, the USD pair speaks for the coin.
            status, _ = statuses.get(product if current else s + "-USD", (None, 0))
            result.append(
                dict(e, product_status=status, quote_ts=stamp, no_market=s in no_market)
            )
            if current:
                live[s] = p
    return result, live
