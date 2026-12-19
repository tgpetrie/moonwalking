"""Passkey (WebAuthn) storage, challenges and verification.

A passkey is a second way into an account, alongside email + password. It is
phishing-resistant (the browser binds every assertion to the site's origin)
and does not depend on email, so it still works when the password is lost.

What is stored:

* ``webauthn_credentials`` holds each registered passkey's credential id,
  COSE public key and signature counter. None of it is secret: a public key
  cannot be used to sign in. It is still never logged.
* ``webauthn_user_handles`` gives each user one random WebAuthn user handle,
  so the authenticator never sees the internal user id or the email.
* ``webauthn_challenges`` keeps every outstanding challenge server-side, with
  a short expiry. Finishing a ceremony deletes its challenge whether or not
  verification succeeds, so a challenge can be used at most once even if the
  browser replays an old session cookie.

The verification itself is delegated to py_webauthn (the ``webauthn``
package). Route handlers live in ``watchlist.py`` next to the other
``/api/auth`` routes so they share its database lock and session helpers.
"""

from __future__ import annotations

import json
import os
import secrets
from datetime import datetime, timedelta, timezone

# The server must keep running if a host pulls this code before installing
# the new dependency: passkey routes then answer 503 and everything else,
# password sign-in included, is unaffected.
try:
    import webauthn
    from webauthn.helpers import bytes_to_base64url, options_to_json
    from webauthn.helpers.exceptions import WebAuthnException
    from webauthn.helpers.structs import (
        AuthenticatorSelectionCriteria,
        AuthenticatorTransport,
        PublicKeyCredentialDescriptor,
        ResidentKeyRequirement,
        UserVerificationRequirement,
    )

    AVAILABLE = True
except ImportError:  # pragma: no cover - exercised only on hosts missing the package
    webauthn = None
    AVAILABLE = False

    class WebAuthnException(Exception):
        pass

CHALLENGE_TTL_SECONDS = 5 * 60
# What the browser is told; shorter than the server-side expiry so a ceremony
# the browser still considers live can always be finished.
CEREMONY_TIMEOUT_MS = 2 * 60 * 1000
MAX_NAME_LENGTH = 60
MAX_PASSKEYS_PER_USER = 20

PURPOSE_REGISTER = "register"
PURPOSE_LOGIN = "login"

RP_NAME = "Moonwalking"

SCHEMA = """
CREATE TABLE IF NOT EXISTS webauthn_credentials (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    credential_id TEXT NOT NULL UNIQUE,
    public_key BLOB NOT NULL,
    sign_count INTEGER NOT NULL DEFAULT 0,
    transports TEXT NOT NULL DEFAULT '[]',
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_webauthn_credentials_user_id
    ON webauthn_credentials(user_id);

CREATE TABLE IF NOT EXISTS webauthn_user_handles (
    user_id INTEGER PRIMARY KEY,
    handle TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS webauthn_challenges (
    id TEXT PRIMARY KEY,
    purpose TEXT NOT NULL,
    user_id INTEGER,
    challenge TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
"""


class PasskeyError(Exception):
    """A ceremony failed. ``message`` is safe to show to the user."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def ensure_schema(conn) -> None:
    conn.executescript(SCHEMA)


# --- configuration ---------------------------------------------------------


def rp_id() -> str:
    return str(os.environ.get("MW_WEBAUTHN_RP_ID") or "localhost").strip()


def expected_origins() -> list[str]:
    """Origins a ceremony may come from. Comma-separated in the env var, so
    production can accept both ``https://bhabit.net`` and a ``www`` alias."""
    raw = str(os.environ.get("MW_WEBAUTHN_ORIGIN") or "http://localhost:5173")
    origins = [part.strip().rstrip("/") for part in raw.split(",") if part.strip()]
    return origins or ["http://localhost:5173"]


# --- time helpers ----------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


# --- challenges ------------------------------------------------------------


def purge_expired_challenges(conn, *, now: datetime | None = None) -> int:
    cursor = conn.execute(
        "DELETE FROM webauthn_challenges WHERE expires_at < ?",
        (_iso(now or _now()),),
    )
    return int(cursor.rowcount or 0)


