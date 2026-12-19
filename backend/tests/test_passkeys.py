"""Passkey (WebAuthn) sign-in: registration, login, challenge handling,
ownership and rate limiting.

Signature and attestation checks are py_webauthn's job and are covered by its
own test suite, so these tests replace ``verify_registration_response`` and
``verify_authentication_response`` at the library boundary and check what the
app does around them: which challenge, origin, RP id and public key it passes
in, and what it stores and returns.
"""

import logging
import os
import sys
from datetime import timedelta
from types import SimpleNamespace

import pytest
from flask import Flask

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import auth_rate_limit
import passkeys
import watchlist
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.exceptions import (
    InvalidAuthenticationResponse,
    InvalidRegistrationResponse,
)

PASSWORD = "original-pw"  # pragma: allowlist secret
CRED_A = bytes_to_base64url(b"credential-of-user-a")
CRED_B = bytes_to_base64url(b"credential-of-user-b")
PUBLIC_KEY_A = b"cose-public-key-a"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(watchlist, "_WATCHLIST_DB_PATH", tmp_path / "wl.sqlite")
    monkeypatch.setenv("MW_WEBAUTHN_RP_ID", "bhabit.test")
    monkeypatch.setenv("MW_WEBAUTHN_ORIGIN", "https://bhabit.test, https://www.bhabit.test")
    watchlist._ensure_watchlist_schema()
    auth_rate_limit.limiter.reset()

    flask_app = Flask(__name__)
    flask_app.config["SECRET_KEY"] = "test-key"  # pragma: allowlist secret
    flask_app.config["TESTING"] = True
    flask_app.register_blueprint(watchlist.watchlist_bp)
    return flask_app


@pytest.fixture
def client(app):
    with app.test_client() as test_client:
        yield test_client


@pytest.fixture
def other_client(app):
    # A second browser. Not entered as a context manager: two clients that
    # both preserve request contexts would pop each other's.
    return app.test_client()


class FakeVerifier:
    """Stands in for py_webauthn's verify functions and records each call."""

    def __init__(self):
        self.registration_calls = []
        self.authentication_calls = []
        self.registration_error = None
        self.authentication_error = None
        self.new_sign_count = 7

    def verify_registration(self, **kwargs):
        self.registration_calls.append(kwargs)
        if self.registration_error:
            raise self.registration_error
        credential = kwargs["credential"]
        return SimpleNamespace(
            credential_id=passkeys.webauthn.base64url_to_bytes(credential["rawId"]),
            credential_public_key=credential["_test_public_key"].encode(),
            sign_count=0,
        )

    def verify_authentication(self, **kwargs):
        self.authentication_calls.append(kwargs)
        if self.authentication_error:
            raise self.authentication_error
        return SimpleNamespace(new_sign_count=self.new_sign_count)


@pytest.fixture
def verifier(monkeypatch):
    fake = FakeVerifier()
    monkeypatch.setattr(
        passkeys.webauthn, "verify_registration_response", fake.verify_registration
    )
    monkeypatch.setattr(
        passkeys.webauthn, "verify_authentication_response", fake.verify_authentication
    )
    return fake


def _signup(client, email):
    response = client.post(
        "/api/auth/signup",
        json={"name": email.split("@")[0], "email": email, "password": PASSWORD},
    )
    assert response.status_code == 201
    return response.get_json()


def _registration_credential(raw_id, public_key=PUBLIC_KEY_A):
    # JSON cannot carry bytes; the fake verifier encodes this back.
    return {
        "id": raw_id,
        "rawId": raw_id,
        "type": "public-key",
        "response": {
            "clientDataJSON": "e30",
            "attestationObject": "o2Nmb3JtZG5vbmU",
            "transports": ["internal", "hybrid"],
        },
        "_test_public_key": public_key.decode(),
    }


def _assertion(raw_id, user_handle=None):
    response = {
        "clientDataJSON": "e30",
        "authenticatorData": "AAAA",
        "signature": "AAAA",
    }
    if user_handle is not None:
        response["userHandle"] = user_handle
    return {"id": raw_id, "rawId": raw_id, "type": "public-key", "response": response}


def _register(client, raw_id=CRED_A, name="Laptop", public_key=PUBLIC_KEY_A):
    begin = client.post("/api/auth/passkeys/register/begin")
    assert begin.status_code == 200, begin.get_json()
    finish = client.post(
        "/api/auth/passkeys/register/finish",
        json={"credential": _registration_credential(raw_id, public_key), "name": name},
    )
    return begin.get_json(), finish


