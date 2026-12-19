from flask import Blueprint, current_app, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash
import logging
import os
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

import auth_rate_limit
import mailer
import passkeys
import password_reset

try:
    from watchlist_insights import Memory, smart_watchlist_insights
except ImportError:  # graceful fallback if module not present
    Memory = None
    smart_watchlist_insights = None

# Legacy process-local set still used by existing dashboard insights logic.
watchlist_db = set()

watchlist_bp = Blueprint("watchlist_bp", __name__)

INSIGHTS_UNAVAILABLE = "Insights memory unavailable"
_insights_memory = (
    Memory(
        persist_path=os.path.join(os.path.dirname(__file__), "watchlist_insights.log")
    )
    if Memory
    else None
)

_SESSION_USER_KEY = "mw_user_id"
_SESSION_VERSION_KEY = "mw_session_version"
# Ids of the server-side rows holding outstanding WebAuthn challenges.
_SESSION_PASSKEY_REGISTER_KEY = "mw_passkey_register_challenge"
_SESSION_PASSKEY_LOGIN_KEY = "mw_passkey_login_challenge"
# On hosts with ephemeral filesystems (e.g. Render without a disk), the
# default path is wiped on every deploy — point WATCHLIST_DB_PATH at a
# persistent mount in production.
_WATCHLIST_DB_PATH = Path(
    os.environ.get("WATCHLIST_DB_PATH")
    or Path(__file__).resolve().parent / "data" / "watchlists.sqlite"
)
_DB_LOCK = threading.Lock()


def _utc_now_iso():
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _normalize_email(value):
    return str(value or "").strip().lower()


def _normalize_symbol(value):
    return re.sub(r"[^A-Z0-9.]", "", str(value or "").upper().strip())


def _parse_optional_price(value):
    if value in (None, ""):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _slugify_username(value):
    base = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower().strip())
    base = re.sub(r"(^-+|-+$)", "", base)
    return base or "watcher"


