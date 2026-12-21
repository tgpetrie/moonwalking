"""Sign in with Google, GitHub and Apple.

Protocol and storage for social sign-in. Route handlers and account creation
live in watchlist.py, which owns the users table; this module only knows about
providers, pending flows and the identities linked to an account.

Flow (authorization code):

1. ``begin_flow`` stores a pending row (state, PKCE verifier, nonce, intent)
   and returns the provider's authorize URL. The row id goes into the signed
   Flask session, so the callback only completes in the browser that started.
2. The provider redirects back with ``code`` and ``state``. ``consume_flow``
   deletes the row (single use) and checks provider, state and expiry.
3. ``fetch_identity`` exchanges the code at the provider's token endpoint and
   returns the provider's stable user id, email and whether the provider says
   that email is verified.

PKCE (S256) is used for Google and GitHub. Apple does not advertise PKCE in
its discovery document, so Apple relies on state plus an id_token nonce.

ID tokens are not signature-checked: they come straight from the provider's
token endpoint over TLS in exchange for our client secret, which OpenID
Connect Core 3.1.3.7 allows in place of the signature check. Issuer,
audience, expiry and nonce are still verified.

Configuration comes from the environment and is read on every call, so a
provider whose variables are missing simply does not appear.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import requests

PROVIDERS = ("google", "github", "apple")
PROVIDER_LABELS = {"google": "Google", "github": "GitHub", "apple": "Apple"}

INTENT_LOGIN = "login"
INTENT_LINK = "link"

FLOW_TTL_SECONDS = 10 * 60
HTTP_TIMEOUT_SECONDS = 10
# Allowed clock difference when checking id_token exp/iat.
CLOCK_LEEWAY_SECONDS = 120

GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")

GITHUB_AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"
GITHUB_USER_URL = "https://api.github.com/user"
GITHUB_EMAILS_URL = "https://api.github.com/user/emails"

APPLE_AUTHORIZE_URL = "https://appleid.apple.com/auth/authorize"
APPLE_TOKEN_URL = "https://appleid.apple.com/auth/token"
APPLE_ISSUER = "https://appleid.apple.com"

SCHEMA = """
CREATE TABLE IF NOT EXISTS oauth_pending_flows (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    state TEXT NOT NULL,
    intent TEXT NOT NULL,
    user_id INTEGER,
    code_verifier TEXT,
    nonce TEXT,
    next_path TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_identities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    subject TEXT NOT NULL,
    email TEXT,
    email_verified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_login_at TEXT,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
    UNIQUE(provider, subject),
    UNIQUE(user_id, provider)
);

CREATE INDEX IF NOT EXISTS idx_user_identities_user_id ON user_identities(user_id);
"""


class SocialAuthError(Exception):
    """A flow failed. ``code`` is a short machine-readable reason for the UI."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


@dataclass(frozen=True)
class Identity:
    provider: str
    subject: str
    email: str | None
    email_verified: bool
    name: str | None


# --- configuration -----------------------------------------------------------


def _env(name: str) -> str:
    return str(os.environ.get(name) or "").strip()


def _crypto_available() -> bool:
    try:
        import cryptography  # noqa: F401
    except ImportError:
        return False
    return True


def provider_config(provider: str) -> dict | None:
    """Settings for one provider, or None when it is not fully configured."""
    if provider == "google":
        cfg = {
            "client_id": _env("MW_OAUTH_GOOGLE_CLIENT_ID"),
            "client_secret": _env("MW_OAUTH_GOOGLE_CLIENT_SECRET"),
        }
    elif provider == "github":
        cfg = {
            "client_id": _env("MW_OAUTH_GITHUB_CLIENT_ID"),
            "client_secret": _env("MW_OAUTH_GITHUB_CLIENT_SECRET"),
        }
    elif provider == "apple":
        cfg = {
            "client_id": _env("MW_OAUTH_APPLE_CLIENT_ID"),
            "team_id": _env("MW_OAUTH_APPLE_TEAM_ID"),
            "key_id": _env("MW_OAUTH_APPLE_KEY_ID"),
            "private_key_path": _env("MW_OAUTH_APPLE_PRIVATE_KEY_PATH"),
            "private_key": str(os.environ.get("MW_OAUTH_APPLE_PRIVATE_KEY") or ""),
        }
        if not (cfg["private_key_path"] or cfg["private_key"].strip()):
            return None
        if not _crypto_available():
            return None
    else:
        return None
    required = [k for k in ("client_id", "client_secret", "team_id", "key_id") if k in cfg]
    if not all(cfg[k] for k in required):
        return None
    return cfg