def _handle_for(email):
    conn = watchlist._db_connect()
    try:
        user = watchlist._user_by_email(conn, email)
        return passkeys.user_handle(conn, user["id"], create=False)
    finally:
        conn.close()


def _credential_row(raw_id):
    conn = watchlist._db_connect()
    try:
        return conn.execute(
            "SELECT * FROM webauthn_credentials WHERE credential_id = ?", (raw_id,)
        ).fetchone()
    finally:
        conn.close()


def _challenge_count():
    conn = watchlist._db_connect()
    try:
        return conn.execute("SELECT COUNT(*) FROM webauthn_challenges").fetchone()[0]
    finally:
        conn.close()


# --- registration ----------------------------------------------------------


def test_registration_requires_a_signed_in_user(client, verifier):
    assert client.post("/api/auth/passkeys/register/begin").status_code == 401
    assert client.post("/api/auth/passkeys/register/finish", json={}).status_code == 401
    assert client.get("/api/auth/passkeys").status_code == 401
    assert verifier.registration_calls == []


def test_registration_options_use_configured_rp_and_hide_user_id(client, verifier):
    _signup(client, "a@example.com")
    options = client.post("/api/auth/passkeys/register/begin").get_json()

    assert options["rp"] == {"id": "bhabit.test", "name": "Moonwalking"}
    assert options["user"]["name"] == "a@example.com"
    # The handle is random, not the database id or the email.
    assert options["user"]["id"] == _handle_for("a@example.com")
    assert len(passkeys.webauthn.base64url_to_bytes(options["user"]["id"])) == 32
    assert options["authenticatorSelection"]["residentKey"] == "required"
    assert options["authenticatorSelection"]["userVerification"] == "required"
    assert options["challenge"]


def test_register_then_list_passkey(client, verifier):
    _signup(client, "a@example.com")
    options, finish = _register(client, name="  My   MacBook  ")

    assert finish.status_code == 201
    created = finish.get_json()["passkey"]
    assert created["name"] == "My MacBook"
    assert created["transports"] == ["internal", "hybrid"]
    assert created["lastUsedAt"] is None

    call = verifier.registration_calls[-1]
    assert bytes_to_base64url(call["expected_challenge"]) == options["challenge"]
    assert call["expected_rp_id"] == "bhabit.test"
    assert call["expected_origin"] == ["https://bhabit.test", "https://www.bhabit.test"]
    assert call["require_user_verification"] is True

    row = _credential_row(CRED_A)
    assert bytes(row["public_key"]) == PUBLIC_KEY_A
    listed = client.get("/api/auth/passkeys").get_json()["passkeys"]
    assert [item["id"] for item in listed] == [created["id"]]
    # Credential material is not sent back to the browser.
    assert "credential_id" not in listed[0] and "public_key" not in listed[0]


def test_existing_passkeys_are_excluded_from_new_registration(client, verifier):
    _signup(client, "a@example.com")
    _register(client)
    options = client.post("/api/auth/passkeys/register/begin").get_json()
    assert [item["id"] for item in options["excludeCredentials"]] == [CRED_A]


def test_failed_registration_stores_nothing_and_logs_no_credential(
    client, verifier, caplog
):
    _signup(client, "a@example.com")
    verifier.registration_error = InvalidRegistrationResponse("bad attestation")
    with caplog.at_level(logging.WARNING):
        _, finish = _register(client)

    assert finish.status_code == 400
    assert _credential_row(CRED_A) is None
    assert "passkey_register_failed" in caplog.text
    assert CRED_A not in caplog.text
    assert "bad attestation" not in caplog.text


# --- login -----------------------------------------------------------------


