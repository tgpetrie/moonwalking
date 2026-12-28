"""Resting stops that follow their coin up.

A stop on Coinbase stays where it was put. This moves one up once its coin has
closed an hour higher than before, so it keeps the distance to that high the owner
picked. A price that does not last until the hour closes moves nothing, and no
stop ever moves down. When price has dropped back to where the stop would go
before it could move, the distance counts from the current price instead.

A move changes the order that rests there (``coinbase_orders.raise_stop``). It
cannot cancel it, place another one, or change how much it sells. When Coinbase
refuses, the old stop stays and the owner is told.

The owner switches this on for each stop, as one of two things that never turn
into each other:

* live: the stop moves on Coinbase;
* practice: nothing is sent, and the page shows where the stop would be. That is
  all there is while live orders are off.

The stops that follow are kept in the holdings database, so a restart goes on
where it was. One thread wakes every minute and handles each closed hour once.
"""

from __future__ import annotations

from contextlib import closing
from dataclasses import asdict, dataclass, fields
from decimal import Decimal
import html
import json
import logging
import os
import time
from typing import Any, Callable

from flask import Blueprint

try:
    import coinbase_orders as orders
    import holding_defense
    import holdings_brief
    import portfolio_mode as portfolio
    from telegram_delivery import TelegramSender
    from watchlist import get_user
except ImportError:  # package-style imports used by pytest from the repo root
    from backend import coinbase_orders as orders
    from backend import holding_defense, holdings_brief
    from backend import portfolio_mode as portfolio
    from backend.telegram_delivery import TelegramSender
    from backend.watchlist import get_user


moving_bp = Blueprint("moving_stops", __name__)
log = logging.getLogger(__name__)

HOUR = 3600
WAKE_SECONDS = 60
# Coinbase finishes a candle a moment after its hour.
SETTLE_SECONDS = 30
# An hour without a trade has no candle. Past this, stop waiting for it.
NO_TRADE_SECONDS = 300
RETRY_SECONDS = 300
# Smaller rises are saved up: every move is a change to a real order, and Coinbase
# allows only so many of them. As a share of the distance: a stop 5% under its high
# moves for every 1% it can go up.
MOVE_SHARE = Decimal("0.2")
MAX_STRIKES = 3
# When nothing has worked for this long, whatever the reason, the owner has to know.
LOST_SECONDS = 24 * HOUR
KEEP_SECONDS = 30 * 24 * HOUR
LOG_LENGTH = 20

# The order rests no longer.
ENDED = frozenset({"stop_sold", "stop_cancelled", "stop_reached"})
# Nothing goes on until the owner looks at it.
STUCK = orders.FATAL | {"stop_changed", "stop_not_movable"}
# Coinbase said no, or nothing clear. This many in a row are too many.
REFUSED = frozenset({"move_refused", "coinbase_rejected"})
UNCLEAR = frozenset({orders.UNKNOWN_OUTCOME, "move_unconfirmed"})
# Nothing is wrong: the stop is where it should be for now.
FINE = frozenset({"price_too_near", "stop_high_enough"})

# One switch for the whole thing and its message.
SWITCH = "MW_MOVING_STOPS_ENABLED"
sender = TelegramSender(enabled_env=SWITCH, topic="STOPS", loud=True)

SCHEMA = """
CREATE TABLE IF NOT EXISTS moving_stops (
    order_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    state TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 0,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS moving_stop_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    data TEXT NOT NULL
);
"""


_READY: set[Any] = set()  # databases that have these tables


def enabled() -> bool:
    return os.environ.get(SWITCH, "1") == "1"


# --- hooks the app provides -------------------------------------------------
# app.py owns the public candle requests and their pace. This gets a symbol and
# returns its latest hourly candles [ts, low, high, open, close, volume] in any
# order, or None when Coinbase did not answer.

_candles: Callable[[str], list | None] | None = None


def configure(*, candles) -> None:
    global _candles
    _candles = candles


# --- what is kept -----------------------------------------------------------


