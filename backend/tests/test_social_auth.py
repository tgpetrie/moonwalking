"""Social sign-in (Google, GitHub, Apple) with the providers mocked.

Covers the state check, PKCE, id_token checks, which account an identity
lands in (verified-email linking only), linking from Settings and unlinking
without losing the last way in.
"""

import base64
import json
import os
import sys
import time
from urllib.parse import parse_qs, urlparse

import pytest
from flask import Flask

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import auth_rate_limit
import mailer
import social_auth
import watchlist

GOOGLE_ID = "google-client.apps.example"
GITHUB_ID = "github-client"
APPLE_ID = "net.bhabit.signin"


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _id_token(**claims):
    header = _b64(json.dumps({"alg": "RS256", "kid": "k"}).encode())
    payload = _b64(json.dumps(claims).encode())
    return f"{header}.{payload}.c2ln"


@pytest.fixture
def apple_key(tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    path = tmp_path / "AuthKey_TEST.p8"
    path.write_bytes(pem)
    return key, path


@pytest.fixture
def providers_env(monkeypatch, apple_key):
    for name in list(os.environ):
        if name.startswith("MW_OAUTH_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MW_APP_BASE_URL", "https://bhabit.test")
    monkeypatch.setenv("MW_OAUTH_GOOGLE_CLIENT_ID", GOOGLE_ID)
    monkeypatch.setenv("MW_OAUTH_GOOGLE_CLIENT_SECRET", "g-secret")  # pragma: allowlist secret
    monkeypatch.setenv("MW_OAUTH_GITHUB_CLIENT_ID", GITHUB_ID)
    monkeypatch.setenv("MW_OAUTH_GITHUB_CLIENT_SECRET", "gh-secret")  # pragma: allowlist secret
    monkeypatch.setenv("MW_OAUTH_APPLE_CLIENT_ID", APPLE_ID)
    monkeypatch.setenv("MW_OAUTH_APPLE_TEAM_ID", "TEAM123456")
    monkeypatch.setenv("MW_OAUTH_APPLE_KEY_ID", "KEY1234567")
    monkeypatch.setenv("MW_OAUTH_APPLE_PRIVATE_KEY_PATH", str(apple_key[1]))
    monkeypatch.delenv("COINBASE_PORTFOLIO_OWNER_EMAIL", raising=False)


@pytest.fixture
def client(tmp_path, monkeypatch, providers_env):
    monkeypatch.setattr(watchlist, "_WATCHLIST_DB_PATH", tmp_path / "wl.sqlite")
    watchlist._ensure_watchlist_schema()
    auth_rate_limit.limiter.reset()

    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test-key"  # pragma: allowlist secret
    app.config["TESTING"] = True
    app.register_blueprint(watchlist.watchlist_bp)
    with app.test_client() as test_client:
        yield test_client


@pytest.fixture
def sent(monkeypatch):
    outbox = []
    monkeypatch.setattr(mailer, "send_email", lambda **kwargs: outbox.append(kwargs))
    return outbox


class FakeProvider:
    """Stands in for the providers' token and user endpoints."""

    def __init__(self, monkeypatch):
        self.posts = []
        self.google_claims = {}
        self.apple_claims = {}
        self.github_user = {"id": 4242, "login": "octo", "name": "Octo Cat"}
        self.github_emails = [{"email": "octo@example.com", "primary": True, "verified": True}]
        monkeypatch.setattr(social_auth, "_http_post", self.post)
        monkeypatch.setattr(social_auth, "_http_get", self.get)

    def post(self, url, *, data, headers=None):
        self.posts.append((url, dict(data)))
        if url == social_auth.GOOGLE_TOKEN_URL:
            return {"access_token": "at", "id_token": _id_token(**self.google_claims)}
        if url == social_auth.APPLE_TOKEN_URL:
            return {"access_token": "at", "id_token": _id_token(**self.apple_claims)}
        if url == social_auth.GITHUB_TOKEN_URL:
            return {"access_token": "gh-token", "token_type": "bearer"}
        raise AssertionError(url)

    def get(self, url, *, headers=None):
        assert headers["Authorization"] == "Bearer gh-token"
        if url == social_auth.GITHUB_USER_URL:
            return self.github_user
        if url == social_auth.GITHUB_EMAILS_URL:
            return self.github_emails
        raise AssertionError(url)


@pytest.fixture
def fake(monkeypatch):
    return FakeProvider(monkeypatch)


def _start(client, provider, intent="login", next_path=None):
    body = {"intent": intent}
    if next_path:
        body["next"] = next_path
    response = client.post(f"/api/auth/oauth/{provider}/start", json=body)
    assert response.status_code == 200, response.get_json()
    query = parse_qs(urlparse(response.get_json()["url"]).query)
    return {key: values[0] for key, values in query.items()}


def _google_claims(params, **overrides):
    claims = {
        "iss": "https://accounts.google.com",
        "aud": GOOGLE_ID,
        "sub": "google-sub-1",
        "email": "person@example.com",
        "email_verified": True,
        "name": "Pat Person",
        "nonce": params["nonce"],
        "iat": int(time.time()),
        "exp": int(time.time()) + 600,
    }
    claims.update(overrides)
    return claims


def _callback(client, provider, params, code="auth-code", **extra):
    query = {"code": code, "state": params["state"], **extra}
    return client.get(f"/api/auth/oauth/{provider}/callback", query_string=query)


def _location(response):
    parsed = urlparse(response.headers["Location"])
    return parsed.path, {k: v[0] for k, v in parse_qs(parsed.query).items()}


def _signup(client, email="person@example.com", password="original-pw"):  # pragma: allowlist secret
    response = client.post(
        "/api/auth/signup", json={"name": "Pat", "email": email, "password": password}
    )
    assert response.status_code == 201
    return response.get_json()["user"]


def _session_user(client):
    return client.get("/api/auth/session").get_json()


def _identity_rows():
    conn = watchlist._db_connect()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM user_identities").fetchall()]
    finally:
        conn.close()


def _user_count():
    conn = watchlist._db_connect()
    try:
        return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    finally:
        conn.close()


# --- configuration -----------------------------------------------------------


def test_only_configured_providers_are_listed(client, monkeypatch):
    listed = client.get("/api/auth/oauth/providers").get_json()["providers"]
    assert [p["id"] for p in listed] == ["google", "github", "apple"]

    monkeypatch.delenv("MW_OAUTH_GITHUB_CLIENT_SECRET")
    monkeypatch.delenv("MW_OAUTH_APPLE_PRIVATE_KEY_PATH")
    listed = client.get("/api/auth/oauth/providers").get_json()["providers"]
    assert [p["id"] for p in listed] == ["google"]


def test_start_for_unconfigured_provider_is_refused(client, monkeypatch):
    monkeypatch.delenv("MW_OAUTH_GOOGLE_CLIENT_ID")
    response = client.post("/api/auth/oauth/google/start", json={"intent": "login"})
    assert response.status_code == 503


def test_unknown_provider_404(client):
    assert client.post("/api/auth/oauth/myspace/start", json={}).status_code == 404
    assert client.get("/api/auth/oauth/myspace/callback").status_code == 404


def test_start_builds_pkce_state_and_nonce(client):
    params = _start(client, "google")
    assert params["redirect_uri"] == "https://bhabit.test/api/auth/oauth/google/callback"
    assert params["code_challenge_method"] == "S256"
    assert len(params["state"]) >= 32
    assert params["nonce"]
    assert params["client_id"] == GOOGLE_ID

    gh = _start(client, "github")
    assert gh["code_challenge_method"] == "S256"
    assert "user:email" in gh["scope"]

    apple = _start(client, "apple")
    assert apple["response_mode"] == "form_post"
    assert apple["nonce"]


def test_link_intent_requires_sign_in(client):
    response = client.post("/api/auth/oauth/github/start", json={"intent": "link"})
    assert response.status_code == 401


# --- state check -------------------------------------------------------------


def test_state_mismatch_is_rejected(client, fake):
    params = _start(client, "google")
    fake.google_claims = _google_claims(params)

    response = _callback(client, "google", {"state": "forged-state"})

    assert response.status_code == 302
    assert _location(response) == ("/login", {"oauth_error": "state_mismatch"})
    assert fake.posts == []  # never reached the token endpoint
    assert _session_user(client)["authenticated"] is False
    assert _user_count() == 0


def test_state_is_single_use(client, fake):
    params = _start(client, "google")
    fake.google_claims = _google_claims(params)
    # A wrong state burns the pending flow; the right one cannot follow it.
    _callback(client, "google", {"state": "forged-state"})
    replay = _callback(client, "google", params)
    assert _location(replay)[1]["oauth_error"] == "state_mismatch"
    assert _user_count() == 0


def test_callback_in_another_browser_is_rejected(client, fake):
    params = _start(client, "google")
    fake.google_claims = _google_claims(params)
    with client.session_transaction() as sess:
        sess.pop(watchlist._SESSION_OAUTH_FLOW_KEY)
    response = _callback(client, "google", params)
    assert _location(response)[1]["oauth_error"] == "state_mismatch"
    assert _user_count() == 0


def test_flow_for_another_provider_is_rejected(client, fake):
    params = _start(client, "google")
    response = _callback(client, "github", params)
    assert _location(response)[1]["oauth_error"] == "state_mismatch"


def test_expired_flow_is_rejected(client, fake):
    params = _start(client, "google")
    fake.google_claims = _google_claims(params)
    conn = watchlist._db_connect()
    conn.execute("UPDATE oauth_pending_flows SET expires_at = '2000-01-01T00:00:00Z'")
    conn.commit()
    conn.close()
    response = _callback(client, "google", params)
    assert _location(response)[1]["oauth_error"] == "state_mismatch"


def test_provider_cancel_is_reported(client, fake):
    params = _start(client, "google")
    response = client.get(
        "/api/auth/oauth/google/callback",
        query_string={"state": params["state"], "error": "access_denied"},
    )
    assert _location(response) == ("/login", {"oauth_error": "cancelled"})


# --- id_token checks ---------------------------------------------------------


def test_nonce_mismatch_is_rejected(client, fake):
    params = _start(client, "google")
    fake.google_claims = _google_claims(params, nonce="other-nonce")
    response = _callback(client, "google", params)
    assert _location(response)[1]["oauth_error"] == "state_mismatch"
    assert _user_count() == 0


def test_token_for_another_app_is_rejected(client, fake):
    params = _start(client, "google")
    fake.google_claims = _google_claims(params, aud="someone-else")
    response = _callback(client, "google", params)
    assert _location(response)[1]["oauth_error"] == "provider_error"
    assert _user_count() == 0


def test_expired_token_is_rejected(client, fake):
    params = _start(client, "google")
    fake.google_claims = _google_claims(params, exp=int(time.time()) - 3600)
    response = _callback(client, "google", params)
    assert _location(response)[1]["oauth_error"] == "provider_error"


def test_pkce_verifier_matches_challenge(client, fake):
    params = _start(client, "google")
    fake.google_claims = _google_claims(params)
    _callback(client, "google", params)
    url, data = fake.posts[0]
    assert url == social_auth.GOOGLE_TOKEN_URL
    assert social_auth.pkce_challenge(data["code_verifier"]) == params["code_challenge"]
    assert data["redirect_uri"] == params["redirect_uri"]


# --- account resolution ------------------------------------------------------


def test_new_verified_google_user_gets_an_account(client, fake, sent):
    params = _start(client, "google", next_path="/app/watchlists")
    fake.google_claims = _google_claims(params)

    response = _callback(client, "google", params)

    assert _location(response) == ("/app/watchlists", {})
    session = _session_user(client)
    assert session["authenticated"] is True
    assert session["user"]["email"] == "person@example.com"
    assert session["user"]["name"] == "Pat Person"
    assert session["watchlists"], "default watchlist seeded"
    linked = client.get("/api/auth/identities").get_json()
    assert linked["hasPassword"] is False
    assert [i["provider"] for i in linked["identities"]] == ["google"]
    assert sent == []  # nothing pre-existing to warn


def test_verified_email_links_to_existing_account(client, fake, sent):
    user = _signup(client)
    client.post("/api/auth/logout")

    params = _start(client, "google")
    fake.google_claims = _google_claims(params, email="Person@Example.com")
    _callback(client, "google", params)

    session = _session_user(client)
    assert session["authenticated"] is True
    assert session["user"]["id"] == user["id"]
    assert _user_count() == 1
    rows = _identity_rows()
    assert len(rows) == 1 and rows[0]["user_id"] == user["id"]
    assert sent and sent[-1]["to"] == "person@example.com"
    assert "Google" in sent[-1]["subject"]


def test_unverified_email_is_not_auto_linked(client, fake, sent):
    _signup(client)
    client.post("/api/auth/logout")

    params = _start(client, "google")
    fake.google_claims = _google_claims(params, email_verified=False)
    response = _callback(client, "google", params)

    assert _location(response) == ("/login", {"oauth_error": "email_not_verified"})
    assert _session_user(client)["authenticated"] is False
    assert _identity_rows() == []
    assert _user_count() == 1
    assert sent == []


def test_unverified_email_creates_no_account(client, fake):
    params = _start(client, "google")
    fake.google_claims = _google_claims(params, email_verified="false")
    response = _callback(client, "google", params)
    assert _location(response)[1]["oauth_error"] == "email_not_verified"
    assert _user_count() == 0


def test_github_unverified_primary_email_is_not_used(client, fake):
    _signup(client, email="octo@example.com")
    client.post("/api/auth/logout")
    fake.github_emails = [
        {"email": "octo@example.com", "primary": True, "verified": False},
        {"email": "other@example.com", "primary": False, "verified": True},
    ]
    params = _start(client, "github")
    response = _callback(client, "github", params)
    assert _location(response)[1]["oauth_error"] == "email_not_verified"
    assert _identity_rows() == []


def test_returning_identity_signs_in_even_after_email_change(client, fake):
    params = _start(client, "github")
    _callback(client, "github", params)
    first = _session_user(client)["user"]
    client.post("/api/auth/logout")

    fake.github_emails = [{"email": "new@example.com", "primary": True, "verified": True}]
    params = _start(client, "github")
    _callback(client, "github", params)

    assert _session_user(client)["user"]["id"] == first["id"]
    assert _user_count() == 1
    assert _identity_rows()[0]["email"] == "new@example.com"


def test_owner_account_is_never_auto_linked(client, fake, monkeypatch):
    _signup(client, email="owner@example.com")
    client.post("/api/auth/logout")
    monkeypatch.setenv("COINBASE_PORTFOLIO_OWNER_EMAIL", "owner@example.com")

    params = _start(client, "google")
    fake.google_claims = _google_claims(params, email="owner@example.com")
    response = _callback(client, "google", params)

    assert _location(response)[1]["oauth_error"] == "link_from_settings"
    assert _identity_rows() == []
    assert _session_user(client)["authenticated"] is False


def test_password_login_cannot_match_social_only_account(client, fake):
    params = _start(client, "google")
    fake.google_claims = _google_claims(params)
    _callback(client, "google", params)
    client.post("/api/auth/logout")
    response = client.post(
        "/api/auth/login", json={"email": "person@example.com", "password": "guess-1234"}
    )
    assert response.status_code == 401


# --- linking from Settings ---------------------------------------------------


def test_link_from_settings(client, fake, sent):
    user = _signup(client, email="pat@example.com")
    fake.github_emails = [{"email": "octo@example.com", "primary": True, "verified": False}]

    params = _start(client, "github", intent="link")
    response = _callback(client, "github", params)

    # Linking while signed in does not need a verified or matching email.
    assert _location(response) == ("/app/settings", {"linked": "github"})
    rows = _identity_rows()
    assert len(rows) == 1 and rows[0]["user_id"] == user["id"]
    assert _session_user(client)["user"]["id"] == user["id"]
    assert sent[-1]["to"] == "pat@example.com"


def test_link_refuses_identity_owned_by_another_account(client, fake):
    params = _start(client, "github")
    _callback(client, "github", params)  # octo's own social account
    client.post("/api/auth/logout")

    _signup(client, email="pat@example.com")
    params = _start(client, "github", intent="link")
    response = _callback(client, "github", params)

    assert _location(response) == ("/app/settings", {"oauth_error": "identity_in_use"})
    assert len(_identity_rows()) == 1


def test_owner_can_link_from_settings(client, fake, monkeypatch):
    user = _signup(client, email="owner@example.com")
    monkeypatch.setenv("COINBASE_PORTFOLIO_OWNER_EMAIL", "owner@example.com")
    params = _start(client, "google", intent="link")
    fake.google_claims = _google_claims(params, email="owner@example.com")
    _callback(client, "google", params)
    client.post("/api/auth/logout")

    params = _start(client, "google")
    fake.google_claims = _google_claims(params, email="owner@example.com")
    _callback(client, "google", params)
    assert _session_user(client)["user"]["id"] == user["id"]


def test_link_fails_if_signed_out_meanwhile(client, fake):
    _signup(client, email="pat@example.com")
    params = _start(client, "github", intent="link")
    client.post("/api/auth/logout")
    with client.session_transaction() as sess:
        assert sess.get(watchlist._SESSION_OAUTH_FLOW_KEY)
    response = _callback(client, "github", params)
    assert _location(response)[1]["oauth_error"] == "session_changed"
    assert _identity_rows() == []


# --- unlinking ---------------------------------------------------------------


def test_unlink_keeps_password_account_usable(client, fake):
    _signup(client, email="pat@example.com")
    params = _start(client, "github", intent="link")
    _callback(client, "github", params)

    response = client.delete("/api/auth/identities/github")

    assert response.status_code == 200
    assert response.get_json()["identities"] == []
    assert _identity_rows() == []


def test_cannot_unlink_the_only_way_in(client, fake):
    params = _start(client, "google")
    fake.google_claims = _google_claims(params)
    _callback(client, "google", params)

    response = client.delete("/api/auth/identities/google")

    assert response.status_code == 409
    assert len(_identity_rows()) == 1


def test_unlink_allowed_once_a_second_provider_is_linked(client, fake):
    params = _start(client, "google")
    fake.google_claims = _google_claims(params)
    _callback(client, "google", params)

    params = _start(client, "github", intent="link")
    _callback(client, "github", params)

    assert client.delete("/api/auth/identities/google").status_code == 200
    assert [r["provider"] for r in _identity_rows()] == ["github"]
    assert client.delete("/api/auth/identities/github").status_code == 409


def test_setting_a_password_allows_unlinking(client, fake, sent):
    params = _start(client, "google")
    fake.google_claims = _google_claims(params)
    _callback(client, "google", params)
    client.post("/api/auth/logout")

    client.post("/api/auth/forgot-password", json={"email": "person@example.com"})
    body = sent[-1]["body"]
    token = body[body.index("token=") + len("token="):].split()[0]
    assert client.post(
        "/api/auth/reset-password", json={"token": token, "password": "brand-new-pw"}
    ).status_code == 200
    assert client.post(
        "/api/auth/login", json={"email": "person@example.com", "password": "brand-new-pw"}
    ).status_code == 200

    assert client.get("/api/auth/identities").get_json()["hasPassword"] is True
    assert client.delete("/api/auth/identities/google").status_code == 200


def test_unlink_unknown_provider_404(client):
    _signup(client, email="pat@example.com")
    assert client.delete("/api/auth/identities/google").status_code == 404


def test_identities_require_sign_in(client):
    assert client.get("/api/auth/identities").status_code == 401
    assert client.delete("/api/auth/identities/google").status_code == 401


# --- Apple -------------------------------------------------------------------


def test_apple_client_secret_is_a_valid_es256_jwt(apple_key, providers_env):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

    key, _path = apple_key
    token = social_auth.apple_client_secret(social_auth.provider_config("apple"), now=1_000_000)
    header_b64, payload_b64, sig_b64 = token.split(".")
    header = json.loads(social_auth._b64url_decode(header_b64))
    payload = json.loads(social_auth._b64url_decode(payload_b64))
    assert header == {"alg": "ES256", "kid": "KEY1234567"}
    assert payload == {
        "iss": "TEAM123456",
        "iat": 1_000_000,
        "exp": 1_000_300,
        "aud": "https://appleid.apple.com",
        "sub": APPLE_ID,
    }
    raw = social_auth._b64url_decode(sig_b64)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    key.public_key().verify(
        der, f"{header_b64}.{payload_b64}".encode(), ec.ECDSA(hashes.SHA256())
    )


def test_apple_key_can_come_from_an_env_value(apple_key, providers_env, monkeypatch):
    pem = apple_key[1].read_text().strip().replace("\n", "\\n")
    monkeypatch.delenv("MW_OAUTH_APPLE_PRIVATE_KEY_PATH")
    monkeypatch.setenv("MW_OAUTH_APPLE_PRIVATE_KEY", pem)
    assert social_auth.apple_client_secret(social_auth.provider_config("apple")).count(".") == 2


def test_apple_form_post_is_bounced_to_get(client):
    params = _start(client, "apple")
    response = client.post(
        "/api/auth/oauth/apple/callback",
        data={"code": "c", "state": params["state"], "user": '{"name":{"firstName":"Ada"}}'},
    )
    assert response.status_code == 303
    path, query = _location(response)
    assert path == "/api/auth/oauth/apple/callback"
    assert query["state"] == params["state"] and query["code"] == "c"


def test_apple_sign_in_end_to_end(client, fake):
    params = _start(client, "apple")
    fake.apple_claims = {
        "iss": "https://appleid.apple.com",
        "aud": APPLE_ID,
        "sub": "001234.apple",
        "email": "abc@privaterelay.appleid.com",
        "email_verified": "true",
        "is_private_email": "true",
        "nonce": params["nonce"],
        "iat": int(time.time()),
        "exp": int(time.time()) + 600,
    }
    bounce = client.post(
        "/api/auth/oauth/apple/callback",
        data={
            "code": "apple-code",
            "state": params["state"],
            "user": json.dumps({"name": {"firstName": "Ada", "lastName": "Lovelace"}}),
        },
    )
    response = client.get(bounce.headers["Location"])

    assert _location(response) == ("/app/watchlists", {})
    session = _session_user(client)
    assert session["user"]["email"] == "abc@privaterelay.appleid.com"
    assert session["user"]["name"] == "Ada Lovelace"
    url, data = fake.posts[0]
    assert url == social_auth.APPLE_TOKEN_URL
    assert data["client_secret"].count(".") == 2
    assert "code_verifier" not in data


# --- helpers -----------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    ["//evil.example/x", "https://evil.example", "\\\\evil", "app", "", None, "/\x00x"],
)
def test_next_path_never_leaves_the_site(raw):
    assert social_auth.safe_next_path(raw, "/app/dashboard") == "/app/dashboard"


def test_next_path_keeps_local_paths():
    assert social_auth.safe_next_path("/app/watchlists?x=1", "/d") == "/app/watchlists?x=1"