def test_passkey_login_starts_a_session(client, verifier):
    _signup(client, "a@example.com")
    _register(client)
    client.post("/api/auth/logout")
    assert client.get("/api/auth/session").get_json()["authenticated"] is False

    options = client.post("/api/auth/passkeys/login/begin").get_json()
    assert options["rpId"] == "bhabit.test"
    assert options["userVerification"] == "required"
    # Usernameless: the browser picks from discoverable passkeys.
    assert options.get("allowCredentials") in (None, [])

    response = client.post(
        "/api/auth/passkeys/login/finish",
        json={"credential": _assertion(CRED_A, _handle_for("a@example.com"))},
    )
    assert response.status_code == 200
    assert response.get_json()["user"]["email"] == "a@example.com"
    session_state = client.get("/api/auth/session").get_json()
    assert session_state["authenticated"] is True

    call = verifier.authentication_calls[-1]
    assert bytes_to_base64url(call["expected_challenge"]) == options["challenge"]
    assert call["credential_public_key"] == PUBLIC_KEY_A
    assert call["credential_current_sign_count"] == 0
    assert call["require_user_verification"] is True

    row = _credential_row(CRED_A)
    assert row["sign_count"] == 7
    assert row["last_used_at"]


def test_unknown_passkey_is_rejected_without_verifying(client, verifier):
    client.post("/api/auth/passkeys/login/begin")
    response = client.post(
        "/api/auth/passkeys/login/finish",
        json={"credential": _assertion(bytes_to_base64url(b"never-registered"))},
    )
    assert response.status_code == 401
    assert verifier.authentication_calls == []
    assert client.get("/api/auth/session").get_json()["authenticated"] is False


def test_failed_signature_does_not_sign_in(client, verifier, caplog):
    _signup(client, "a@example.com")
    _register(client)
    client.post("/api/auth/logout")

    verifier.authentication_error = InvalidAuthenticationResponse("bad signature")
    client.post("/api/auth/passkeys/login/begin")
    with caplog.at_level(logging.WARNING):
        response = client.post(
            "/api/auth/passkeys/login/finish", json={"credential": _assertion(CRED_A)}
        )
    assert response.status_code == 401
    assert client.get("/api/auth/session").get_json()["authenticated"] is False
    assert _credential_row(CRED_A)["sign_count"] == 0
    assert CRED_A not in caplog.text


def test_password_login_still_works_alongside_passkeys(client, verifier):
    _signup(client, "a@example.com")
    _register(client)
    client.post("/api/auth/logout")
    response = client.post(
        "/api/auth/login", json={"email": "a@example.com", "password": PASSWORD}
    )
    assert response.status_code == 200


# --- challenge reuse and expiry -------------------------------------------


def test_login_challenge_cannot_be_replayed_with_an_old_cookie(client, verifier):
    _signup(client, "a@example.com")
    _register(client)
    client.post("/api/auth/logout")

    client.post("/api/auth/passkeys/login/begin")
    with client.session_transaction() as sess:
        replayed_challenge_id = sess[watchlist._SESSION_PASSKEY_LOGIN_KEY]

    first = client.post(
        "/api/auth/passkeys/login/finish", json={"credential": _assertion(CRED_A)}
    )
    assert first.status_code == 200
    client.post("/api/auth/logout")

    # Put the spent challenge id back, as a replayed cookie would.
    with client.session_transaction() as sess:
        sess[watchlist._SESSION_PASSKEY_LOGIN_KEY] = replayed_challenge_id
    second = client.post(
        "/api/auth/passkeys/login/finish", json={"credential": _assertion(CRED_A)}
    )
    assert second.status_code == 400
    assert "already used" in second.get_json()["error"]
    assert len(verifier.authentication_calls) == 1
    assert client.get("/api/auth/session").get_json()["authenticated"] is False


def test_finish_without_begin_is_rejected(client, verifier):
    response = client.post(
        "/api/auth/passkeys/login/finish", json={"credential": _assertion(CRED_A)}
    )
    assert response.status_code == 400
    assert verifier.authentication_calls == []


def test_failed_attempt_still_consumes_the_challenge(client, verifier):
    _signup(client, "a@example.com")
    _register(client)
    client.post("/api/auth/logout")

    client.post("/api/auth/passkeys/login/begin")
    with client.session_transaction() as sess:
        challenge_id = sess[watchlist._SESSION_PASSKEY_LOGIN_KEY]
    verifier.authentication_error = InvalidAuthenticationResponse("bad signature")
    assert client.post(
        "/api/auth/passkeys/login/finish", json={"credential": _assertion(CRED_A)}
    ).status_code == 401

    verifier.authentication_error = None
    with client.session_transaction() as sess:
        sess[watchlist._SESSION_PASSKEY_LOGIN_KEY] = challenge_id
    retry = client.post(
        "/api/auth/passkeys/login/finish", json={"credential": _assertion(CRED_A)}
    )
    assert retry.status_code == 400
    assert _challenge_count() == 0


