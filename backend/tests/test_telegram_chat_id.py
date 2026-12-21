import importlib.util
import sys
from pathlib import Path
from urllib.error import HTTPError

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "telegram_chat_id.py"
spec = importlib.util.spec_from_file_location("telegram_chat_id", SCRIPT)
helper = importlib.util.module_from_spec(spec)
sys.modules["telegram_chat_id"] = helper
spec.loader.exec_module(helper)

TOKEN = "123456789:AAEexampleexampleexampleexample_x-1"


def _update(chat_id, kind="private"):
    return {"message": {"chat": {"id": chat_id, "type": kind}}}


@pytest.fixture(autouse=True)
def _no_env_token(monkeypatch):
    monkeypatch.delenv("MW_TELEGRAM_BOT_TOKEN", raising=False)


def test_reads_only_the_token_line(tmp_path):
    env = tmp_path / ".env"
    env.write_text(
        "OTHER_SECRET=abc\n"
        'PRIVATE_KEY="-----BEGIN\nline\n-----END"\n'
        f"MW_TELEGRAM_BOT_TOKEN='{TOKEN}'\n",
        encoding="utf-8",
    )
    assert helper.token_from_env_file(env) == TOKEN
    assert helper.token_from_env_file(tmp_path / "missing") is None


def test_lists_private_chats_and_ignores_groups():
    updates = {
        "ok": True,
        "result": [_update(-100, "group"), _update(5), _update(5), _update(6)],
    }
    assert helper.private_chat_ids(updates) == [5, 6]


def test_prints_chat_id_but_never_the_token(tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_text(f"MW_TELEGRAM_BOT_TOKEN={TOKEN}\n", encoding="utf-8")
    seen = []
    code = helper.main(
        ["--env-file", str(env)],
        fetch=lambda url: seen.append(url) or {"ok": True, "result": [_update(424242)]},
    )
    out = capsys.readouterr().out
    assert code == 0 and "MW_TELEGRAM_CHAT_ID=424242" in out
    assert TOKEN not in out
    assert seen == [f"https://api.telegram.org/bot{TOKEN}/getUpdates"]


def test_asks_for_a_message_when_there_are_no_updates(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("MW_TELEGRAM_BOT_TOKEN", TOKEN)
    assert helper.main([], fetch=lambda url: {"ok": True, "result": []}) == 3
    assert "Send your bot a message" in capsys.readouterr().out


def test_several_chats_are_listed_not_guessed(capsys, monkeypatch):
    monkeypatch.setenv("MW_TELEGRAM_BOT_TOKEN", TOKEN)
    code = helper.main(
        [], fetch=lambda url: {"ok": True, "result": [_update(1), _update(2)]}
    )
    out = capsys.readouterr().out
    assert code == 4 and "MW_TELEGRAM_CHAT_ID=1" not in out and "  2" in out


def test_bad_token_and_http_errors(tmp_path, capsys, monkeypatch):
    assert helper.main(["--env-file", str(tmp_path / "none")]) == 2
    monkeypatch.setenv("MW_TELEGRAM_BOT_TOKEN", TOKEN)

    def refuse(url):
        raise HTTPError(url, 401, "Unauthorized", {}, None)

    assert helper.main([], fetch=refuse) == 1
    out = capsys.readouterr().out
    assert "HTTP 401" in out and TOKEN not in out
