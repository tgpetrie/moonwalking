"""Optional background sources. Never infer confirmation from price action."""

import json
import logging
import os
import re
import threading
import time
from contextlib import closing
from urllib.request import Request, urlopen

import holding_feed as feed
from context_enrichment import publish

started = set()
seen = {}


def covered(now):
    return now - seen.get("sec", 0) < 120 and any(
        now - seen.get(s, 0) < 60 for s in ("alpaca", "tree", "bwe")
    )


guard = threading.Lock()


def headline(store, sender, item, source):
    title = item.get("headline") or item.get("title") or item.get("body")
    url = item.get("url") or item.get("link")
    if not title or not url:
        return
    categories = {
        "EXPLOIT": r"exploit|breach|hack",
        "FOMC": r"FOMC|federal reserve",
        "SEC_ETF": r"ETF|SEC filing",
        "TARIFF_EO": r"tariff|executive order",
        "MACRO": r"nonfarm|payroll|inflation|\bCPI\b",
    }
    category = next(
        (k for k, v in categories.items() if re.search(v, title, re.I)), None
    )
    if category:
        symbols = [
            p[:-4]
            for p in sorted(feed.products)
            if re.search(r"\b" + p[:-4] + r"\b", title, re.I)
        ]
        publish(
            store,
            sender,
            category,
            title,
            symbols,
            [url],
            time.time(),
            45,
            verified=source == "sec",
        )


def depeg(store, sender, records, tracker, now):
    for row in records:
        symbol = row["symbol"].split("/")[0]
        if symbol not in ("USDC", "USDT"):
            continue
        with feed.lock:
            price, stamp = feed.quotes.get(symbol + "-USD", (None, 0))
        bid, ask = float(row["bid"]), float(row["ask"])
        if (
            not price
            or now - stamp > 10
            or not (price <= 0.995 and ask <= 0.995 or price >= 1.005 and bid >= 1.005)
        ):
            tracker.pop(symbol, None)
            continue
        start, last, side = tracker.get(symbol, (now, now, price > 1))
        if now - last > 10 or side != (price > 1):
            start = now
        tracker[symbol] = start, now, price > 1
        if now - start >= 60 and start > 0:
            urls = [
                f"https://www.coinbase.com/advanced-trade/spot/{symbol}-USD#observed-{int(start)}",
                f"https://pro.kraken.com/app/trade/{symbol.lower()}-usd",
            ]
            publish(
                store,
                sender,
                "DEPEG",
                symbol + " off peg on two venues",
                [symbol],
                urls,
                now=now,
                score=85,
                corroborated=True,
            )
            tracker[symbol] = -1, now, price > 1


def listen(store, sender, source, url):
    import websocket

    tracker = {}
    with closing(websocket.create_connection(url, timeout=65)) as ws:
        if source == "tree":
            ws.send("login " + os.environ["TREE_NEWS_WS_KEY"])
        elif source == "alpaca":
            ws.send(
                json.dumps(
                    dict(
                        action="auth",
                        key=os.environ["ALPACA_API_KEY"],
                        secret=os.environ["ALPACA_API_SECRET"],
                    )
                )
            )
        elif source == "kraken":
            ws.send(
                json.dumps(
                    dict(
                        method="subscribe",
                        params=dict(
                            channel="ticker",
                            symbol=["USDC/USD", "USDT/USD"],
                            event_trigger="bbo",
                        ),
                    )
                )
            )
        while True:
            msg = ws.recv()
            if msg == "pong":
                continue
            data = json.loads(msg)
            seen[source] = time.time()
            for item in data if isinstance(data, list) else [data]:
                if not isinstance(item, dict):
                    continue
                if source == "kraken":
                    if item.get("channel") == "ticker":
                        depeg(store, sender, item["data"], tracker, time.time())
                elif source == "alpaca" and item.get("msg") == "authenticated":
                    ws.send(json.dumps(dict(action="subscribe", news=["*"])))
                else:
                    headline(store, sender, item, source)


def worker(store, sender, source, url):
    while True:
        try:
            if source == "sec":
                from defusedxml.ElementTree import fromstring

                request = Request(
                    url, headers={"User-Agent": os.environ["SEC_USER_AGENT"]}
                )
                with urlopen(request, timeout=10) as response:
                    root = fromstring(response.read(2000000))
                seen[source] = time.time()
                for entry in root.findall("{*}entry"):
                    headline(
                        store,
                        sender,
                        dict(
                            title=entry.findtext("{*}title"),
                            url=entry.find("{*}link").get("href"),
                        ),
                        source,
                    )
            else:
                listen(store, sender, source, url)
        except Exception as exc:
            logging.warning(
                "Market source %s unavailable (%s)", source, type(exc).__name__
            )
        time.sleep(60 if source == "sec" else 10)


def start(store, sender):
    sources = dict(
        sec=(
            os.getenv("SEC_USER_AGENT"),
            "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&output=atom",
        ),
        tree=(os.getenv("TREE_NEWS_WS_KEY"), "wss://tree.news/ws"),
        bwe=(
            os.getenv("BWENEWS_WS_ENABLED", "").lower() in ("true", "1"),
            "wss://bwenews-api.bwe-ws.com/ws",
        ),
        alpaca=(
            os.getenv("ALPACA_API_KEY") and os.getenv("ALPACA_API_SECRET"),
            "wss://stream.data.alpaca.markets/v1beta1/news",
        ),
        kraken=(
            feed.enabled()
            and os.getenv("KRAKEN_WS_ENABLED", "").lower() in ("true", "1"),
            "wss://ws.kraken.com/v2",
        ),
    )
    with guard:
        for source, (on, url) in sources.items():
            if on and source not in started:
                started.add(source)
                threading.Thread(
                    target=worker, args=(store, sender, source, url), daemon=True
                ).start()