def _store_challenge(conn, purpose, user_id, challenge: bytes, *, now=None) -> str:
    moment = now or _now()
    challenge_id = secrets.token_urlsafe(24)
    conn.execute(
        """
        INSERT INTO webauthn_challenges (id, purpose, user_id, challenge, created_at, expires_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            challenge_id,
            purpose,
            user_id,
            bytes_to_base64url(challenge),
            _iso(moment),
            _iso(moment + timedelta(seconds=CHALLENGE_TTL_SECONDS)),
        ),
    )
    return challenge_id


def consume_challenge(conn, challenge_id, purpose, *, user_id=None, now=None) -> bytes:
    """Delete a challenge and return its bytes if it is still usable.

    The row is deleted before any check, so an expired or mismatched
    challenge is also gone afterwards and can never be retried.
    """
    if not challenge_id:
        raise PasskeyError("No passkey request is in progress. Start again.")
    row = conn.execute(
        "SELECT purpose, user_id, challenge, expires_at FROM webauthn_challenges WHERE id = ?",
        (str(challenge_id),),
    ).fetchone()
    conn.execute("DELETE FROM webauthn_challenges WHERE id = ?", (str(challenge_id),))
    if not row or row["purpose"] != purpose:
        raise PasskeyError("This passkey request was already used or is unknown. Start again.")
    if purpose == PURPOSE_REGISTER and row["user_id"] != user_id:
        raise PasskeyError("This passkey request belongs to another session. Start again.")
    expires = _parse(row["expires_at"])
    if not expires or (now or _now()) >= expires:
        raise PasskeyError("This passkey request expired. Start again.")
    return webauthn.base64url_to_bytes(row["challenge"])


# --- user handles and credentials -----------------------------------------


def user_handle(conn, user_id: int, *, create: bool = True):
    row = conn.execute(
        "SELECT handle FROM webauthn_user_handles WHERE user_id = ?", (user_id,)
    ).fetchone()
    if row:
        return row["handle"]
    if not create:
        return None
    handle = bytes_to_base64url(secrets.token_bytes(32))
    conn.execute(
        "INSERT INTO webauthn_user_handles (user_id, handle, created_at) VALUES (?, ?, ?)",
        (user_id, handle, _iso(_now())),
    )
    return handle


def _transports(raw) -> list[str]:
    try:
        values = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [str(v) for v in values if isinstance(v, str)]


def _descriptor(row) -> PublicKeyCredentialDescriptor:
    transports = []
    for value in _transports(row["transports"]):
        try:
            transports.append(AuthenticatorTransport(value))
        except ValueError:
            continue
    return PublicKeyCredentialDescriptor(
        id=webauthn.base64url_to_bytes(row["credential_id"]),
        transports=transports or None,
    )


def list_credentials(conn, user_id: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, name, transports, created_at, last_used_at
        FROM webauthn_credentials
        WHERE user_id = ?
        ORDER BY created_at, id
        """,
        (user_id,),
    ).fetchall()
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "transports": _transports(row["transports"]),
            "createdAt": row["created_at"],
            "lastUsedAt": row["last_used_at"],
        }
        for row in rows
    ]


def delete_credential(conn, user_id: int, passkey_id: int) -> bool:
    """Delete one of the user's own passkeys. Another user's id is a no-op."""
    cursor = conn.execute(
        "DELETE FROM webauthn_credentials WHERE id = ? AND user_id = ?",
        (passkey_id, user_id),
    )
    return bool(cursor.rowcount)


def _canonical_b64url(value) -> str:
    """Re-encode a base64url string so padding differences cannot cause a
    lookup miss. Returns "" for anything that does not decode."""
    if not isinstance(value, str) or not value:
        return ""
    try:
        return bytes_to_base64url(webauthn.base64url_to_bytes(value))
    except (TypeError, ValueError):
        return ""


def _clean_name(raw) -> str:
    name = " ".join(str(raw or "").split())[:MAX_NAME_LENGTH]
    return name or "Passkey"


# --- registration ----------------------------------------------------------


