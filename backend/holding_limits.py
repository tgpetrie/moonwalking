"""The owner's daily limits on sharp-move phone messages.

Two numbers, saved from the Alerts page next to the alerts themselves: the most
sharp rises and the most sharp drops sent in any 24 hours. They are read again
for every message, so a change works from the next alert without a restart. They
decide what is sent, never what is recorded: every alert stays on the page.

A saved number is never swapped for another one in silence. While the file can't
be read the last numbers read stay in use. If none was read since the start, the
messages wait: sending under a limit nobody knows would be a guess.
"""

from __future__ import annotations

import threading
from contextlib import closing
from typing import Any

import holding_feed as feed
import holdings_brief as hb

MOST = 200
SETTINGS = {
    "sharp_rise": "MW_WATCH_MAX_RISE_PER_DAY",
    "sharp_drop": "MW_WATCH_MAX_DROP_PER_DAY",
}
START = {"sharp_rise": 3, "sharp_drop": 8}
NAMES = {"sharp_rise": "Sharp rises", "sharp_drop": "Sharp drops"}
# One read or save at a time: a slow read must not bring back older numbers.
_turn = threading.Lock()


def _rows(db) -> dict[str, int]:
    return {
        row[0]: row[1]
        for row in db.execute("SELECT kind, per_day FROM holding_phone_limits")
    }


def _ensure(db) -> None:
    db.execute(
        "CREATE TABLE IF NOT EXISTS holding_phone_limits ("
        "kind TEXT PRIMARY KEY, per_day INTEGER NOT NULL "
        f"CHECK (per_day BETWEEN 0 AND {MOST}), set_ts INTEGER NOT NULL)"
    )


def _read(store) -> bool:
    """Read the saved numbers again. False when that failed and the old ones stay."""
    try:
        with _turn, closing(store._connect()) as db, db:
            _ensure(db)
            store.saved_limits = _rows(db)
        return True
    except Exception as exc:
        feed.warn("limits read", exc)
        return False


def _in_use(store, kind: str) -> int | None:
    if store.saved_limits is None:
        return None
    start = hb.env_int(SETTINGS[kind], START[kind], 0, MOST)
    return store.saved_limits.get(kind, start)


def per_day(store, kind: str) -> int | None:
    """The limit in use right now, or None when a saved one was never read."""
    _read(store)
    return _in_use(store, kind)


def used(store, kind: str, since: float) -> int:
    """Messages since then that took one of this limit.

    A group message takes one when it was sent for a drop under the limit. Such a
    drop that joined it later, by a silent edit, takes none.
    """
    own = store.alerts_sent_since(since, urgent=False, kind=kind)
    if kind != "sharp_drop":
        return own
    start = int(since * 1000)
    with closing(store._connect()) as db:
        shared = db.execute(
            """SELECT COUNT(*) FROM unified_alerts g
            WHERE g.created_at_ms >= ? AND g.sent_at_ms >= ?
            AND g.event_type = 'DIP_DIGEST' AND EXISTS (
                SELECT 1 FROM unified_alerts m
                WHERE m.created_at_ms BETWEEN g.created_at_ms AND g.sent_at_ms
                AND m.bundled_into_alert_id = g.alert_id
                AND m.event_type = 'SHARP_DROP' AND m.position_tier != 'LARGE')""",
            (start - 86_400_000, start),  # the first bound only makes it quick
        ).fetchone()[0]
    return own + shared


def snapshot(store, now: float) -> dict[str, Any]:
    """What the page shows: each number, whether it was saved, and its use."""
    readable = _read(store)

    def sent(kind):
        try:
            return used(store, kind, hb.cap_since(now - 86_400))
        except Exception as exc:
            feed.warn("limits count", exc)
            return None

    return {
        "limits": {
            kind: {
                "per_day": _in_use(store, kind),
                "saved": kind in (store.saved_limits or {}),
                "sent_24h": sent(kind),
            }
            for kind in SETTINGS
        },
        "most": MOST,
        "unreadable": not readable,
    }


def always_sent(event: dict[str, Any]) -> bool:
    """A large holding's sharp drop reaches the phone whatever the limits say.

    Repeats stay down without them: a coin is quiet for half an hour after its
    message unless it gets much worse, and coins that fall together share one.
    """
    return event.get("kind") == "sharp_drop" and event.get("tier") == "large"


def falls_under(event: dict[str, Any]) -> bool:
    """A sharp drop that the owner's limit can hold back."""
    return event.get("kind") == "sharp_drop" and not always_sent(event)


def save(store, wanted: Any, now: float) -> None:
    """Save the numbers, all of them or none. A ValueError says what is wrong."""
    if not isinstance(wanted, dict) or not wanted:
        raise ValueError("Send a number for sharp rises, sharp drops or both.")
    if set(wanted) - set(SETTINGS):
        raise ValueError("Only sharp rises and sharp drops have a limit you can set.")
    for kind, number in wanted.items():
        # True is an int to Python, and 3.5 must not become 3.
        if type(number) is not int or not 0 <= number <= MOST:
            raise ValueError(f"{NAMES[kind]}: use a whole number from 0 to {MOST}.")
    with _turn:
        with closing(store._connect()) as db, db:
            _ensure(db)
            db.executemany(
                "INSERT INTO holding_phone_limits VALUES(?,?,?) ON CONFLICT(kind) "
                "DO UPDATE SET per_day=excluded.per_day, set_ts=excluded.set_ts",
                [(kind, number, int(now)) for kind, number in wanted.items()],
            )
            fresh = _rows(db)
        store.saved_limits = fresh  # only now are they really saved
