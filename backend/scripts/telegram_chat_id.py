"""Print your Telegram chat id for MW_TELEGRAM_CHAT_ID. Never prints the token.

1. Open your bot in Telegram and send it any message (for example /start).
2. On the Mac, from ~/moonwalking-server, run:

       python3 backend/scripts/telegram_chat_id.py

   The token is read from MW_TELEGRAM_BOT_TOKEN in the
   environment, or else from deploy/homeserver/.env; pass --env-file to use a
   different file. Only that one line of the file is read.
3. Add the printed line to deploy/homeserver/.env and restart the backend.

Only private chats are listed, so a group the bot was added to is ignored.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

_TOKEN_RE = re.compile(r"[0-9]{5,15}:[A-Za-z0-9_-]{30,64}")
DEFAULT_ENV_FILE = (
    Path(__file__).resolve().parents[2] / "deploy" / "homeserver" / ".env"
)


def token_from_env_file(path: Path) -> str | None:
    """The MW_TELEGRAM_BOT_TOKEN value from a dotenv file, reading only that line."""
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MW_TELEGRAM_BOT_TOKEN="):
                    value = line.split("=", 1)[1].strip().strip("'\"")
                    return value or None
    except OSError:
        return None
    return None


def private_chat_ids(updates: dict) -> list[int]:
    """Distinct private-chat ids, oldest first, from a getUpdates response."""
    seen: list[int] = []
    for update in updates.get("result") or []:
        message = update.get("message") or update.get("edited_message") or {}
        chat = message.get("chat") or {}
        if chat.get("type") == "private" and isinstance(chat.get("id"), int):
            if chat["id"] not in seen:
                seen.append(chat["id"])
    return seen


def main(argv: list[str] | None = None, *, fetch=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE)
    args = parser.parse_args(argv)

    token = (os.getenv("MW_TELEGRAM_BOT_TOKEN") or "").strip() or token_from_env_file(
        args.env_file
    )
    if not token or not _TOKEN_RE.fullmatch(token):
        print(
            "No valid MW_TELEGRAM_BOT_TOKEN found (environment or " f"{args.env_file})."
        )
        return 2

    def default_fetch(url: str) -> dict:
        with urlopen(url, timeout=10) as response:  # noqa: S310
            return json.loads(response.read() or b"{}")

    try:
        updates = (fetch or default_fetch)(
            f"https://api.telegram.org/bot{token}/getUpdates"
        )
    except HTTPError as exc:
        print(f"Telegram refused the request (HTTP {exc.code}). Check the token.")
        return 1
    except (URLError, OSError) as exc:
        print(f"Could not reach Telegram ({type(exc).__name__}).")
        return 1

    if not updates.get("ok"):
        print("Telegram did not return updates. Check the token.")
        return 1
    chats = private_chat_ids(updates)
    if not chats:
        print(
            "No messages yet. Send your bot a message (for example /start), then run this again."
        )
        return 3
    if len(chats) > 1:
        print("More than one person has messaged this bot. Chat ids, oldest first:")
        for chat_id in chats:
            print(f"  {chat_id}")
        print("Use the one that is yours: MW_TELEGRAM_CHAT_ID=<that id>")
        return 4
    print(f"MW_TELEGRAM_CHAT_ID={chats[0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