def begin_registration(conn, user) -> tuple[str, str]:
    """Return ``(challenge_id, options_json)`` for a signed-in user."""
    user_id = int(user["id"])
    existing = conn.execute(
        "SELECT credential_id, transports FROM webauthn_credentials WHERE user_id = ?",
        (user_id,),
    ).fetchall()
    if len(existing) >= MAX_PASSKEYS_PER_USER:
        raise PasskeyError("This account already has the maximum number of passkeys.")

    handle = user_handle(conn, user_id)
    options = webauthn.generate_registration_options(
        rp_id=rp_id(),
        rp_name=RP_NAME,
        user_id=webauthn.base64url_to_bytes(handle),
        user_name=user["email"],
        user_display_name=user["display_name"] or user["email"],
        timeout=CEREMONY_TIMEOUT_MS,
        # Discoverable credentials let the login page offer passkeys without
        # asking for an email first. User verification (PIN, fingerprint,
        # face) is what makes a passkey a full replacement for a password.
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[_descriptor(row) for row in existing],
    )
    challenge_id = _store_challenge(conn, PURPOSE_REGISTER, user_id, options.challenge)
    return challenge_id, options_to_json(options)


def finish_registration(conn, user_id: int, challenge_id, credential, name) -> dict:
    challenge = consume_challenge(conn, challenge_id, PURPOSE_REGISTER, user_id=user_id)
    if not credential:
        raise PasskeyError("The browser did not return a passkey.")
    try:
        verified = webauthn.verify_registration_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=rp_id(),
            expected_origin=expected_origins(),
            require_user_verification=True,
        )
    except WebAuthnException as exc:
        raise PasskeyError("The passkey could not be verified.") from exc

    credential_id = bytes_to_base64url(verified.credential_id)
    if conn.execute(
        "SELECT 1 FROM webauthn_credentials WHERE credential_id = ?", (credential_id,)
    ).fetchone():
        raise PasskeyError("This passkey is already registered.", status=409)

    transports = []
    if isinstance(credential, dict):
        raw = (credential.get("response") or {}).get("transports")
        if isinstance(raw, list):
            transports = [str(v) for v in raw if isinstance(v, str)][:10]

    now = _iso(_now())
    cursor = conn.execute(
        """
        INSERT INTO webauthn_credentials
            (user_id, credential_id, public_key, sign_count, transports, name, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_id,
            credential_id,
            verified.credential_public_key,
            int(verified.sign_count or 0),
            json.dumps(transports),
            _clean_name(name),
            now,
        ),
    )
    passkey_id = cursor.lastrowid
    return next(
        item for item in list_credentials(conn, user_id) if item["id"] == passkey_id
    )


# --- authentication --------------------------------------------------------


def begin_login(conn) -> tuple[str, str]:
    """Return ``(challenge_id, options_json)``. No account is named: the
    browser offers whichever discoverable passkeys it holds for this site."""
    options = webauthn.generate_authentication_options(
        rp_id=rp_id(),
        timeout=CEREMONY_TIMEOUT_MS,
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    challenge_id = _store_challenge(conn, PURPOSE_LOGIN, None, options.challenge)
    return challenge_id, options_to_json(options)


def finish_login(conn, challenge_id, credential) -> int:
    """Verify an assertion and return the user id it signs in."""
    challenge = consume_challenge(conn, challenge_id, PURPOSE_LOGIN)
    if not isinstance(credential, dict):
        raise PasskeyError("The browser did not return a passkey.")

    raw_id = _canonical_b64url(credential.get("rawId") or credential.get("id"))
    row = conn.execute(
        """
        SELECT id, user_id, public_key, sign_count
        FROM webauthn_credentials
        WHERE credential_id = ?
        """,
        (raw_id,),
    ).fetchone() if raw_id else None
    if not row:
        # Same message as a failed signature, so a probe learns nothing.
        raise PasskeyError("That passkey was not recognised.", status=401)

    # Discoverable credentials return the user handle they were created
    # with. If it is present it must match the credential's owner.
    returned_handle = (credential.get("response") or {}).get("userHandle")
    if returned_handle:
        expected_handle = user_handle(conn, row["user_id"], create=False)
        if not expected_handle or _canonical_b64url(returned_handle) != expected_handle:
            raise PasskeyError("That passkey was not recognised.", status=401)

    try:
        verified = webauthn.verify_authentication_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=rp_id(),
            expected_origin=expected_origins(),
            credential_public_key=row["public_key"],
            credential_current_sign_count=int(row["sign_count"] or 0),
            require_user_verification=True,
        )
    except WebAuthnException as exc:
        raise PasskeyError("That passkey was not recognised.", status=401) from exc

    conn.execute(
        "UPDATE webauthn_credentials SET sign_count = ?, last_used_at = ? WHERE id = ?",
        (int(verified.new_sign_count or 0), _iso(_now()), row["id"]),
    )
    return int(row["user_id"])
