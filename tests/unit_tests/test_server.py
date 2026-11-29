"""Unit test server FastAPI (tanpa LLM, tanpa Postgres)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore
from langgraph.types import Checkpointer

import agent as agent_module
from server import db
from server.app import create_app, default_agent_factory
from tests.unit_tests.fakes import scripted


class RecordingFactory:
    """Factory palsu: mencatat checkpointer + store yang diberikan server."""

    def __init__(self) -> None:
        self.calls: list[tuple[Checkpointer, BaseStore]] = []

    def __call__(self, checkpointer: Checkpointer, store: BaseStore) -> Any:
        self.calls.append((checkpointer, store))
        return agent_module.build_agent(
            model=scripted([AIMessage("Halo!")]), checkpointer=checkpointer, store=store
        )


def _client(factory: RecordingFactory | None = None) -> TestClient:
    return TestClient(
        create_app(factory or RecordingFactory(), db.open_memory, ui_dir=None)
    )


def test_health_ok() -> None:
    with _client() as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "agent": "ready", "db": "memory"}


class _DeadPool:
    """Pool palsu yang selalu gagal konek."""

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[Any]:
        raise OSError("connection refused ke postgresql://rahasia@host")
        yield


def test_health_503_when_database_down() -> None:
    @asynccontextmanager
    async def dead_db() -> AsyncIterator[db.Storage]:
        yield db.Storage(InMemorySaver(), InMemoryStore(), pool=_DeadPool())  # type: ignore[arg-type]

    with TestClient(create_app(RecordingFactory(), dead_db)) as client:
        response = client.get("/health")
    assert response.status_code == 503
    assert response.json()["db"] == "error"
    assert "rahasia" not in response.text


def test_agent_built_once_at_startup_with_checkpointer_and_store() -> None:
    factory = RecordingFactory()
    with _client(factory) as client:
        for _ in range(3):
            client.get("/health")
        agent = client.app.state.agent  # type: ignore[attr-defined]
    assert len(factory.calls) == 1
    checkpointer, store = factory.calls[0]
    assert agent.checkpointer is checkpointer
    assert agent.store is store


def test_default_factory_builds_real_agent_with_given_storage() -> None:
    checkpointer, store = InMemorySaver(), InMemoryStore()
    agent = default_agent_factory(checkpointer, store)
    assert agent.checkpointer is checkpointer
    assert agent.store is store
    assert "HumanInTheLoopMiddleware.after_model" in agent.nodes


def test_built_agent_runs_in_server() -> None:
    """Agent yang dirakit server bisa dipanggil (model palsu, thread + user_id)."""
    with _client() as client:
        agent = client.app.state.agent  # type: ignore[attr-defined]
        result = agent.invoke(
            {"messages": [{"role": "user", "content": "Halo"}]},
            config={"configurable": {"thread_id": "t1"}},
            context=agent_module.Context(user_id="user-a"),
        )
    assert result["messages"][-1].text == "Halo!"


@pytest.mark.anyio
async def test_postgres_without_database_url_is_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(db.MissingDatabaseUrlError):
        async with db.open_postgres():
            pass


def test_ui_build_served_without_shadowing_api(tmp_path: Path) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>ui</title>")
    (tmp_path / "assets" / "app.js").write_text("console.log(1)")
    app = create_app(RecordingFactory(), db.open_memory, ui_dir=tmp_path)
    with TestClient(app) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "text/html" in page.headers["content-type"]
        assert client.get("/assets/app.js").status_code == 200
        # Route API tetap menang atas file statis.
        assert client.get("/health").json()["agent"] == "ready"
        assert client.get("/auth/me").status_code == 401
        assert client.get("/threads").status_code == 401


def test_without_ui_build_only_api(tmp_path: Path) -> None:
    app = create_app(RecordingFactory(), db.open_memory, ui_dir=tmp_path)
    with TestClient(app) as client:
        assert client.get("/").status_code == 404
        assert client.get("/health").status_code == 200