def test_registration_challenge_is_single_use(client, verifier):
    _signup(client, "a@example.com")
    _, first = _register(client)
    assert first.status_code == 201
    second = client.post(
        "/api/auth/passkeys/register/finish",
        json={"credential": _registration_credential(CRED_B)},
    )
    assert second.status_code == 400
    assert _credential_row(CRED_B) is None


def test_expired_login_challenge_is_rejected(client, verifier, monkeypatch):
    _signup(client, "a@example.com")
    _register(client)
    client.post("/api/auth/logout")

    client.post("/api/auth/passkeys/login/begin")
    later = passkeys._now() + timedelta(seconds=passkeys.CHALLENGE_TTL_SECONDS + 1)
    monkeypatch.setattr(passkeys, "_now", lambda: later)
    response = client.post(
        "/api/auth/passkeys/login/finish", json={"credential": _assertion(CRED_A)}
    )
    assert response.status_code == 400
    assert "expired" in response.get_json()["error"]
    assert verifier.authentication_calls == []


def test_expired_registration_challenge_is_rejected(client, verifier, monkeypatch):
    _signup(client, "a@example.com")
    client.post("/api/auth/passkeys/register/begin")
    later = passkeys._now() + timedelta(seconds=passkeys.CHALLENGE_TTL_SECONDS + 1)
    monkeypatch.setattr(passkeys, "_now", lambda: later)
    response = client.post(
        "/api/auth/passkeys/register/finish",
        json={"credential": _registration_credential(CRED_A)},
    )
    assert response.status_code == 400
    assert verifier.registration_calls == []


def test_expired_challenges_are_purged(client, verifier, monkeypatch):
    client.post("/api/auth/passkeys/login/begin")
    assert _challenge_count() == 1
    later = passkeys._now() + timedelta(seconds=passkeys.CHALLENGE_TTL_SECONDS + 1)
    monkeypatch.setattr(passkeys, "_now", lambda: later)
    client.post("/api/auth/passkeys/login/begin")
    assert _challenge_count() == 1


def test_login_challenge_cannot_finish_a_registration(client, verifier):
    _signup(client, "a@example.com")
    client.post("/api/auth/passkeys/login/begin")
    with client.session_transaction() as sess:
        login_challenge = sess[watchlist._SESSION_PASSKEY_LOGIN_KEY]
        sess[watchlist._SESSION_PASSKEY_REGISTER_KEY] = login_challenge
    response = client.post(
        "/api/auth/passkeys/register/finish",
        json={"credential": _registration_credential(CRED_A)},
    )
    assert response.status_code == 400
    assert verifier.registration_calls == []


# --- one user cannot use or remove another's passkey -----------------------


def test_user_cannot_delete_or_see_another_users_passkey(client, other_client, verifier):
    _signup(client, "a@example.com")
    _, finish = _register(client)
    a_passkey_id = finish.get_json()["passkey"]["id"]

    _signup(other_client, "b@example.com")
    assert other_client.get("/api/auth/passkeys").get_json()["passkeys"] == []
    response = other_client.delete(f"/api/auth/passkeys/{a_passkey_id}")
    assert response.status_code == 404
    assert _credential_row(CRED_A) is not None

    # The owner can.
    assert client.delete(f"/api/auth/passkeys/{a_passkey_id}").status_code == 200
    assert _credential_row(CRED_A) is None
    assert client.get("/api/auth/passkeys").get_json()["passkeys"] == []


def test_user_cannot_register_another_users_credential(client, other_client, verifier):
    _signup(client, "a@example.com")
    _register(client)
    _signup(other_client, "b@example.com")
    _, finish = _register(other_client, raw_id=CRED_A, public_key=b"attacker-key")
    assert finish.status_code == 409
    row = _credential_row(CRED_A)
    assert bytes(row["public_key"]) == PUBLIC_KEY_A


def test_assertion_with_another_users_handle_is_rejected(client, other_client, verifier):
    _signup(client, "a@example.com")
    _register(client)
    _signup(other_client, "b@example.com")
    _register(other_client, raw_id=CRED_B)
    client.post("/api/auth/logout")

    client.post("/api/auth/passkeys/login/begin")
    response = client.post(
        "/api/auth/passkeys/login/finish",
        json={"credential": _assertion(CRED_A, _handle_for("b@example.com"))},
    )
    assert response.status_code == 401
    assert verifier.authentication_calls == []
    assert client.get("/api/auth/session").get_json()["authenticated"] is False


