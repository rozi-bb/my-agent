"""Unit test login: hash password, allowlist, token, dan endpoint tanpa database."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from server import auth, db
from server.app import create_app
from tests.unit_tests.test_server import RecordingFactory


def test_password_roundtrip() -> None:
    stored = auth.hash_password("rahasia-123")
    assert auth.verify_password("rahasia-123", stored)
    assert not auth.verify_password("rahasia-124", stored)
    assert "rahasia-123" not in stored


def test_same_password_gets_different_hash() -> None:
    assert auth.hash_password("sama") != auth.hash_password("sama")


@pytest.mark.parametrize("stored", ["", "plain", "md5$a$b$c$d$e", "scrypt$x$8$1$aa$bb"])
def test_malformed_hash_is_rejected(stored: str) -> None:
    assert not auth.verify_password("apa saja", stored)


def test_generated_passwords_are_long_and_unique() -> None:
    passwords = {auth.new_password() for _ in range(50)}
    assert len(passwords) == 50
    assert all(len(p) >= 16 for p in passwords)


def test_allowlist_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_EMAILS", " Ani@Contoh.com, ,budi@contoh.com,")
    assert auth.allowed_emails() == {"ani@contoh.com", "budi@contoh.com"}
    assert auth.is_allowed("ANI@contoh.com ")
    assert not auth.is_allowed("caca@contoh.com")


def test_empty_allowlist_allows_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ALLOWED_EMAILS", raising=False)
    assert auth.allowed_emails() == frozenset()
    assert not auth.is_allowed("")


def test_session_token_is_stored_as_hash() -> None:
    token = auth.new_session_token()
    assert len(token) >= 40
    assert auth.token_hash(token) == auth.token_hash(token)
    assert token not in auth.token_hash(token)


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, True), ("true", True), ("false", False), (" FALSE ", False)],
)
def test_cookie_secure_by_default(
    monkeypatch: pytest.MonkeyPatch, value: str | None, expected: bool
) -> None:
    if value is None:
        monkeypatch.delenv("COOKIE_SECURE", raising=False)
    else:
        monkeypatch.setenv("COOKIE_SECURE", value)
    assert auth.cookie_secure() is expected


def _memory_client() -> TestClient:
    return TestClient(create_app(RecordingFactory(), db.open_memory))


def test_me_without_cookie_is_401() -> None:
    with _memory_client() as client:
        response = client.get("/auth/me")
    assert response.status_code == 401


def test_login_without_database_is_503() -> None:
    with _memory_client() as client:
        response = client.post("/auth/login", json={"email": "a@b.c", "password": "x"})
    assert response.status_code == 503


def test_health_stays_public() -> None:
    with _memory_client() as client:
        assert client.get("/health").status_code == 200