def configured_providers() -> list[str]:
    return [name for name in PROVIDERS if provider_config(name)]


def redirect_base_url() -> str:
    base = _env("MW_OAUTH_REDIRECT_BASE_URL") or _env("MW_APP_BASE_URL") or "http://127.0.0.1:5173"
    return base.rstrip("/")


def redirect_uri(provider: str) -> str:
    return f"{redirect_base_url()}/api/auth/oauth/{provider}/callback"


# --- helpers -----------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padded = text + "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def pkce_challenge(verifier: str) -> str:
    return _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def safe_next_path(raw, default: str) -> str:
    """Only same-site absolute paths, so the callback is never an open redirect."""
    value = str(raw or "").strip()
    if (
        not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or any(ord(ch) < 32 for ch in value)
        or len(value) > 300
    ):
        return default
    return value


def _truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() == "true"


# --- pending flows -----------------------------------------------------------


def ensure_schema(conn) -> None:
    conn.executescript(SCHEMA)


def purge_expired_flows(conn, *, now: datetime | None = None) -> None:
    conn.execute(
        "DELETE FROM oauth_pending_flows WHERE expires_at < ?", (_iso(now or _now()),)
    )


def begin_flow(
    conn,
    provider: str,
    *,
    intent: str,
    user_id: int | None = None,
    next_path: str | None = None,
    now: datetime | None = None,
) -> tuple[str, str]:
    """Store a pending flow and return (flow_id, authorize_url)."""
    cfg = provider_config(provider)
    if not cfg:
        raise SocialAuthError("not_configured", "That sign-in option is not available.")
    if intent not in (INTENT_LOGIN, INTENT_LINK):
        raise SocialAuthError("bad_request", "Unknown sign-in intent.")

    now = now or _now()
    flow_id = secrets.token_urlsafe(24)
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(24) if provider in ("google", "apple") else None
    verifier = secrets.token_urlsafe(64) if provider in ("google", "github") else None

    conn.execute(
        """
        INSERT INTO oauth_pending_flows
            (id, provider, state, intent, user_id, code_verifier, nonce, next_path,
             created_at, expires_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            flow_id,
            provider,
            state,
            intent,
            user_id,
            verifier,
            nonce,
            next_path,
            _iso(now),
            _iso(now + timedelta(seconds=FLOW_TTL_SECONDS)),
        ),
    )

    params = {
        "client_id": cfg["client_id"],
        "redirect_uri": redirect_uri(provider),
        "response_type": "code",
        "state": state,
    }
    if provider == "google":
        params.update(
            {
                "scope": "openid email profile",
                "nonce": nonce,
                "prompt": "select_account",
                "code_challenge": pkce_challenge(verifier),
                "code_challenge_method": "S256",
            }
        )
        base = GOOGLE_AUTHORIZE_URL
    elif provider == "github":
        params.update(
            {
                "scope": "read:user user:email",
                "allow_signup": "true",
                "code_challenge": pkce_challenge(verifier),
                "code_challenge_method": "S256",
            }
        )
        base = GITHUB_AUTHORIZE_URL
    else:
        # Apple returns name/email only with form_post, as a cross-site POST.
        params.update({"scope": "name email", "response_mode": "form_post", "nonce": nonce})
        base = APPLE_AUTHORIZE_URL
    return flow_id, f"{base}?{urlencode(params)}"


def consume_flow(conn, flow_id, provider: str, state, *, now: datetime | None = None) -> dict:
    """Delete and return the pending flow, or raise if it does not match.

    The row is deleted before any check, so a state value is never usable twice.
    """
    if not flow_id or not state:
        raise SocialAuthError("state_mismatch", "This sign-in link has expired. Try again.")
    row = conn.execute(
        "SELECT * FROM oauth_pending_flows WHERE id = ?", (str(flow_id),)
    ).fetchone()
    conn.execute("DELETE FROM oauth_pending_flows WHERE id = ?", (str(flow_id),))
    if not row:
        raise SocialAuthError("state_mismatch", "This sign-in link has expired. Try again.")
    if row["provider"] != provider or not hmac.compare_digest(
        str(row["state"]).encode(), str(state).encode()
    ):
        raise SocialAuthError("state_mismatch", "This sign-in link has expired. Try again.")
    expires = _parse_iso(row["expires_at"])
    if not expires or expires < (now or _now()):
        raise SocialAuthError("state_mismatch", "This sign-in link has expired. Try again.")
    return dict(row)


# --- provider exchange -------------------------------------------------------


def _http_post(url: str, *, data: dict, headers: dict | None = None) -> dict:
    response = requests.post(url, data=data, headers=headers or {}, timeout=HTTP_TIMEOUT_SECONDS)
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code >= 400:
        raise SocialAuthError("provider_error", "The provider refused the sign-in.")
    return payload if isinstance(payload, (dict, list)) else {}


def _http_get(url: str, *, headers: dict | None = None):
    response = requests.get(url, headers=headers or {}, timeout=HTTP_TIMEOUT_SECONDS)
    if response.status_code >= 400:
        raise SocialAuthError("provider_error", "The provider refused the sign-in.")
    try:
        return response.json()
    except ValueError:
        return {}


def decode_id_token(token, *, issuers, audience: str, nonce: str | None, now=None) -> dict:
    """Read and check the claims of an id_token received from a token endpoint."""
    try:
        _header, payload, _signature = str(token).split(".")
        claims = json.loads(_b64url_decode(payload))
    except (ValueError, TypeError):
        raise SocialAuthError("provider_error", "The provider sent an unreadable token.")
    if not isinstance(claims, dict):
        raise SocialAuthError("provider_error", "The provider sent an unreadable token.")

    now_ts = time.time() if now is None else now
    if claims.get("iss") not in issuers:
        raise SocialAuthError("provider_error", "The token came from an unexpected issuer.")
    aud = claims.get("aud")
    audiences = aud if isinstance(aud, list) else [aud]
    if audience not in audiences:
        raise SocialAuthError("provider_error", "The token was issued for another app.")
    if len(audiences) > 1 and claims.get("azp") != audience:
        raise SocialAuthError("provider_error", "The token was issued for another app.")
    try:
        exp = float(claims.get("exp"))
    except (TypeError, ValueError):
        raise SocialAuthError("provider_error", "The token has no expiry.")
    if exp < now_ts - CLOCK_LEEWAY_SECONDS:
        raise SocialAuthError("provider_error", "The token has expired.")
    iat = claims.get("iat")
    if iat is not None:
        try:
            if float(iat) > now_ts + CLOCK_LEEWAY_SECONDS:
                raise SocialAuthError("provider_error", "The token is from the future.")
        except (TypeError, ValueError):
            raise SocialAuthError("provider_error", "The token is unreadable.")
    if nonce is not None and not hmac.compare_digest(
        str(claims.get("nonce") or "").encode(), str(nonce).encode()
    ):
        raise SocialAuthError("state_mismatch", "This sign-in link has expired. Try again.")
    if not claims.get("sub"):
        raise SocialAuthError("provider_error", "The token has no user id.")
    return claims


def _load_apple_private_key(cfg: dict) -> str:
    path = cfg.get("private_key_path")
    if path:
        with open(os.path.expanduser(path), "r", encoding="utf-8") as handle:
            return handle.read()
    # .env files often hold a PEM on one line with literal "\n" sequences.
    return cfg.get("private_key", "").replace("\\n", "\n").strip() + "\n"


def apple_client_secret(cfg: dict, *, now: int | None = None) -> str:
    """Apple's client secret: an ES256 JWT signed with the Sign in with Apple key.

    ES256 (P-256, SHA-256) is the only algorithm Apple accepts here.
    """
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    issued = int(time.time() if now is None else now)
    header = {"alg": "ES256", "kid": cfg["key_id"]}
    payload = {
        "iss": cfg["team_id"],
        "iat": issued,
        "exp": issued + 300,
        "aud": APPLE_ISSUER,
        "sub": cfg["client_id"],
    }
    signing_input = (
        _b64url(json.dumps(header, separators=(",", ":")).encode())
        + "."
        + _b64url(json.dumps(payload, separators=(",", ":")).encode())
    )
    key = serialization.load_pem_private_key(
        _load_apple_private_key(cfg).encode(), password=None
    )
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise SocialAuthError("not_configured", "The Apple key is not an EC key.")
    der = key.sign(signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    signature = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{signing_input}.{_b64url(signature)}"


def _apple_name(user_json) -> str | None:
    """Apple sends the person's name once, on first consent, as a JSON form field."""
    if not user_json:
        return None
    try:
        data = json.loads(user_json) if isinstance(user_json, str) else user_json
        name = data.get("name") or {}
        parts = [str(name.get("firstName") or "").strip(), str(name.get("lastName") or "").strip()]
    except (ValueError, TypeError, AttributeError):
        return None
    joined = " ".join(p for p in parts if p)
    return joined[:120] or None


def fetch_identity(provider: str, flow: dict, code, *, apple_user=None) -> Identity:
    cfg = provider_config(provider)
    if not cfg:
        raise SocialAuthError("not_configured", "That sign-in option is not available.")
    if not code:
        raise SocialAuthError("provider_error", "The provider did not return a code.")

    if provider == "google":
        tokens = _http_post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": cfg["client_id"],
                "client_secret": cfg["client_secret"],
                "redirect_uri": redirect_uri(provider),
                "grant_type": "authorization_code",
                "code_verifier": flow.get("code_verifier") or "",
            },
        )
        claims = decode_id_token(
            tokens.get("id_token"),
            issuers=GOOGLE_ISSUERS,
            audience=cfg["client_id"],
            nonce=flow.get("nonce"),
        )
        return Identity(
            provider="google",
            subject=str(claims["sub"]),
            email=claims.get("email"),
            email_verified=_truthy(claims.get("email_verified")),
            name=claims.get("name"),
        )

    if provider == "github":
        tokens = _http_post(
            GITHUB_TOKEN_URL,
            data={
                "client_id": cfg["client_id"],
                "client_secret": cfg["client_secret"],
                "code": code,
                "redirect_uri": redirect_uri(provider),
                "code_verifier": flow.get("code_verifier") or "",
            },
            headers={"Accept": "application/json"},
        )
        access_token = tokens.get("access_token") if isinstance(tokens, dict) else None
        if not access_token:
            raise SocialAuthError("provider_error", "GitHub refused the sign-in.")
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        user = _http_get(GITHUB_USER_URL, headers=headers) or {}
        if not isinstance(user, dict) or not user.get("id"):
            raise SocialAuthError("provider_error", "GitHub did not return a user.")
        emails = _http_get(GITHUB_EMAILS_URL, headers=headers) or []
        primary = next(
            (e for e in emails if isinstance(e, dict) and e.get("primary")), None
        ) if isinstance(emails, list) else None
        return Identity(
            provider="github",
            subject=str(user["id"]),
            email=(primary or {}).get("email"),
            email_verified=bool(primary and primary.get("verified") is True),
            name=user.get("name") or user.get("login"),
        )

    if provider == "apple":
        tokens = _http_post(
            APPLE_TOKEN_URL,
            data={
                "client_id": cfg["client_id"],
                "client_secret": apple_client_secret(cfg),
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri(provider),
            },
        )
        claims = decode_id_token(
            tokens.get("id_token"),
            issuers=(APPLE_ISSUER,),
            audience=cfg["client_id"],
            nonce=flow.get("nonce"),
        )
        return Identity(
            provider="apple",
            subject=str(claims["sub"]),
            email=claims.get("email"),
            email_verified=_truthy(claims.get("email_verified")),
            name=_apple_name(apple_user),
        )

    raise SocialAuthError("not_configured", "That sign-in option is not available.")