def _db_connect():
    _WATCHLIST_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(_WATCHLIST_DB_PATH, timeout=5, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _ensure_watchlist_schema():
    with _DB_LOCK:
        conn = _db_connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    username TEXT NOT NULL UNIQUE,
                    plan TEXT NOT NULL DEFAULT 'Free Account',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    coinbase_oauth_access_token TEXT,
                    coinbase_oauth_refresh_token TEXT,
                    coinbase_oauth_expires_at TEXT,
                    coinbase_portfolio_id TEXT
                );

                CREATE TABLE IF NOT EXISTS watchlists (
                    id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    position INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS watchlist_items (
                    id TEXT PRIMARY KEY,
                    watchlist_id TEXT NOT NULL,
                    item_key TEXT NOT NULL,
                    item_type TEXT NOT NULL DEFAULT 'Asset',
                    title TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    added_price REAL,
                    position INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(watchlist_id) REFERENCES watchlists(id) ON DELETE CASCADE,
                    UNIQUE(watchlist_id, item_key)
                );

                CREATE TABLE IF NOT EXISTS manual_cost_basis (
                    user_id INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    average_price REAL NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(user_id, symbol),
                    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_watchlists_user_id ON watchlists(user_id);
                CREATE INDEX IF NOT EXISTS idx_watchlist_items_watchlist_id ON watchlist_items(watchlist_id);
                CREATE INDEX IF NOT EXISTS idx_watchlist_items_item_key ON watchlist_items(item_key);
                CREATE INDEX IF NOT EXISTS idx_manual_cost_basis_user_id ON manual_cost_basis(user_id);
                """
            )
            # Migrate watchlist_items
            columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(watchlist_items)").fetchall()
            }
            if "added_price" not in columns:
                conn.execute("ALTER TABLE watchlist_items ADD COLUMN added_price REAL")

            # Migrate users table for OAuth support
            user_columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(users)").fetchall()
            }
            if "coinbase_oauth_access_token" not in user_columns:
                conn.execute(
                    "ALTER TABLE users ADD COLUMN coinbase_oauth_access_token TEXT"
                )
            if "coinbase_oauth_refresh_token" not in user_columns:
                conn.execute(
                    "ALTER TABLE users ADD COLUMN coinbase_oauth_refresh_token TEXT"
                )
            if "coinbase_oauth_expires_at" not in user_columns:
                conn.execute(
                    "ALTER TABLE users ADD COLUMN coinbase_oauth_expires_at TEXT"
                )
            if "coinbase_portfolio_id" not in user_columns:
                conn.execute("ALTER TABLE users ADD COLUMN coinbase_portfolio_id TEXT")

            # Session versioning. Existing rows adopt version 1, which matches
            # the value written into sessions from now on, so anyone already
            # signed in when this ships stays signed in.
            if "session_version" not in user_columns:
                conn.execute(
                    "ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 1"
                )

            password_reset.ensure_schema(conn)
            passkeys.ensure_schema(conn)

            conn.commit()
        finally:
            conn.close()


def _user_by_id(conn, user_id):
    return conn.execute(
        """
        SELECT id, email, display_name, username, plan, created_at, updated_at
        FROM users
        WHERE id = ?
        """,
        (user_id,),
    ).fetchone()


def _user_by_email(conn, email):
    return conn.execute(
        """
        SELECT id, email, password_hash, display_name, username, plan
        FROM users
        WHERE email = ?
        """,
        (email,),
    ).fetchone()


def _serialize_user(row):
    return {
        "id": row["id"],
        "email": row["email"],
        "name": row["display_name"],
        "username": row["username"],
        "plan": row["plan"],
    }


def _claim_username(conn, raw_username):
    base = _slugify_username(raw_username)
    candidate = base
    suffix = 2
    while conn.execute(
        "SELECT 1 FROM users WHERE username = ? LIMIT 1", (candidate,)
    ).fetchone():
        candidate = f"{base}{suffix}"
        suffix += 1
    return candidate


def _seed_default_watchlist(conn, user_id):
    existing = conn.execute(
        "SELECT 1 FROM watchlists WHERE user_id = ? LIMIT 1", (user_id,)
    ).fetchone()
    if existing:
        return

    now = _utc_now_iso()
    watchlist_id = f"watchlist-{uuid.uuid4().hex[:10]}"
    conn.execute(
        """
        INSERT INTO watchlists (id, user_id, name, description, notes, position, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            watchlist_id,
            user_id,
            "My Watchlist",
            "Your persistent watchlist synced across devices.",
            "Add symbols, notes, and context here.",
            1,
            now,
            now,
        ),
    )


def _serialize_watchlist(conn, user_id, watchlist_id):
    watchlist = conn.execute(
        """
        SELECT id, user_id, name, description, notes, position, created_at, updated_at
        FROM watchlists
        WHERE id = ? AND user_id = ?
        """,
        (watchlist_id, user_id),
    ).fetchone()
    if not watchlist:
        return None

    items = conn.execute(
        """
        SELECT id, item_key, item_type, title, notes, position, created_at, updated_at
             , added_price
        FROM watchlist_items
        WHERE watchlist_id = ?
        ORDER BY position ASC, created_at ASC
        """,
        (watchlist_id,),
    ).fetchall()

    return {
        "id": watchlist["id"],
        "name": watchlist["name"],
        "description": watchlist["description"],
        "notes": watchlist["notes"],
        "updatedAt": watchlist["updated_at"],
        "items": [
            {
                "id": item["id"],
                "itemKey": item["item_key"],
                "itemType": item["item_type"],
                "title": item["title"],
                "notes": item["notes"],
                "addedPrice": item["added_price"],
                "addedAt": item["created_at"],
                "position": item["position"],
            }
            for item in items
        ],
    }


def _serialize_watchlists(conn, user_id):
    rows = conn.execute(
        """
        SELECT id
        FROM watchlists
        WHERE user_id = ?
        ORDER BY position ASC, created_at ASC
        """,
        (user_id,),
    ).fetchall()
    return [
        _serialize_watchlist(conn, user_id, row["id"])
        for row in rows
        if row and row["id"]
    ]


def _touch_watchlist(conn, watchlist_id):
    conn.execute(
        "UPDATE watchlists SET updated_at = ? WHERE id = ?",
        (_utc_now_iso(), watchlist_id),
    )


def _reindex_watchlist_items(conn, watchlist_id):
    rows = conn.execute(
        """
        SELECT id
        FROM watchlist_items
        WHERE watchlist_id = ?
        ORDER BY position ASC, created_at ASC
        """,
        (watchlist_id,),
    ).fetchall()
    for idx, row in enumerate(rows, start=1):
        conn.execute(
            "UPDATE watchlist_items SET position = ? WHERE id = ?",
            (idx, row["id"]),
        )


def _sync_legacy_symbol_set(conn, symbol):
    exists = conn.execute(
        "SELECT 1 FROM watchlist_items WHERE item_key = ? LIMIT 1", (symbol,)
    ).fetchone()
    if exists:
        watchlist_db.add(symbol)
    else:
        watchlist_db.discard(symbol)


def _current_session_version(conn, user_id):
    row = conn.execute(
        "SELECT session_version FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    if not row:
        return None
    try:
        return int(row["session_version"])
    except (TypeError, ValueError, IndexError):
        return 1


def _start_session(conn, user_id):
    """Attach a user to the signed cookie, stamping the current version."""
    session.permanent = True
    session[_SESSION_USER_KEY] = user_id
    session[_SESSION_VERSION_KEY] = _current_session_version(conn, user_id) or 1


def _session_user_id():
    raw = session.get(_SESSION_USER_KEY)
    try:
        user_id = int(raw)
    except (TypeError, ValueError):
        return None

    # Cookies issued before session versioning shipped carry no version; they
    # are treated as version 1, which is what existing rows migrate to.
    try:
        claimed_version = int(session.get(_SESSION_VERSION_KEY, 1))
    except (TypeError, ValueError):
        claimed_version = 1

    with _DB_LOCK:
        conn = _db_connect()
        try:
            actual_version = _current_session_version(conn, user_id)
        finally:
            conn.close()

    if actual_version is None or claimed_version != actual_version:
        # Password was reset (or the account vanished) after this cookie was
        # issued, so the cookie no longer authenticates.
        session.pop(_SESSION_USER_KEY, None)
        session.pop(_SESSION_VERSION_KEY, None)
        return None
    return user_id


def _auth_payload(conn, user_id):
    user = _user_by_id(conn, user_id)
    if not user:
        return None
    return {
        "authenticated": True,
        "user": _serialize_user(user),
        "watchlists": _serialize_watchlists(conn, user_id),
    }


def _require_auth_user():
    user_id = _session_user_id()
    if not user_id:
        return None, (jsonify({"error": "Authentication required"}), 401)
    return user_id, None


def current_session_user_id():
    """Public accessor for the signed-in user id, session-version checked.

    Blueprints outside this module should use this instead of reading the
    session key directly, so a reset-invalidated cookie is rejected everywhere.
    """
    return _session_user_id()


def get_authenticated_user():
    """Return safe metadata for the signed-in user, or None.

    Private member blueprints use this instead of reaching into the watchlist
    database or trusting a user id supplied by the browser.
    """
    user_id = _session_user_id()
    if not user_id:
        return None
    with _DB_LOCK:
        conn = _db_connect()
        try:
            row = _user_by_id(conn, user_id)
            return _serialize_user(row) if row else None
        finally:
            conn.close()


@watchlist_bp.route("/api/auth/session", methods=["GET"])
def auth_session():
    user_id = _session_user_id()
    if not user_id:
        return jsonify({"authenticated": False, "user": None, "watchlists": []})

    with _DB_LOCK:
        conn = _db_connect()
        try:
            if not _user_by_id(conn, user_id):
                session.pop(_SESSION_USER_KEY, None)
                return jsonify({"authenticated": False, "user": None, "watchlists": []})
            _seed_default_watchlist(conn, user_id)
            payload = _auth_payload(conn, user_id)
            if not payload:
                session.pop(_SESSION_USER_KEY, None)
                return jsonify({"authenticated": False, "user": None, "watchlists": []})
            conn.commit()
            return jsonify(payload)
        finally:
            conn.close()


@watchlist_bp.route("/api/auth/signup", methods=["POST"])
def auth_signup():
    data = request.get_json() or {}
    name = str(data.get("name") or "").strip()
    email = _normalize_email(data.get("email"))
    password = str(data.get("password") or "")

    if not name:
        return jsonify({"error": "Name is required"}), 400
    if "@" not in email:
        return jsonify({"error": "Valid email is required"}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters"}), 400

    # Owner authority depends on this address. Public signup does not verify
    # control of an inbox, so only pre-enrolled accounts can use it.
    owner_email = _normalize_email(os.environ.get("COINBASE_PORTFOLIO_OWNER_EMAIL"))
    if owner_email and email == owner_email:
        return jsonify({"error": "Email is already registered"}), 409

    with _DB_LOCK:
        conn = _db_connect()
        try:
            existing = _user_by_email(conn, email)
            if existing:
                return jsonify({"error": "Email is already registered"}), 409

            now = _utc_now_iso()
            username_seed = name or email.split("@", 1)[0]
            username = _claim_username(conn, username_seed)
            conn.execute(
                """
                INSERT INTO users (email, password_hash, display_name, username, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (email, generate_password_hash(password), name, username, now, now),
            )
            user_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            _seed_default_watchlist(conn, user_id)
            conn.commit()
            payload = _auth_payload(conn, user_id)
            _start_session(conn, user_id)
        finally:
            conn.close()

    return jsonify(payload), 201


@watchlist_bp.route("/api/auth/login", methods=["POST"])
def auth_login():
    data = request.get_json() or {}
    email = _normalize_email(data.get("email"))
    password = str(data.get("password") or "")

    if "@" not in email or not password:
        return jsonify({"error": "Email and password are required"}), 400

    with _DB_LOCK:
        conn = _db_connect()
        try:
            user = _user_by_email(conn, email)
            if not user or not check_password_hash(user["password_hash"], password):
                return jsonify({"error": "Invalid email or password"}), 401

            user_id = user["id"]
            _seed_default_watchlist(conn, user_id)
            conn.commit()
            payload = _auth_payload(conn, user_id)
            _start_session(conn, user_id)
        finally:
            conn.close()

    return jsonify(payload), 200


@watchlist_bp.route("/api/auth/logout", methods=["POST"])
def auth_logout():
    session.pop(_SESSION_USER_KEY, None)
    session.pop(_SESSION_VERSION_KEY, None)
    return jsonify({"ok": True})


# Identical for every outcome, so the response cannot be used to test whether
# an address is registered.
_NEUTRAL_RESET_MESSAGE = "If an account exists for that email, we sent reset instructions."


def _reset_link(raw_token: str) -> str:
    base = str(os.environ.get("MW_APP_BASE_URL") or "http://127.0.0.1:5173").rstrip("/")
    return f"{base}/reset-password?token={raw_token}"


def _send_reset_email(email: str, display_name: str, raw_token: str) -> None:
    link = _reset_link(raw_token)
    body = (
        f"Hi {display_name or 'there'},\n\n"
        "Someone asked to reset the password for your Moonwalking account.\n"
        "Open the link below to choose a new one. It expires in "
        f"{password_reset.TOKEN_TTL_SECONDS // 60} minutes and can only be used once.\n\n"
        f"{link}\n\n"
        "If you did not request this, you can ignore this email — your password "
        "stays as it is.\n"
    )
    mailer.send_email(
        to=email, subject="Reset your Moonwalking password", body=body
    )


def _show_local_reset_link() -> bool:
    """Expose the one-time reset link only for local development without SMTP."""
    explicit = str(os.environ.get("MW_DEV_RESET_LINKS") or "").strip().lower()
    if explicit in {"1", "true", "yes"}:
        return True
    if explicit in {"0", "false", "no"}:
        return False
    return str(os.environ.get("FLASK_ENV") or "development").lower() != "production"


@watchlist_bp.route("/api/auth/forgot-password", methods=["POST"])
def auth_forgot_password():
    data = request.get_json() or {}
    email = _normalize_email(data.get("email"))

    if "@" not in email:
        return jsonify({"error": "Valid email is required"}), 400

    ip_ok, email_ok = auth_rate_limit.allow_reset_request(email)
    if not ip_ok:
        # Safe to signal: says nothing about whether the address exists.
        return jsonify({"error": "Too many requests. Try again later."}), 429
    if not email_ok:
        return jsonify({"ok": True, "message": _NEUTRAL_RESET_MESSAGE}), 200

    raw_token = None
    recipient = None
    display_name = ""
    with _DB_LOCK:
        conn = _db_connect()
        try:
            password_reset.purge_expired(conn)
            user = _user_by_email(conn, email)
            if user:
                raw_token = password_reset.create_token(conn, user["id"])
                recipient = user["email"]
                display_name = user["display_name"]
            conn.commit()
        finally:
            conn.close()

    dev_reset_link = None
    if raw_token and recipient:
        try:
            _send_reset_email(recipient, display_name, raw_token)
        except mailer.MailNotConfigured:
            logging.error(
                "password_reset_email_skipped: SMTP is not configured "
                "(set MW_SMTP_HOST and a sender address)"
            )
            if _show_local_reset_link():
                dev_reset_link = _reset_link(raw_token)
        except mailer.MailSendError:
            # mailer already logged the failure class, without the token.
            logging.error("password_reset_email_failed")

    payload = {"ok": True, "message": _NEUTRAL_RESET_MESSAGE}
    if dev_reset_link:
        payload["dev_reset_link"] = dev_reset_link
    return jsonify(payload), 200


@watchlist_bp.route("/api/auth/reset-password/validate", methods=["GET"])
def auth_validate_reset_token():
    """Lets the reset screen show an expired-link notice before asking for a
    new password. Only reveals whether this exact high-entropy token is live."""
    raw_token = str(request.args.get("token") or "")
    if not raw_token:
        return jsonify({"valid": False}), 200
    with _DB_LOCK:
        conn = _db_connect()
        try:
            valid = password_reset.token_is_valid(conn, raw_token)
        finally:
            conn.close()
    return jsonify({"valid": bool(valid)}), 200


@watchlist_bp.route("/api/auth/reset-password", methods=["POST"])
def auth_reset_password():
    data = request.get_json() or {}
    raw_token = str(data.get("token") or "")
    password = str(data.get("password") or "")

    if not auth_rate_limit.allow_reset_confirm():
        return jsonify({"error": "Too many attempts. Try again later."}), 429
    if not raw_token:
        return jsonify({"error": "Reset token is required"}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters"}), 400

    with _DB_LOCK:
        conn = _db_connect()
        try:
            user_id = password_reset.consume_token(conn, raw_token)
            if not user_id:
                conn.rollback()
                return (
                    jsonify({"error": "This reset link is invalid or has expired."}),
                    400,
                )
            # Bumping session_version is what logs out every other device.
            conn.execute(
                """
                UPDATE users
                SET password_hash = ?,
                    session_version = session_version + 1,
                    updated_at = ?
                WHERE id = ?
                """,
                (generate_password_hash(password), _utc_now_iso(), user_id),
            )
            conn.commit()
        finally:
            conn.close()

    # The person resetting is not signed in on this device either; sending them
    # to the login screen keeps one path for establishing a session.
    session.pop(_SESSION_USER_KEY, None)
    session.pop(_SESSION_VERSION_KEY, None)
    return jsonify({"ok": True, "message": "Password updated. You can log in now."}), 200


# --- passkeys (WebAuthn) ----------------------------------------------------
#
# A second way in alongside email + password. Ceremony logic and storage live
# in passkeys.py; these handlers only wire it to the session. Failures are
# logged by exception class only: credential material never reaches the log.


def _options_response(options_json: str):
    return current_app.response_class(options_json, mimetype="application/json")


def _passkey_error(exc: "passkeys.PasskeyError"):
    return jsonify({"error": exc.message}), exc.status


def _passkeys_unavailable():
    if passkeys.AVAILABLE:
        return None
    logging.error("passkeys_unavailable: the webauthn package is not installed")
    return jsonify({"error": "Passkeys are not available on this server yet."}), 503


@watchlist_bp.route("/api/auth/passkeys", methods=["GET"])
def list_passkeys():
    user_id, error = _require_auth_user()
    if error:
        return error
    with _DB_LOCK:
        conn = _db_connect()
        try:
            items = passkeys.list_credentials(conn, user_id)
        finally:
            conn.close()
    return jsonify({"passkeys": items})


@watchlist_bp.route("/api/auth/passkeys/<int:passkey_id>", methods=["DELETE"])
def delete_passkey(passkey_id):
    user_id, error = _require_auth_user()
    if error:
        return error
    with _DB_LOCK:
        conn = _db_connect()
        try:
            deleted = passkeys.delete_credential(conn, user_id, passkey_id)
            conn.commit()
        finally:
            conn.close()
    if not deleted:
        # Also the answer for another user's passkey id, so ids cannot be probed.
        return jsonify({"error": "Passkey not found"}), 404
    return jsonify({"ok": True})


@watchlist_bp.route("/api/auth/passkeys/register/begin", methods=["POST"])
def passkey_register_begin():
    unavailable = _passkeys_unavailable()
    if unavailable:
        return unavailable
    user_id, error = _require_auth_user()
    if error:
        return error
    with _DB_LOCK:
        conn = _db_connect()
        try:
            user = _user_by_id(conn, user_id)
            if not user:
                return jsonify({"error": "Authentication required"}), 401
            passkeys.purge_expired_challenges(conn)
            try:
                challenge_id, options_json = passkeys.begin_registration(conn, user)
            except passkeys.PasskeyError as exc:
                return _passkey_error(exc)
            conn.commit()
        finally:
            conn.close()
    session[_SESSION_PASSKEY_REGISTER_KEY] = challenge_id
    return _options_response(options_json)


@watchlist_bp.route("/api/auth/passkeys/register/finish", methods=["POST"])
def passkey_register_finish():
    unavailable = _passkeys_unavailable()
    if unavailable:
        return unavailable
    user_id, error = _require_auth_user()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    challenge_id = session.pop(_SESSION_PASSKEY_REGISTER_KEY, None)
    with _DB_LOCK:
        conn = _db_connect()
        try:
            try:
                item = passkeys.finish_registration(
                    conn, user_id, challenge_id, data.get("credential"), data.get("name")
                )
            except passkeys.PasskeyError as exc:
                # Commit anyway: the consumed challenge must stay deleted.
                conn.commit()
                logging.warning(
                    "passkey_register_failed: %s",
                    type(exc.__cause__ or exc).__name__,
                )
                return _passkey_error(exc)
            conn.commit()
        finally:
            conn.close()
    return jsonify({"passkey": item}), 201


@watchlist_bp.route("/api/auth/passkeys/login/begin", methods=["POST"])
def passkey_login_begin():
    unavailable = _passkeys_unavailable()
    if unavailable:
        return unavailable
    if not auth_rate_limit.allow_passkey_login_begin():
        return jsonify({"error": "Too many attempts. Try again later."}), 429
    with _DB_LOCK:
        conn = _db_connect()
        try:
            passkeys.purge_expired_challenges(conn)
            challenge_id, options_json = passkeys.begin_login(conn)
            conn.commit()
        finally:
            conn.close()
    session[_SESSION_PASSKEY_LOGIN_KEY] = challenge_id
    return _options_response(options_json)


@watchlist_bp.route("/api/auth/passkeys/login/finish", methods=["POST"])
def passkey_login_finish():
    unavailable = _passkeys_unavailable()
    if unavailable:
        return unavailable
    if not auth_rate_limit.allow_passkey_login_finish():
        return jsonify({"error": "Too many attempts. Try again later."}), 429
    data = request.get_json(silent=True) or {}
    challenge_id = session.pop(_SESSION_PASSKEY_LOGIN_KEY, None)
    with _DB_LOCK:
        conn = _db_connect()
        try:
            try:
                user_id = passkeys.finish_login(conn, challenge_id, data.get("credential"))
            except passkeys.PasskeyError as exc:
                conn.commit()
                logging.warning(
                    "passkey_login_failed: %s", type(exc.__cause__ or exc).__name__
                )
                return _passkey_error(exc)
            if not _user_by_id(conn, user_id):
                conn.commit()
                return jsonify({"error": "That passkey was not recognised."}), 401
            _seed_default_watchlist(conn, user_id)
            conn.commit()
            payload = _auth_payload(conn, user_id)
            _start_session(conn, user_id)
        finally:
            conn.close()
    return jsonify(payload), 200


@watchlist_bp.route("/api/watchlists", methods=["GET"])
def list_watchlists():
    user_id, error = _require_auth_user()
    if error:
        return error

    with _DB_LOCK:
        conn = _db_connect()
        try:
            if not _user_by_id(conn, user_id):
                session.pop(_SESSION_USER_KEY, None)
                return jsonify({"error": "Session invalid"}), 401
            _seed_default_watchlist(conn, user_id)
            payload = _auth_payload(conn, user_id)
            if not payload:
                session.pop(_SESSION_USER_KEY, None)
                return jsonify({"error": "Session invalid"}), 401
            return jsonify({"watchlists": payload["watchlists"]})
        finally:
            conn.close()


@watchlist_bp.route("/api/watchlists", methods=["POST"])
def create_watchlist():
    user_id, error = _require_auth_user()
    if error:
        return error

    data = request.get_json() or {}
    name = str(data.get("name") or "").strip() or "Untitled Watchlist"
    description = str(data.get("description") or "").strip()
    notes = str(data.get("notes") or "").strip()

    with _DB_LOCK:
        conn = _db_connect()
        try:
            position = (
                conn.execute(
                    "SELECT COALESCE(MAX(position), 0) + 1 FROM watchlists WHERE user_id = ?",
                    (user_id,),
                ).fetchone()[0]
                or 1
            )
            now = _utc_now_iso()
            watchlist_id = f"watchlist-{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT INTO watchlists (id, user_id, name, description, notes, position, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    watchlist_id,
                    user_id,
                    name,
                    description,
                    notes,
                    position,
                    now,
                    now,
                ),
            )
            conn.commit()
            watchlist = _serialize_watchlist(conn, user_id, watchlist_id)
            return jsonify({"watchlist": watchlist}), 201
        finally:
            conn.close()


@watchlist_bp.route("/api/watchlists/<string:watchlist_id>", methods=["PATCH"])
def update_watchlist(watchlist_id):
    user_id, error = _require_auth_user()
    if error:
        return error

    data = request.get_json() or {}
    fields = {}
    if "name" in data:
        name = str(data.get("name") or "").strip()
        if not name:
            return jsonify({"error": "Watchlist name cannot be empty"}), 400
        fields["name"] = name
    if "description" in data:
        fields["description"] = str(data.get("description") or "").strip()
    if "notes" in data:
        fields["notes"] = str(data.get("notes") or "")

    if not fields:
        return jsonify({"error": "No valid fields to update"}), 400

    with _DB_LOCK:
        conn = _db_connect()
        try:
            exists = conn.execute(
                "SELECT id FROM watchlists WHERE id = ? AND user_id = ?",
                (watchlist_id, user_id),
            ).fetchone()
            if not exists:
                return jsonify({"error": "Watchlist not found"}), 404

            fields["updated_at"] = _utc_now_iso()
            set_clause = ", ".join([f"{key} = ?" for key in fields.keys()])
            values = list(fields.values()) + [watchlist_id]
            conn.execute(
                f"UPDATE watchlists SET {set_clause} WHERE id = ?",
                values,
            )
            conn.commit()
            watchlist = _serialize_watchlist(conn, user_id, watchlist_id)
            return jsonify({"watchlist": watchlist})
        finally:
            conn.close()


@watchlist_bp.route("/api/watchlists/<string:watchlist_id>", methods=["DELETE"])
def delete_watchlist(watchlist_id):
    user_id, error = _require_auth_user()
    if error:
        return error

    with _DB_LOCK:
        conn = _db_connect()
        try:
            exists = conn.execute(
                "SELECT id FROM watchlists WHERE id = ? AND user_id = ?",
                (watchlist_id, user_id),
            ).fetchone()
            if not exists:
                return jsonify({"error": "Watchlist not found"}), 404

            symbols = conn.execute(
                "SELECT item_key FROM watchlist_items WHERE watchlist_id = ?",
                (watchlist_id,),
            ).fetchall()
            conn.execute("DELETE FROM watchlists WHERE id = ?", (watchlist_id,))
            remaining = conn.execute(
                "SELECT COUNT(*) FROM watchlists WHERE user_id = ?", (user_id,)
            ).fetchone()[0]
            if remaining == 0:
                _seed_default_watchlist(conn, user_id)
            for symbol_row in symbols:
                _sync_legacy_symbol_set(conn, symbol_row["item_key"])
            conn.commit()
            return jsonify(
                {
                    "deletedId": watchlist_id,
                    "watchlists": _serialize_watchlists(conn, user_id),
                }
            )
        finally:
            conn.close()


@watchlist_bp.route("/api/watchlists/<string:watchlist_id>/items", methods=["POST"])
def create_watchlist_item(watchlist_id):
    user_id, error = _require_auth_user()
    if error:
        return error

    data = request.get_json() or {}
    symbol = _normalize_symbol(data.get("itemKey") or data.get("symbol"))
    if not symbol:
        return jsonify({"error": "itemKey (symbol) is required"}), 400

    item_type = str(data.get("itemType") or "Asset").strip() or "Asset"
    title = str(data.get("title") or symbol).strip() or symbol
    notes = str(data.get("notes") or "").strip()
    added_price = _parse_optional_price(data.get("addedPrice") or data.get("price"))

    with _DB_LOCK:
        conn = _db_connect()
        try:
            watchlist = conn.execute(
                "SELECT id FROM watchlists WHERE id = ? AND user_id = ?",
                (watchlist_id, user_id),
            ).fetchone()
            if not watchlist:
                return jsonify({"error": "Watchlist not found"}), 404

            existing = conn.execute(
                """
                SELECT id
                FROM watchlist_items
                WHERE watchlist_id = ? AND item_key = ?
                """,
                (watchlist_id, symbol),
            ).fetchone()
            if existing:
                return jsonify({"error": f"{symbol} already exists in watchlist"}), 409

            position = (
                conn.execute(
                    "SELECT COALESCE(MAX(position), 0) + 1 FROM watchlist_items WHERE watchlist_id = ?",
                    (watchlist_id,),
                ).fetchone()[0]
                or 1
            )
            now = _utc_now_iso()
            item_id = f"item-{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT INTO watchlist_items (
                    id,
                    watchlist_id,
                    item_key,
                    item_type,
                    title,
                    notes,
                    added_price,
                    position,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    watchlist_id,
                    symbol,
                    item_type,
                    title,
                    notes,
                    added_price,
                    position,
                    now,
                    now,
                ),
            )
            _touch_watchlist(conn, watchlist_id)
            _sync_legacy_symbol_set(conn, symbol)
            conn.commit()
            return (
                jsonify(
                    {"watchlist": _serialize_watchlist(conn, user_id, watchlist_id)}
                ),
                201,
            )
        finally:
            conn.close()


@watchlist_bp.route(
    "/api/watchlists/<string:watchlist_id>/items/<string:item_id>", methods=["PATCH"]
)
def update_watchlist_item(watchlist_id, item_id):
    user_id, error = _require_auth_user()
    if error:
        return error

    data = request.get_json() or {}
    with _DB_LOCK:
        conn = _db_connect()
        try:
            watchlist = conn.execute(
                "SELECT id FROM watchlists WHERE id = ? AND user_id = ?",
                (watchlist_id, user_id),
            ).fetchone()
            if not watchlist:
                return jsonify({"error": "Watchlist not found"}), 404

            item = conn.execute(
                """
                SELECT id, item_key
                FROM watchlist_items
                WHERE id = ? AND watchlist_id = ?
                """,
                (item_id, watchlist_id),
            ).fetchone()
            if not item:
                return jsonify({"error": "Watchlist item not found"}), 404

            updates = {}
            if "notes" in data:
                updates["notes"] = str(data.get("notes") or "")
            if "title" in data:
                updates["title"] = (
                    str(data.get("title") or "").strip() or item["item_key"]
                )
            if "itemType" in data:
                updates["item_type"] = (
                    str(data.get("itemType") or "").strip() or "Asset"
                )
            if "itemKey" in data:
                next_symbol = _normalize_symbol(data.get("itemKey"))
                if not next_symbol:
                    return jsonify({"error": "itemKey cannot be empty"}), 400
                existing = conn.execute(
                    """
                    SELECT id
                    FROM watchlist_items
                    WHERE watchlist_id = ? AND item_key = ? AND id <> ?
                    """,
                    (watchlist_id, next_symbol, item_id),
                ).fetchone()
                if existing:
                    return (
                        jsonify(
                            {"error": f"{next_symbol} already exists in watchlist"}
                        ),
                        409,
                    )
                updates["item_key"] = next_symbol

            if not updates:
                return jsonify({"error": "No valid fields to update"}), 400

            updates["updated_at"] = _utc_now_iso()
            set_clause = ", ".join([f"{key} = ?" for key in updates.keys()])
            values = list(updates.values()) + [item_id, watchlist_id]
            conn.execute(
                f"UPDATE watchlist_items SET {set_clause} WHERE id = ? AND watchlist_id = ?",
                values,
            )
            _touch_watchlist(conn, watchlist_id)
            _sync_legacy_symbol_set(conn, item["item_key"])
            if "item_key" in updates:
                _sync_legacy_symbol_set(conn, updates["item_key"])
            conn.commit()
            return jsonify(
                {"watchlist": _serialize_watchlist(conn, user_id, watchlist_id)}
            )
        finally:
            conn.close()


@watchlist_bp.route(
    "/api/watchlists/<string:watchlist_id>/items/<string:item_id>", methods=["DELETE"]
)
def delete_watchlist_item(watchlist_id, item_id):
    user_id, error = _require_auth_user()
    if error:
        return error

    with _DB_LOCK:
        conn = _db_connect()
        try:
            watchlist = conn.execute(
                "SELECT id FROM watchlists WHERE id = ? AND user_id = ?",
                (watchlist_id, user_id),
            ).fetchone()
            if not watchlist:
                return jsonify({"error": "Watchlist not found"}), 404

            item = conn.execute(
                """
                SELECT id, item_key
                FROM watchlist_items
                WHERE id = ? AND watchlist_id = ?
                """,
                (item_id, watchlist_id),
            ).fetchone()
            if not item:
                return jsonify({"error": "Watchlist item not found"}), 404

            conn.execute(
                "DELETE FROM watchlist_items WHERE id = ? AND watchlist_id = ?",
                (item_id, watchlist_id),
            )
            _reindex_watchlist_items(conn, watchlist_id)
            _touch_watchlist(conn, watchlist_id)
            _sync_legacy_symbol_set(conn, item["item_key"])
            conn.commit()
            return jsonify(
                {"watchlist": _serialize_watchlist(conn, user_id, watchlist_id)}
            )
        finally:
            conn.close()


# Legacy endpoints for existing dashboard/watchlist flows.
@watchlist_bp.route("/api/watchlist", methods=["GET"])
def get_watchlist():
    return jsonify(list(watchlist_db))


@watchlist_bp.route("/api/watchlist", methods=["POST"])
def add_to_watchlist():
    data = request.get_json() or {}
    symbol = _normalize_symbol(data.get("symbol"))
    if not symbol:
        return jsonify({"error": "Symbol is required"}), 400

    watchlist_db.add(symbol)
    if _insights_memory and "price" in data:
        try:
            price_val = float(data["price"])
            _insights_memory.add(
                f"User added {symbol} to their watchlist at ${price_val:.2f}"
            )
        except (ValueError, TypeError):
            pass
    return (
        jsonify(
            {
                "message": f"{symbol} added to watchlist",
                "watchlist": list(watchlist_db),
            }
        ),
        201,
    )


@watchlist_bp.route("/api/watchlist/<string:symbol>", methods=["DELETE"])
def remove_from_watchlist(symbol):
    symbol = _normalize_symbol(symbol)
    if symbol in watchlist_db:
        watchlist_db.remove(symbol)
        return (
            jsonify(
                {
                    "message": f"{symbol} removed from watchlist",
                    "watchlist": list(watchlist_db),
                }
            ),
            200,
        )
    return jsonify({"error": f"{symbol} not in watchlist"}), 404


@watchlist_bp.route("/api/watchlist/insights", methods=["GET"])
def get_watchlist_insights():
    if not smart_watchlist_insights or not _insights_memory:
        return jsonify({"error": INSIGHTS_UNAVAILABLE}), 503
    result = smart_watchlist_insights(_insights_memory)
    return jsonify({"insights": result.split("\n") if result else [], "raw": result})


@watchlist_bp.route("/api/watchlist/insights/log", methods=["POST"])
def add_watchlist_log():
    if not _insights_memory:
        return jsonify({"error": INSIGHTS_UNAVAILABLE}), 503
    data = request.get_json() or {}
    entry = data.get("entry")
    if not entry or not isinstance(entry, str):
        return jsonify({"error": "entry (string) required"}), 400
    entry = entry.strip()[:500]
    _insights_memory.add(entry)
    return jsonify({"message": "log added"}), 201


@watchlist_bp.route("/api/watchlist/insights/price", methods=["POST"])
def add_price_update():
    if not _insights_memory:
        return jsonify({"error": INSIGHTS_UNAVAILABLE}), 503
    data = request.get_json() or {}
    symbol = _normalize_symbol(data.get("symbol"))
    price = data.get("price")
    previous = data.get("previous")
    if not symbol or price is None or previous is None:
        return jsonify({"error": "symbol, price, previous required"}), 400
    try:
        p = float(price)
        prev = float(previous)
        if prev == 0:
            return jsonify({"error": "previous cannot be zero"}), 400
        delta_pct = ((p - prev) / prev) * 100
        _insights_memory.add(f"{symbol} is now at ${p:.2f} ({delta_pct:+.2f}%)")
        return jsonify(
            {"message": "price update logged", "delta_pct": round(delta_pct, 2)}
        )
    except (ValueError, TypeError):
        return jsonify({"error": "invalid numeric values"}), 400


@watchlist_bp.route("/api/watchlist/insights/latest", methods=["POST"])
def latest_alerts_for_symbols():
    if not _insights_memory:
        return jsonify({"error": INSIGHTS_UNAVAILABLE}), 503
    data = request.get_json() or {}
    symbols = data.get("symbols")
    if not symbols or not isinstance(symbols, list):
        return jsonify({"error": "symbols (list) required"}), 400
    result = {}
    for sym in symbols:
        last = _insights_memory.last_for_symbol(str(sym))
        if last:
            result[sym] = last
    return jsonify({"latest": result})


def sync_portfolio_to_watchlist(user_id: int, held_symbols: set[str]) -> dict:
    """Add portfolio holdings to the user's first watchlist.

    Returns {"added": [...], "already_present": [...]} without removing
    anything the user manually added.
    """
    if not held_symbols:
        return {"added": [], "already_present": []}

    added = []
    already = []

    with _DB_LOCK:
        conn = _db_connect()
        try:
            wl = conn.execute(
                "SELECT id FROM watchlists WHERE user_id = ? ORDER BY position ASC LIMIT 1",
                (user_id,),
            ).fetchone()
            if not wl:
                _seed_default_watchlist(conn, user_id)
                conn.commit()
                wl = conn.execute(
                    "SELECT id FROM watchlists WHERE user_id = ? ORDER BY position ASC LIMIT 1",
                    (user_id,),
                ).fetchone()
            if not wl:
                return {"added": [], "already_present": []}
            watchlist_id = wl["id"]

            existing = {
                row["item_key"]
                for row in conn.execute(
                    "SELECT item_key FROM watchlist_items WHERE watchlist_id = ?",
                    (watchlist_id,),
                ).fetchall()
            }

            max_pos = (
                conn.execute(
                    "SELECT COALESCE(MAX(position), 0) FROM watchlist_items WHERE watchlist_id = ?",
                    (watchlist_id,),
                ).fetchone()[0]
                or 0
            )

            now = _utc_now_iso()
            for sym in sorted(held_symbols):
                normalized = _normalize_symbol(sym)
                if not normalized:
                    continue
                if normalized in existing:
                    already.append(normalized)
                    continue
                max_pos += 1
                item_id = f"item-{uuid.uuid4().hex[:10]}"
                conn.execute(
                    """
                    INSERT OR IGNORE INTO watchlist_items
                        (id, watchlist_id, item_key, item_type, title, notes, position, created_at, updated_at)
                    VALUES (?, ?, ?, 'Asset', ?, 'Auto-added from portfolio', ?, ?, ?)
                    """,
                    (item_id, watchlist_id, normalized, normalized, max_pos, now, now),
                )
                _sync_legacy_symbol_set(conn, normalized)
                added.append(normalized)

            if added:
                conn.commit()
        finally:
            conn.close()

    return {"added": added, "already_present": already}


def get_manual_cost_basis(user_id: int) -> dict[str, dict]:
    """Return the user's manually entered cost basis, keyed by symbol.

    Shape: ``{SYMBOL: {"average_price": float, "note": str, "updated_at": str}}``.
    """
    with _DB_LOCK:
        conn = _db_connect()
        try:
            rows = conn.execute(
                """
                SELECT symbol, average_price, note, updated_at
                FROM manual_cost_basis
                WHERE user_id = ?
                """,
                (user_id,),
            ).fetchall()
        finally:
            conn.close()
    return {
        row["symbol"]: {
            "average_price": row["average_price"],
            "note": row["note"] or "",
            "updated_at": row["updated_at"],
        }
        for row in rows
    }


def set_manual_cost_basis(
    user_id: int, symbol: str, average_price, note: str = ""
) -> dict | None:
    """Insert or update the user's manual average cost for a symbol.

    Returns the stored record, or ``None`` if the symbol/price is invalid.
    """
    normalized = _normalize_symbol(symbol)
    price = _parse_optional_price(average_price)
    if not normalized or price is None:
        return None
    clean_note = str(note or "").strip()[:280]
    now = _utc_now_iso()
    with _DB_LOCK:
        conn = _db_connect()
        try:
            conn.execute(
                """
                INSERT INTO manual_cost_basis
                    (user_id, symbol, average_price, note, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, symbol) DO UPDATE SET
                    average_price = excluded.average_price,
                    note = excluded.note,
                    updated_at = excluded.updated_at
                """,
                (user_id, normalized, price, clean_note, now, now),
            )
            conn.commit()
        finally:
            conn.close()
    return {
        "symbol": normalized,
        "average_price": price,
        "note": clean_note,
        "updated_at": now,
    }


def delete_manual_cost_basis(user_id: int, symbol: str) -> bool:
    """Remove a manual cost-basis entry. Returns True if a row was deleted."""
    normalized = _normalize_symbol(symbol)
    if not normalized:
        return False
    with _DB_LOCK:
        conn = _db_connect()
        try:
            cur = conn.execute(
                "DELETE FROM manual_cost_basis WHERE user_id = ? AND symbol = ?",
                (user_id, normalized),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


try:
    _ensure_watchlist_schema()
except Exception:
    # Keep app startup resilient even if local filesystem is read-only in a test harness.
    pass