def test_passkey_signs_in_its_owner_only(client, other_client, verifier):
    _signup(client, "a@example.com")
    _register(client)
    _signup(other_client, "b@example.com")
    other_client.post("/api/auth/logout")

    other_client.post("/api/auth/passkeys/login/begin")
    response = other_client.post(
        "/api/auth/passkeys/login/finish", json={"credential": _assertion(CRED_A)}
    )
    assert response.status_code == 200
    assert response.get_json()["user"]["email"] == "a@example.com"


def test_registration_challenge_is_bound_to_the_user_who_started_it(
    client, other_client, verifier
):
    _signup(client, "a@example.com")
    client.post("/api/auth/passkeys/register/begin")
    with client.session_transaction() as sess:
        a_challenge = sess[watchlist._SESSION_PASSKEY_REGISTER_KEY]

    _signup(other_client, "b@example.com")
    with other_client.session_transaction() as sess:
        sess[watchlist._SESSION_PASSKEY_REGISTER_KEY] = a_challenge
    response = other_client.post(
        "/api/auth/passkeys/register/finish",
        json={"credential": _registration_credential(CRED_B)},
    )
    assert response.status_code == 400
    assert verifier.registration_calls == []
    assert _credential_row(CRED_B) is None


# --- rate limiting ---------------------------------------------------------


def test_login_finish_is_rate_limited(client, verifier):
    limit, _window = auth_rate_limit.PASSKEY_LOGIN_FINISH_PER_IP
    for _ in range(limit):
        response = client.post("/api/auth/passkeys/login/finish", json={})
        assert response.status_code == 400
    blocked = client.post("/api/auth/passkeys/login/finish", json={})
    assert blocked.status_code == 429


def test_login_begin_is_rate_limited(client, verifier):
    limit, _window = auth_rate_limit.PASSKEY_LOGIN_BEGIN_PER_IP
    for _ in range(limit):
        assert client.post("/api/auth/passkeys/login/begin").status_code == 200
    assert client.post("/api/auth/passkeys/login/begin").status_code == 429


def test_rate_limit_is_per_client_address(client, verifier):
    limit, _window = auth_rate_limit.PASSKEY_LOGIN_FINISH_PER_IP
    for _ in range(limit + 1):
        client.post(
            "/api/auth/passkeys/login/finish",
            json={},
            headers={"X-Forwarded-For": "203.0.113.5"},
        )
    other = client.post(
        "/api/auth/passkeys/login/finish",
        json={},
        headers={"X-Forwarded-For": "198.51.100.7"},
    )
    assert other.status_code == 400


# --- configuration ---------------------------------------------------------


def test_routes_answer_503_when_webauthn_is_missing(client, monkeypatch):
    _signup(client, "a@example.com")
    monkeypatch.setattr(passkeys, "AVAILABLE", False)
    assert client.post("/api/auth/passkeys/register/begin").status_code == 503
    assert client.post("/api/auth/passkeys/login/begin").status_code == 503
    assert client.post("/api/auth/passkeys/login/finish", json={}).status_code == 503
    # Listing is plain database work and keeps working.
    assert client.get("/api/auth/passkeys").status_code == 200


def test_development_defaults(monkeypatch):
    monkeypatch.delenv("MW_WEBAUTHN_RP_ID", raising=False)
    monkeypatch.delenv("MW_WEBAUTHN_ORIGIN", raising=False)
    assert passkeys.rp_id() == "localhost"
    assert passkeys.expected_origins() == ["http://localhost:5173"]


# --- real library, software authenticator ----------------------------------
#
# One unmocked round trip, so the arguments the app hands py_webauthn (origin
# list, RP id, stored key and counter, browser-shaped JSON) are checked by the
# real verifier and not only by the fake above.


