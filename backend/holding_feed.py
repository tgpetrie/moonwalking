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
            product = s + "-USD"
            p, stamp = quotes.get(product, (None, 0))
            if not p or now - heartbeat > 60 or now - stamp > 60 or stamp < (ts or 0):
                p, stamp = prices.get(s), ts
            status, _ = statuses.get(product, (None, 0))
            result.append(dict(e, product_status=status, quote_ts=stamp))
            if p and stamp and 0 <= now - stamp <= 60:
                live[s] = p
    return result, live