@dataclass
class Follow:
    order_id: str
    user_id: int
    symbol: str
    product_id: str
    live: bool
    size: Decimal
    # What Coinbase last showed.
    stop: Decimal
    stop_limit: Decimal
    # How far under ``high`` the stop belongs, as a share of it.
    gap: Decimal
    # The highest hourly close since the start, or the price at the start.
    high: Decimal
    # When the next hour to look at begins.
    next_hour: int
    started_ts: int
    # When Coinbase last showed the stop as expected.
    seen_ts: int
    # Live: sent, not confirmed yet. Practice: where the stop would be now.
    new_stop: Decimal | None = None
    new_limit: Decimal | None = None
    state: str = "on"  # or paused, or ended
    code: str | None = None
    note: str | None = None
    retry_ts: int = 0
    strikes: int = 0
    # Since when every look has come to nothing. 0 while they work.
    failed_ts: int = 0
    # The owner has the message that this one no longer moves.
    told: bool = True
    # Coinbase has said whether it would move this order at all.
    asked: bool = False
    # Coinbase has shown our last move itself, so any other stop is not ours.
    exact: bool = True
    moves: int = 0
    moved_ts: int | None = None
    version: int = 0

    @property
    def resting(self) -> orders.Terms:
        return orders.Terms(self.size, self.stop, self.stop_limit)

    @property
    def wanted(self) -> orders.Terms | None:
        if self.new_stop is None:
            return None
        return orders.Terms(self.size, self.new_stop, self.new_limit)

    @property
    def known(self) -> list[orders.Terms]:
        """Every form the order on Coinbase can have by this server's doing."""
        return [self.resting, *([self.wanted] if self.live and self.wanted else [])]

    @property
    def level(self) -> orders.Terms:
        """Where the stop is, or would be in practice."""
        return self.resting if self.live else self.wanted or self.resting


DECIMALS = frozenset(
    {"size", "stop", "stop_limit", "gap", "high", "new_stop", "new_limit"}
)
FIELDS = frozenset(f.name for f in fields(Follow)) - {"version"}


def _pack(follow: Follow) -> str:
    data = asdict(follow)
    del data["version"]
    return json.dumps(data, default=str)


def _unpack(row) -> Follow:
    data = {k: v for k, v in json.loads(row["data"]).items() if k in FIELDS}
    for name in DECIMALS & data.keys():
        data[name] = data[name] and Decimal(data[name])
    return Follow(**data, version=row["version"])


def _connect():
    store = holdings_brief.get_store()
    db = store._connect()
    if store.db_path not in _READY:
        db.executescript(SCHEMA)
        _READY.add(store.db_path)
    return db


def _load(where: str, *values) -> list[Follow]:
    with closing(_connect()) as db:
        rows = db.execute(f"SELECT * FROM moving_stops WHERE {where}", values)
        return [_unpack(row) for row in rows]


def _save(follow: Follow) -> bool:
    """False when the owner switched it off meanwhile, or a second server was
    quicker."""
    with closing(_connect()) as db, db:
        saved = db.execute(
            "UPDATE moving_stops SET state=?, data=?, version=version+1 "
            "WHERE order_id=? AND version=?",
            (follow.state, _pack(follow), follow.order_id, follow.version),
        ).rowcount
    follow.version += saved
    return bool(saved)


def _record(follow: Follow, event: str, now: float, **details: Any) -> None:
    """One line of the history the owner sees."""
    data = {
        "event": event,
        "symbol": follow.symbol,
        "order_id": follow.order_id,
        "live": follow.live,
        **details,
    }
    log.info("[Moving] %s", json.dumps(data))
    with closing(_connect()) as db, db:
        db.execute(
            "INSERT INTO moving_stop_log (at, user_id, data) VALUES (?, ?, ?)",
            (int(now), follow.user_id, json.dumps(data)),
        )
        old = int(now) - KEEP_SECONDS
        db.execute("DELETE FROM moving_stop_log WHERE at < ?", (old,))
        # A version starts as the time its stop was switched on.
        db.execute(
            "DELETE FROM moving_stops WHERE state='ended' AND version < ?",
            (old * 10**9,),
        )


# --- the rule ---------------------------------------------------------------


def _due(follow: Follow, now: float) -> bool:
    if follow.retry_ts:
        return now >= follow.retry_ts
    if follow.live and not follow.asked:
        return True
    return now >= follow.next_hour + HOUR + SETTLE_SECONDS


class _Late(Exception):
    """The candle of the hour that just closed is not there yet."""


