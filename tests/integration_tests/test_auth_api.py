"""Tes endpoint login dengan Postgres asli (tanpa LLM). Jalankan: make test-db"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from server import admin, auth, db
from server.app import create_app
from tests.integration_tests.test_postgres import _opener, db_url, no_tracing  # noqa: F401
from tests.unit_tests.fakes import scripted

pytestmark = [pytest.mark.db, pytest.mark.anyio]


@pytest.fixture
def email(monkeypatch: pytest.MonkeyPatch) -> str:
    address = f"teman-{uuid.uuid4()}@contoh.com"
    monkeypatch.setenv("ALLOWED_EMAILS", f"lain@contoh.com, {address.upper()}")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    return address


@pytest.fixture
async def app_client(db_url: str) -> AsyncIterator[tuple[AsyncClient, db.Pool]]:  # noqa: F811
    from tests.integration_tests.test_postgres import _factory

    app = create_app(_factory(scripted([])), _opener(db_url))
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, app.state.storage.pool


async def _account(pool: db.Pool, email: str) -> str:
    _, password = await admin.set_password(pool, email)
    return password


async def test_login_sets_httponly_cookie_and_me_works(
    app_client: tuple[AsyncClient, db.Pool], email: str
) -> None:
    client, pool = app_client
    password = await _account(pool, email)

    response = await client.post(
        "/auth/login", json={"email": email, "password": password}
    )
    assert response.status_code == 204
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie

    me = await client.get("/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == email
    uuid.UUID(me.json()["id"])


async def test_wrong_password_and_unknown_email_look_the_same(
    app_client: tuple[AsyncClient, db.Pool], email: str
) -> None:
    client, pool = app_client
    await _account(pool, email)
    wrong = await client.post("/auth/login", json={"email": email, "password": "salah"})
    stranger = await client.post(
        "/auth/login", json={"email": "orang-luar@contoh.com", "password": "salah"}
    )
    assert wrong.status_code == stranger.status_code == 401
    assert wrong.json() == stranger.json()
    assert "set-cookie" not in wrong.headers


async def test_email_outside_allowlist_is_rejected_even_with_correct_password(
    app_client: tuple[AsyncClient, db.Pool], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, pool = app_client
    outsider = f"bukan-teman-{uuid.uuid4()}@contoh.com"
    password = await _account(pool, outsider)
    monkeypatch.setenv("ALLOWED_EMAILS", "lain@contoh.com")
    response = await client.post(
        "/auth/login", json={"email": outsider, "password": password}
    )
    assert response.status_code == 401


async def test_rejected_login_logs_reason_without_email(
    app_client: tuple[AsyncClient, db.Pool],
    email: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, pool = app_client
    password = await _account(pool, email)
    caplog.set_level("WARNING", logger="server.auth")

    await client.post("/auth/login", json={"email": email, "password": "salah"})
    monkeypatch.setenv("ALLOWED_EMAILS", "lain@contoh.com")
    await client.post("/auth/login", json={"email": email, "password": password})

    logs = [r.getMessage() for r in caplog.records if r.name == "server.auth"]
    assert len(logs) == 2
    assert "password salah" in logs[0]
    assert "ALLOWED_EMAILS" in logs[1] and "restart" in logs[1]
    assert not any(email in line for line in logs)


async def test_removed_from_allowlist_kills_existing_session(
    app_client: tuple[AsyncClient, db.Pool], email: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, pool = app_client
    password = await _account(pool, email)
    await client.post("/auth/login", json={"email": email, "password": password})
    assert (await client.get("/auth/me")).status_code == 200

    monkeypatch.setenv("ALLOWED_EMAILS", "lain@contoh.com")
    assert (await client.get("/auth/me")).status_code == 401


async def test_logout_kills_token_for_good(
    app_client: tuple[AsyncClient, db.Pool], email: str
) -> None:
    client, pool = app_client
    password = await _account(pool, email)
    await client.post("/auth/login", json={"email": email, "password": password})
    token = client.cookies[auth.SESSION_COOKIE]

    assert (await client.post("/auth/logout")).status_code == 204
    assert (await client.get("/auth/me")).status_code == 401
    # Token lama yang sempat dicuri/disalin juga sudah mati.
    client.cookies.set(auth.SESSION_COOKIE, token)
    assert (await client.get("/auth/me")).status_code == 401


async def test_expired_session_is_rejected(
    app_client: tuple[AsyncClient, db.Pool], email: str
) -> None:
    client, pool = app_client
    user, _ = await admin.set_password(pool, email)
    token = auth.new_session_token()
    past = datetime.now(UTC) - timedelta(minutes=1)
    await db.create_session(pool, user.id, auth.token_hash(token), past)
    client.cookies.set(auth.SESSION_COOKIE, token)
    assert (await client.get("/auth/me")).status_code == 401


async def test_forged_token_is_rejected(
    app_client: tuple[AsyncClient, db.Pool],
) -> None:
    client, _ = app_client
    client.cookies.set(auth.SESSION_COOKIE, auth.new_session_token())
    assert (await client.get("/auth/me")).status_code == 401


async def test_reset_password_logs_out_everywhere_and_old_password_dies(
    app_client: tuple[AsyncClient, db.Pool], email: str
) -> None:
    client, pool = app_client
    old_password = await _account(pool, email)
    await client.post("/auth/login", json={"email": email, "password": old_password})
    assert (await client.get("/auth/me")).status_code == 200

    new_password = await _account(pool, email)
    assert (await client.get("/auth/me")).status_code == 401
    old = await client.post(
        "/auth/login", json={"email": email, "password": old_password}
    )
    new = await client.post(
        "/auth/login", json={"email": email, "password": new_password}
    )
    assert (old.status_code, new.status_code) == (401, 204)


async def test_password_is_not_stored_in_plain_text(
    app_client: tuple[AsyncClient, db.Pool], email: str
) -> None:
    _, pool = app_client
    password = await _account(pool, email)
    found = await db.get_user_login(pool, email)
    assert found is not None and found.password_hash is not None
    assert password not in found.password_hash
    assert found.password_hash.startswith("scrypt$")