class SoftwareAuthenticator:
    """Minimal ES256 platform authenticator with "none" attestation."""

    def __init__(self, rp_id, origin):
        import hashlib

        from cryptography.hazmat.primitives.asymmetric import ec

        self.rp_id_hash = hashlib.sha256(rp_id.encode()).digest()
        self.origin = origin
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = os.urandom(16)
        self.sign_count = 0
        self.user_handle = None

    def _client_data(self, kind, challenge):
        import json

        return json.dumps(
            {"type": kind, "challenge": challenge, "origin": self.origin, "crossOrigin": False}
        ).encode()

    def create(self, options):
        import struct

        import cbor2

        numbers = self.key.public_key().public_numbers()
        cose_key = cbor2.dumps(
            {
                1: 2,
                3: -7,
                -1: 1,
                -2: numbers.x.to_bytes(32, "big"),
                -3: numbers.y.to_bytes(32, "big"),
            }
        )
        auth_data = (
            self.rp_id_hash
            + bytes([0x01 | 0x04 | 0x40])  # user present, user verified, attested data
            + struct.pack(">I", self.sign_count)
            + bytes(16)
            + struct.pack(">H", len(self.credential_id))
            + self.credential_id
            + cose_key
        )
        self.user_handle = options["user"]["id"]
        raw_id = bytes_to_base64url(self.credential_id)
        return {
            "id": raw_id,
            "rawId": raw_id,
            "type": "public-key",
            "clientExtensionResults": {},
            "response": {
                "clientDataJSON": bytes_to_base64url(
                    self._client_data("webauthn.create", options["challenge"])
                ),
                "attestationObject": bytes_to_base64url(
                    cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
                ),
                "transports": ["internal"],
            },
        }

    def get(self, options):
        import hashlib
        import struct

        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec

        self.sign_count += 1
        auth_data = self.rp_id_hash + bytes([0x01 | 0x04]) + struct.pack(">I", self.sign_count)
        client_data = self._client_data("webauthn.get", options["challenge"])
        signature = self.key.sign(
            auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256())
        )
        raw_id = bytes_to_base64url(self.credential_id)
        return {
            "id": raw_id,
            "rawId": raw_id,
            "type": "public-key",
            "clientExtensionResults": {},
            "response": {
                "clientDataJSON": bytes_to_base64url(client_data),
                "authenticatorData": bytes_to_base64url(auth_data),
                "signature": bytes_to_base64url(signature),
                "userHandle": self.user_handle,
            },
        }


def test_real_verification_round_trip(client):
    authenticator = SoftwareAuthenticator("bhabit.test", "https://www.bhabit.test")
    _signup(client, "a@example.com")

    options = client.post("/api/auth/passkeys/register/begin").get_json()
    created = client.post(
        "/api/auth/passkeys/register/finish",
        json={"credential": authenticator.create(options), "name": "Software key"},
    )
    assert created.status_code == 201, created.get_json()
    client.post("/api/auth/logout")

    options = client.post("/api/auth/passkeys/login/begin").get_json()
    signed_in = client.post(
        "/api/auth/passkeys/login/finish",
        json={"credential": authenticator.get(options)},
    )
    assert signed_in.status_code == 200, signed_in.get_json()
    assert signed_in.get_json()["user"]["email"] == "a@example.com"
    assert _credential_row(bytes_to_base64url(authenticator.credential_id))["sign_count"] == 1


def test_real_verification_rejects_a_foreign_origin(client):
    phishing = SoftwareAuthenticator("bhabit.test", "https://bhabit-login.example")
    _signup(client, "a@example.com")
    options = client.post("/api/auth/passkeys/register/begin").get_json()
    response = client.post(
        "/api/auth/passkeys/register/finish",
        json={"credential": phishing.create(options)},
    )
    assert response.status_code == 400
    assert _credential_row(bytes_to_base64url(phishing.credential_id)) is None


def test_real_verification_rejects_a_replayed_counter(client):
    authenticator = SoftwareAuthenticator("bhabit.test", "https://bhabit.test")
    _signup(client, "a@example.com")
    options = client.post("/api/auth/passkeys/register/begin").get_json()
    client.post(
        "/api/auth/passkeys/register/finish",
        json={"credential": authenticator.create(options)},
    )
    client.post("/api/auth/logout")

    options = client.post("/api/auth/passkeys/login/begin").get_json()
    assert client.post(
        "/api/auth/passkeys/login/finish", json={"credential": authenticator.get(options)}
    ).status_code == 200
    client.post("/api/auth/logout")

    # A cloned authenticator whose counter went backwards.
    authenticator.sign_count = 0
    options = client.post("/api/auth/passkeys/login/begin").get_json()
    response = client.post(
        "/api/auth/passkeys/login/finish", json={"credential": authenticator.get(options)}
    )
    assert response.status_code == 401