def _closed_hours(follow: Follow, now: float, candles: dict[str, Any]) -> list[tuple]:
    """(start, low, close) of the hours that closed since the last look."""
    last = int((now - SETTLE_SECONDS) // HOUR - 1) * HOUR
    if last < follow.next_hour:
        return []
    if follow.symbol not in candles:
        candles[follow.symbol] = _candles(follow.symbol)
    rows = candles[follow.symbol]
    if rows is None:
        raise orders.OrderError(
            "prices_unavailable", "Its hourly prices did not load.", 503
        )
    found = sorted(
        (int(row[0]), Decimal(str(row[1])), Decimal(str(row[4])))
        for row in rows
        if follow.next_hour <= row[0] <= last
    )
    complete = found and found[-1][0] == last
    if not complete and now < last + HOUR + NO_TRADE_SECONDS:
        raise _Late
    follow.next_hour = last + HOUR
    return found


def _would_have_sold(follow: Follow, hours: list[tuple]) -> bool:
    """Whether price came down to where a practice stop had moved to."""
    if follow.live or not follow.wanted:
        return False
    since = follow.moved_ts // HOUR * HOUR
    return any(start >= since and low <= follow.new_stop for start, low, _ in hours)


def _moves_above(follow: Follow) -> Decimal:
    """The hourly close that is worth the next move."""
    return follow.level.stop * (1 + follow.gap * MOVE_SHARE) / (1 - follow.gap)


def _target(follow: Follow) -> Decimal | None:
    """Where the stop belongs under the high, once that is worth a move."""
    if follow.high < _moves_above(follow):
        return None
    return follow.high * (1 - follow.gap)


# --- one look at one stop ---------------------------------------------------


def _read_client():
    """GET only: this client has no way to change an order."""
    return portfolio.CoinbaseAdvancedTradeClient.from_environment()


def _act(user: dict[str, Any], follow: Follow, now: float):
    """Check the stop, and move it when it is due. At most one move."""
    if follow.live:
        orders.require_order_access(user)
    if follow.live and not follow.asked:
        answer, status = orders.can_raise(user, follow.order_id, follow.known)
        if status != 200:
            return answer, status
        follow.asked = True
    client = _read_client()
    found = orders.read_stop(client, follow.order_id, follow.known)
    if follow.exact and not found.exact:
        raise orders.OrderError(
            "stop_changed", "This stop was changed on Coinbase.", 409
        )
    follow.exact, follow.seen_ts = found.exact, int(now)
    if follow.live and follow.wanted:
        if found.terms == follow.wanted:
            _moved(follow, now)  # only the answer to the last move was lost
        else:
            follow.new_stop = follow.new_limit = None  # it never happened
    if _target(follow) is None:
        return {"status": "waiting"}, 200
    market = orders.look_at(client, found)
    if not orders.has_room(market, _target(follow)):
        # Price came back down before the stop could follow it up.
        follow.high = market.price
        if _target(follow) is None:
            return {"status": "waiting"}, 200
    new = orders.plan_raise(follow.level, market, _target(follow))
    if not follow.live:
        return {"status": "moved", "confirmed": True, "new": new}, 200
    # Written down before it is sent. After a crash or a lost answer this server
    # still knows the stop as its own.
    follow.new_stop, follow.new_limit, follow.exact = new.stop, new.limit, False
    if not _save(follow):
        return {"status": "switched_off"}, 200
    answer, status = orders.raise_stop(user, follow.order_id, follow.known, new)
    return {**answer, "new": new}, status


def _moved(follow: Follow, now: float, new: orders.Terms | None = None) -> None:
    old, new = follow.level, new or follow.wanted
    if follow.live:
        follow.stop, follow.stop_limit = new.stop, new.limit
        follow.new_stop = follow.new_limit = None
    else:
        follow.new_stop, follow.new_limit = new.stop, new.limit
    follow.moves, follow.moved_ts, follow.strikes = follow.moves + 1, int(now), 0
    _record(
        follow,
        "moved",
        now,
        old_stop=format(old.stop, "f"),
        new_stop=format(new.stop, "f"),
        limit=format(new.limit, "f"),
    )


def _settle(follow: Follow, answer: dict[str, Any], now: float) -> None:
    """What the answer means for the next look."""
    code, note = answer.get("code"), answer.get("error")
    if answer["status"] == "moved":
        if answer["confirmed"]:
            _moved(follow, now, answer["new"])
        else:
            code = "move_unconfirmed"
            note = "Coinbase took the move, but still shows the old stop."
    failed_ts, follow.failed_ts = follow.failed_ts or int(now), 0
    follow.code, follow.note, follow.retry_ts = code, note, 0
    if code is None or code in FINE:
        follow.code = follow.note = None
        return
    if code in ENDED:
        return _finish(follow, "ended", now)
    if code in STUCK:
        return _finish(follow, "paused", now)
    if code in REFUSED or code in UNCLEAR:
        follow.strikes += 1
        if follow.strikes >= MAX_STRIKES:
            return _finish(follow, "paused", now)
        reasons = ", ".join(answer.get("errors") or [])
        _record(follow, "refused", now, note=f"{note} {reasons}".strip())
        if code in REFUSED and follow.asked:
            follow.new_stop = follow.new_limit = None
            return  # the next closed hour brings other numbers
    if now - failed_ts >= LOST_SECONDS:
        follow.note = f"This stop could not be checked or moved for a day. {note}"
        return _finish(follow, "paused", now)
    follow.failed_ts, follow.retry_ts = failed_ts, int(now + RETRY_SECONDS)


def _finish(follow: Follow, state: str, now: float) -> None:
    follow.state = state
    # Practice needs no message: nothing on Coinbase ever moved.
    follow.told = state != "paused" or not follow.live
    _record(follow, state, now, note=follow.note)


def _tell(now: float) -> None:
    """One message for all stops that no longer move. It is sent again until it gets
    through: the outage that ended the moves can hold back the message as well."""
    untold = []
    for follow in _load("state='paused'"):
        if follow.told or now < follow.retry_ts:
            continue
        follow.retry_ts = int(now + RETRY_SECONDS)
        if _save(follow):  # or it was switched off, or a second server tells it
            untold.append(follow)
    if not untold:
        return
    if not sender.configured() or sender.send_html(_message(untold))[0]:
        for follow in untold:
            follow.told = True
            _save(follow)


def _message(paused: list[Follow]) -> str:
    reasons: dict[str, list[str]] = {}
    for follow in paused:
        reasons.setdefault(follow.note or "", []).append(follow.symbol)
    lines = "\n".join(
        f"<b>{html.escape(', '.join(symbols))}</b>: {html.escape(note)}"
        for note, symbols in reasons.items()
    )
    return (
        f"<b>🟠 Stops that no longer move up</b>\n\n{lines}\n\n"
        "Nothing was cancelled. What rests on Coinbase stays there."
    )


def _look(follow: Follow, now: float, candles: dict[str, Any]) -> None:
    try:
        hours = _closed_hours(follow, now, candles)
    except _Late:
        follow.retry_ts = int(now + WAKE_SECONDS)
        _save(follow)
        return
    follow.high = max([follow.high, *(close for _, _, close in hours)])
    # Saved first: this claims the hour, should a second server run, and has this
    # one look again soon if it stops halfway.
    follow.retry_ts = int(now + RETRY_SECONDS)
    if not _save(follow):
        return
    if _would_have_sold(follow, hours):
        follow.code = "practice_sold"
        follow.note = (
            f"Price came down to ${follow.new_stop:f}, so this stop would have sold. "
            f"The real one still rests at ${follow.stop:f}."
        )
        _finish(follow, "ended", now)
    else:
        user = get_user(follow.user_id) or {"id": follow.user_id}
        answer, _ = orders.answer_for(lambda: _act(user, follow, now))
        if answer["status"] == "switched_off":
            return
        _settle(follow, answer, now)
    _save(follow)


def _failed(follow: Follow, error: Exception, now: float) -> None:
    """A look that broke off. It counts as one that came to nothing."""
    if isinstance(error, orders.OrderError):
        code, note = error.code, str(error)
    else:
        log.error("[Moving] %s failed", follow.symbol, exc_info=error)
        code, note = "server_error", "This server ran into a problem with it."
    try:
        _settle(follow, {"status": "failed", "code": code, "error": note}, now)
        _save(follow)
    except Exception:
        log.exception("[Moving] %s could not be saved", follow.symbol)


# --- the thread -------------------------------------------------------------

_WOKE = 0.0


def tick(now: float) -> None:
    """Look at every stop that is due. No request goes out when none is."""
    global _WOKE
    _WOKE = now
    if not holdings_brief.get_store().db_path.exists():
        return
    candles: dict[str, Any] = {}
    for follow in _load("state='on'"):
        if not _due(follow, now):
            continue
        try:
            _look(follow, now, candles)
        except Exception as error:  # one stop never holds up the others
            _failed(follow, error, now)
    _tell(now)


def loop(stop_event) -> None:
    while not stop_event.is_set():
        try:
            tick(time.time())
        except Exception:
            log.exception("[Moving] failed")
        stop_event.wait(WAKE_SECONDS)


# --- switching it on and off ------------------------------------------------


def begin(
    user: dict[str, Any],
    order_id: str,
    product_id: str,
    terms: orders.Terms,
    price: Decimal,
    *,
    live: bool = True,
    asked: bool = False,
) -> Follow:
    """Follow one resting stop from here on. ``price`` is the one its distance was
    chosen at. Sends nothing."""
    now = time.time()
    # Closer than any stop may start, it could never move.
    least = holding_defense.closest_gap(price, Decimal(0)) / price
    follow = Follow(
        order_id=order_id,
        user_id=user["id"],
        symbol=product_id.partition("-")[0],
        product_id=product_id,
        live=live,
        size=terms.size,
        stop=terms.stop,
        stop_limit=terms.limit,
        gap=max((price - terms.stop) / price, least),
        high=price,
        # The hour that is running closes from now on, so it counts.
        next_hour=int(now // HOUR) * HOUR,
        started_ts=int(now),
        seen_ts=int(now),
        asked=asked,
        # Never one the thread may still hold from an earlier start.
        version=time.time_ns(),
    )
    with closing(_connect()) as db, db:
        db.execute(
            "INSERT OR REPLACE INTO moving_stops VALUES (?, ?, ?, ?, ?)",
            (order_id, follow.user_id, "on", follow.version, _pack(follow)),
        )
    _record(follow, "on", now, stop=format(terms.stop, "f"))
    return follow


def _switch_on(user: dict[str, Any], data: dict[str, Any]):
    if not enabled():
        raise orders.OrderError(
            "moving_stops_off", "Moving stops are switched off on this server.", 503
        )
    order_id, live = data.get("order_id"), data.get("live") is True
    client = _read_client()
    if live:
        orders.require_order_access(user)
        orders.require_trade_key(client)
    found = orders.read_stop(client, order_id)
    price, stop = orders.look_at(client, found).price, found.terms.stop
    if price <= stop:
        raise orders.OrderError(
            "price_too_near", f"Price has already reached the stop at ${stop:f}.", 409
        )
    if live:
        answer, status = orders.can_raise(user, order_id, [found.terms])
        if status != 200:
            return answer, status
    begin(user, order_id, found.product_id, found.terms, price, live=live, asked=live)
    return _list(user)


def _switch_off(user: dict[str, Any], data: dict[str, Any]):
    """Follow one stop no longer, or none at all with ``{"all": true}``. The order
    stays on Coinbase where it is."""
    order_id = str(data.get("order_id") or "")
    now = time.time()
    for follow in _load("user_id=?", user["id"]):
        if data.get("all") is True or follow.order_id == order_id:
            with closing(_connect()) as db, db:
                db.execute(
                    "DELETE FROM moving_stops WHERE order_id=?", (follow.order_id,)
                )
            if follow.state == "on":
                _record(follow, "off", now)
    return _list(user)


def _follow_json(follow: Follow) -> dict[str, Any]:
    level, wanted = follow.level, follow.wanted
    return {
        "order_id": follow.order_id,
        "symbol": follow.symbol,
        "product_id": follow.product_id,
        "live": follow.live,
        "state": follow.state,
        "code": follow.code,
        "note": follow.note,
        "distance_pct": round(float(follow.gap * 100), 2),
        "high": format(follow.high, "f"),
        "resting_stop": format(follow.stop, "f"),
        "stop_price": format(level.stop, "f"),
        "limit_price": format(level.limit, "f"),
        # A live move Coinbase has not confirmed yet.
        "sent_stop": format(wanted.stop, "f") if follow.live and wanted else None,
        "moves_above": float(f"{_moves_above(follow):.6g}"),
        "moves": follow.moves,
        "moved_at": follow.moved_ts,
        "started_at": follow.started_ts,
        "checked_at": follow.seen_ts,
    }


def _list(user: dict[str, Any]):
    follows = sorted(_load("user_id=?", user["id"]), key=lambda f: f.symbol)
    with closing(_connect()) as db:
        rows = db.execute(
            "SELECT at, data FROM moving_stop_log WHERE user_id=? "
            "ORDER BY id DESC LIMIT ?",
            (user["id"], LOG_LENGTH),
        ).fetchall()
    return {
        "status": "ok",
        "enabled": enabled(),
        # Nothing moves while the thread sleeps, and the page must say so.
        "awake": time.time() - _WOKE < 5 * WAKE_SECONDS,
        "stops": [_follow_json(follow) for follow in follows],
        "log": [{"at": row["at"], **json.loads(row["data"])} for row in rows],
    }, 200


# --- routes -----------------------------------------------------------------


@moving_bp.route("/api/portfolio/stops/moving", methods=["GET"])
def moving_stops():
    return orders.for_owner(_list, with_body=False)


@moving_bp.route("/api/portfolio/stops/moving/on", methods=["POST"])
def switch_on():
    return orders.for_owner(_switch_on)


@moving_bp.route("/api/portfolio/stops/moving/off", methods=["POST"])
def switch_off():
    return orders.for_owner(_switch_off)