# --- linked identities -------------------------------------------------------


def identity_by_subject(conn, provider: str, subject: str):
    return conn.execute(
        "SELECT * FROM user_identities WHERE provider = ? AND subject = ?",
        (provider, subject),
    ).fetchone()


def identity_for_user(conn, user_id: int, provider: str):
    return conn.execute(
        "SELECT * FROM user_identities WHERE user_id = ? AND provider = ?",
        (user_id, provider),
    ).fetchone()


def link_identity(conn, user_id: int, identity: Identity, *, now: datetime | None = None) -> None:
    stamp = _iso(now or _now())
    conn.execute(
        """
        INSERT INTO user_identities
            (user_id, provider, subject, email, email_verified, created_at, last_login_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_id,
            identity.provider,
            identity.subject,
            identity.email,
            1 if identity.email_verified else 0,
            stamp,
            stamp,
        ),
    )


def touch_identity(conn, identity_id: int, identity: Identity) -> None:
    conn.execute(
        """
        UPDATE user_identities
        SET last_login_at = ?, email = ?, email_verified = ?
        WHERE id = ?
        """,
        (_iso(_now()), identity.email, 1 if identity.email_verified else 0, identity_id),
    )


def list_identities(conn, user_id: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT provider, email, created_at, last_login_at
        FROM user_identities
        WHERE user_id = ?
        ORDER BY created_at ASC
        """,
        (user_id,),
    ).fetchall()
    return [
        {
            "provider": row["provider"],
            "label": PROVIDER_LABELS.get(row["provider"], row["provider"]),
            "email": row["email"],
            "linkedAt": row["created_at"],
            "lastUsedAt": row["last_login_at"],
        }
        for row in rows
    ]


def unlink_identity(conn, user_id: int, provider: str) -> bool:
    cursor = conn.execute(
        "DELETE FROM user_identities WHERE user_id = ? AND provider = ?",
        (user_id, provider),
    )
    return cursor.rowcount > 0
