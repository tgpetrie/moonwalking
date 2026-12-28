"""Free disk space on the server, and a warning before it runs out.

Prices, alerts and stops are saved on the server's own disk. Once it is full
nothing can be saved, so the operator hears about it while there is still room:
one log line and one Telegram message, at most every 12 hours.
"""

from __future__ import annotations

import logging
import platform
import shutil
import time
from contextlib import closing
from pathlib import Path

from telegram_delivery import TelegramSender

DATA_DIR = Path(__file__).resolve().parent / "data"
LOW_DISK_GB = 1.5
WARN_EVERY_SECONDS = 12 * 3600
CHECK_EVERY_SECONDS = 300

# More than one computer can run this server. The hostname would tell them
# apart too, but it often holds a person's name.
MACHINE = {"Darwin": "Mac", "Windows": "Windows PC"}.get(platform.system(), "server")

# One switch for the check and its message: MW_DISK_WATCH_ENABLED.
disk_sender = TelegramSender(
    enabled_env="MW_DISK_WATCH_ENABLED", topic="SERVER", loud=True
)


def disk_free_gb() -> float | None:
    """Space left on the disk that holds the databases (1 GB = 10^9 bytes), or
    None if it cannot be read."""
    try:
        path = DATA_DIR if DATA_DIR.exists() else DATA_DIR.parent
        return round(shutil.disk_usage(path).free / 1e9, 2)
    except OSError:
        return None


def message(free: float) -> str:
    return (
        f"<b>🟠 Disk almost full on the {MACHINE}</b>\n\n"
        f"{free:.2f} GB free. When it runs out, BHABIT can no longer save prices, "
        "alerts or stops.\n\n"
        "To free space, start with old frontend builds: "
        "deploy/homeserver/prune_rollbacks.sh\n\n"
        f"<i>Repeats at most every 12 hours while under {LOW_DISK_GB} GB.</i>"
    )


class DiskWatch:
    """Warns when the disk runs low, then stays quiet for 12 hours.

    The quiet time is kept in memory and in the holdings database's cooldown
    table, so neither a restart nor a database that cannot be written repeats
    the warning.
    """

    def __init__(self, store, sender=disk_sender):
        self.store, self.sender = store, sender
        self.quiet_until = 0.0

    def _saved_quiet_until(self) -> float:
        if not self.store.db_path.exists():  # never create it just for this
            return 0.0
        with closing(self.store._connect()) as db:
            row = db.execute(
                "SELECT cooldown_until_ms FROM alert_cooldowns "
                "WHERE scope_key='server' AND event_type='disk_low'"
            ).fetchone()
        return row[0] / 1000 if row else 0.0

    def _save_quiet_until(self) -> None:
        if not self.store.db_path.exists():
            return
        with closing(self.store._connect()) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO alert_cooldowns "
                "(scope_key, event_type, cooldown_until_ms) "
                "VALUES ('server', 'disk_low', ?)",
                (int(self.quiet_until * 1000),),
            )

    def check(self, now: float) -> None:
        free = disk_free_gb()
        if free is None or free >= LOW_DISK_GB:
            return
        until = self.quiet_until
        try:
            until = max(until, self._saved_quiet_until())
        except Exception as exc:
            logging.warning("Disk warning time unreadable: %s", type(exc).__name__)
        # Further ahead than one quiet time means the clock was wrong back then.
        if now < until <= now + WARN_EVERY_SECONDS:
            return
        logging.warning("Server disk low: %.2f GB free", free)
        if self.sender.configured() and not self.sender.send_html(message(free))[0]:
            return  # tried again at the next check
        self.quiet_until = now + WARN_EVERY_SECONDS
        try:
            self._save_quiet_until()
        except Exception as exc:
            logging.warning("Disk warning time not saved: %s", type(exc).__name__)

    def loop(self, stop_event) -> None:
        while not stop_event.is_set():
            try:
                self.check(time.time())
            except Exception:
                logging.exception("Disk check failed")
            stop_event.wait(CHECK_EVERY_SECONDS)
