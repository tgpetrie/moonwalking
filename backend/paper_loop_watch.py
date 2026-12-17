"""Say so when the paper loop has been unable to trade for an hour.

The loop fails closed: a dead news source, a stopped candle feed or a failing
step blocks every trade while the app looks healthy. That once went unnoticed
for a month. ``PaperLoopWatch.observe`` is given each timer pass and sends one
message when a problem has lasted ``ALERT_AFTER_SECONDS``, then a reminder once
a day until it clears.

Messages go to ntfy (``MW_NTFY_URL``) and to the ``alert_delivery`` channels,
whichever the operator configured. With neither, the warning is only logged. It
cannot report its own process being down.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import logging
import os
import time
from typing import Any

ALERT_AFTER_SECONDS = 3600
REMIND_AFTER_SECONDS = 24 * 3600
RETRY_AFTER_SECONDS = 15 * 60
# A longer gap between passes means the computer slept: time spent asleep is
# not time spent blocked.
MAX_PASS_GAP_SECONDS = 10 * 60
TITLE = "Paper loop blocked"
# The decision step did not run on this pass, so it says nothing new about it.
_NO_DECISION = {"unchanged", "deferred", "idle"}


def _section(outcome: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    value = outcome.get(name)
    return value if isinstance(value, Mapping) else {}


class PaperLoopWatch:
    def __init__(
        self,
        *,
        dispatcher: Any = None,
        ntfy_post: Callable[[str, str, dict[str, str]], None] | None = None,
    ):
        self.dispatcher = dispatcher
        self.ntfy_post = ntfy_post
        self._since: dict[str, float] = {}
        self._quiet_until: dict[str, float] = {}
        self._decisions_failing = False
        self._last_pass: float | None = None

    def _problems(self, outcome: Mapping[str, Any]) -> dict[str, str]:
        if outcome.get("status"):
            return {"loop": f"loop status: {outcome['status']}"}
        found: dict[str, str] = {}
        broker = _section(outcome, "broker")
        if broker.get("status") == "error" or broker.get("errors"):
            found["broker"] = "fills and exits are failing"
        # Either way the product's paper trades are left unmanaged.
        for product in broker.get("no_candles") or []:
            found[f"broker:{product}"] = f"no candles to manage {product} trades"
        for product in broker.get("history_gaps") or []:
            found[f"broker:{product}"] = (
                f"candle history too short to manage {product} trades"
            )
        inputs = _section(outcome, "inputs")
        if inputs.get("status") != "attached":
            found["inputs"] = f"no market data: {inputs.get('status') or 'error'}"
        # The feed keeps its last entries, so it can be attached and out of date.
        for product, reason in sorted((inputs.get("evidence_unusable") or {}).items()):
            found[f"evidence:{product}"] = f"{product} chart read unusable: {reason}"
        # Only autonomous mode needs a sentiment reading to act.
        if outcome.get("mode") == "autonomous":
            withheld = inputs.get("sentiment_withheld") or {}
            for product, reasons in sorted(withheld.items()):
                why = ", ".join(str(r) for r in reasons)
                found[f"sentiment:{product}"] = f"{product} sentiment withheld: {why}"
        decisions = _section(outcome, "decisions")
        if decisions.get("status") not in _NO_DECISION:
            self._decisions_failing = bool(
                decisions.get("status") in (None, "error")
                or decisions.get("evaluation_errors")
            )
        if self._decisions_failing:
            found["decisions"] = "decisions are failing"
        return found

    def observe(
        self, outcome: Mapping[str, Any] | None, now: float | None = None
    ) -> str | None:
        """Judge one timer pass. Returns the message when one was due."""
        now = time.time() if now is None else now
        if outcome is None:  # the loop is switched off
            self._since.clear()
            self._quiet_until.clear()
            self._decisions_failing = False
            return None
        if self._last_pass is None or now - self._last_pass > MAX_PASS_GAP_SECONDS:
            self._since.clear()
        self._last_pass = now
        problems = self._problems(outcome)
        self._since = {key: self._since.get(key, now) for key in problems}
        self._quiet_until = {
            key: until for key, until in self._quiet_until.items() if key in problems
        }
        lasting = [
            key for key in problems if now - self._since[key] >= ALERT_AFTER_SECONDS
        ]
        if all(self._quiet_until.get(key, 0) > now for key in lasting):
            return None
        hours = (now - min(self._since[key] for key in lasting)) / 3600
        message = (
            f"The paper loop has been blocked for {hours:.0f}h. "
            + "; ".join(problems[key] for key in lasting)
            + ". Paper only, no real orders are involved."
        )
        logging.warning("[PaperLoopWatch] %s", message)
        wait = REMIND_AFTER_SECONDS if self._send(message, now) else RETRY_AFTER_SECONDS
        for key in lasting:
            self._quiet_until[key] = now + wait
        return message

    def _send(self, message: str, now: float) -> bool:
        """False only when a configured channel failed and none delivered."""
        failed = delivered = False
        url = os.getenv("MW_NTFY_URL", "").strip()
        if url:
            try:
                post = self.ntfy_post
                if post is None:
                    from smart_alerts import _post_ntfy as post
                title = f"Moonwalking: {TITLE}"
                post(url, message, {"Title": title, "Tags": "warning"})
                delivered = True
            except Exception as exc:
                # The type only: the error text can contain the private topic.
                logging.warning("[PaperLoopWatch] ntfy: %s", type(exc).__name__)
                failed = True
        if self.dispatcher is not None:
            status = self.dispatcher.status()
            if status["enabled"] and any(status["channels"].values()):
                event = {
                    "id": f"paper-loop-watch:{int(now)}",
                    "symbol": "PAPER-LOOP",
                    "primary_state": TITLE,
                    "message": message,
                    "confidence": 100,
                    "event_ts_ms": int(now * 1000),
                }
                if self.dispatcher.dispatch([event], now=now):
                    delivered = True
                else:
                    failed = True
        return delivered or not failed
