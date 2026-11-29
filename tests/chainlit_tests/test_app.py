"""Tes UI Chainlit (`ui_chainlit/serve.py` + `app.py`) tanpa Postgres, tanpa LLM."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from chainlit.config import config
from fastapi.testclient import TestClient

from server import auth, db
from ui_chainlit import serve, services

pytestmark = pytest.mark.chainlit

# Chainlit memuat ui_chainlit/app.py lewat path file (tidak ada di sys.modules), jadi
# isi modulnya diambil dari fungsi login yang terdaftar.
app_module: Any = SimpleNamespace(
    **config.code.password_auth_callback.__wrapped__.__globals__  # type: ignore[union-attr]
)


def test_callbacks_registered() -> None:
    code = config.code
    for name in (
        "password_auth_callback",
        "on_chat_start",
        "on_message",
        "on_stop",
        "set_starters",
    ):
        assert getattr(code, name) is not None, name
    # Data layer kita sendiri, bukan data layer resmi Chainlit dari env DATABASE_URL.
    assert code.data_layer is not None
    assert type(code.data_layer()).__name__ == "AgentThreadsDataLayer"
    assert code.on_chat_resume is not None  # chat lama bisa dibuka dari sidebar
    # Fitur yang belum didukung agent dimatikan di ui_chainlit/.chainlit/config.toml.
    assert config.features.spontaneous_file_upload.enabled is False
    assert config.features.edit_message is False
    assert config.features.unsafe_allow_html is False


def test_mounted_under_chat_without_starting_services() -> None:
    # Tanpa `with`: lifespan (Postgres + agent) tidak dijalankan.
    client = TestClient(serve.app)
    root = client.get("/", follow_redirects=False)
    assert root.status_code == 307 and root.headers["location"] == "/chat"
    cfg = client.get("/chat/auth/config").json()
    assert cfg["requireLogin"] is True and cfg["passwordAuth"] is True


@pytest.mark.anyio
async def test_login_uses_same_accounts(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, str]] = []

    async def fake_authenticate(pool: Any, email: str, password: str) -> Any:
        seen.append((email, password))
        if password != "benar":
            return None
        return db.User(id="uuid-1", email=email)

    monkeypatch.setattr(auth, "authenticate", fake_authenticate)
    fake = services.Services(agent=None, pool=None, sandbox=None, workspaces_dir=None)  # type: ignore[arg-type]
    services.use(fake)
    try:
        user = await app_module.login("a@contoh.id", "benar")
        assert user.identifier == "a@contoh.id"
        assert user.metadata == {"user_id": "uuid-1"}
        assert await app_module.login("a@contoh.id", "salah") is None
    finally:
        services.use(None)
    assert len(seen) == 2


def test_fenced_survives_backticks() -> None:
    text = 'print("```")\n````'
    block = app_module.fenced(text, "json")
    fence = block.split("\n", 1)[0].removesuffix("json")
    assert set(fence) == {"`"} and len(fence) == 5
    assert block.endswith("\n" + fence)
    assert app_module.fenced("biasa").startswith("```\n")
