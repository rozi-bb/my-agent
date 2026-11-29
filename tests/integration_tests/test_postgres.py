"""Tes server dengan Postgres asli (tanpa LLM). Jalankan: make db && uv run pytest -m db

Memakai database `my_agent_test` (dibuat docker-compose), bukan database dev.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessage, BaseMessage
from langgraph.store.base import BaseStore
from langgraph.types import Checkpointer, Command
from langsmith import tracing_context

import agent as agent_module
import memory
from server import db
from server.app import create_app
from tests.unit_tests.fakes import ScriptedModel, scripted, write_call

pytestmark = [pytest.mark.db, pytest.mark.anyio]

PREFERENCE = "User suka jawaban pakai bullet point."


def _test_database_url() -> str | None:
    if url := os.getenv("TEST_DATABASE_URL"):
        return url
    if not (url := os.getenv("DATABASE_URL")):
        return None
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path="/my_agent_test"))


@pytest.fixture(autouse=True)
def no_tracing() -> Iterator[None]:
    """Tanpa trace ke LangSmith: tracing ikut memanggil model palsu dan menghabiskan naskahnya."""
    with tracing_context(enabled=False):
        yield


@pytest.fixture(scope="module")
def db_url() -> str:
    url = _test_database_url()
    if not url:
        pytest.skip("DATABASE_URL belum diisi di .env")
    try:
        psycopg.connect(url, connect_timeout=3).close()
    except psycopg.OperationalError:
        pytest.skip("Postgres test belum jalan (make db)")
    return url


def _opener(url: str) -> Callable[[], AbstractAsyncContextManager[db.Storage]]:
    return lambda: db.open_postgres(url)


def _factory(model: ScriptedModel) -> Callable[[Checkpointer, BaseStore], Any]:
    return lambda c, s: agent_module.build_agent(model=model, checkpointer=c, store=s)


def _run(user_id: str, thread_id: str) -> dict[str, Any]:
    return {
        "config": {"configurable": {"thread_id": thread_id}},
        "context": agent_module.Context(user_id=user_id),
    }


def _say(text: str) -> dict[str, Any]:
    return {"messages": [{"role": "user", "content": text}]}


@pytest.fixture
async def storage(db_url: str) -> AsyncIterator[db.Storage]:
    async with db.open_postgres(db_url) as storage:
        yield storage


async def test_health_reports_database_ok(db_url: str) -> None:
    app = create_app(_factory(scripted([])), _opener(db_url))
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "agent": "ready", "db": "ok"}


async def test_setup_is_safe_to_run_twice(db_url: str) -> None:
    for _ in range(2):
        async with db.open_postgres(db_url):
            pass


async def test_memory_and_chat_survive_server_restart(db_url: str) -> None:
    user_id = f"user-{uuid.uuid4()}"
    other_user = f"user-{uuid.uuid4()}"
    old_thread, new_thread = str(uuid.uuid4()), str(uuid.uuid4())

    # Server pertama: user minta diingat, lalu menyetujui tulis memory.
    first = create_app(
        _factory(
            scripted([write_call(memory.PROFILE_PATH, PREFERENCE), AIMessage("Oke.")])
        ),
        _opener(db_url),
    )
    async with first.router.lifespan_context(first):
        agent = first.state.agent
        paused = await agent.ainvoke(
            _say("Ingat ya, aku suka bullet point."), **_run(user_id, old_thread)
        )
        assert paused["__interrupt__"]
        await agent.ainvoke(
            Command(resume={"decisions": [{"type": "approve"}]}),
            **_run(user_id, old_thread),
        )

    # Server kedua (restart): proses baru, pool baru, agent baru.
    model = scripted([AIMessage("Halo!"), AIMessage("Halo juga!")])
    second = create_app(_factory(model), _opener(db_url))
    try:
        async with second.router.lifespan_context(second):
            agent = second.state.agent
            await agent.ainvoke(_say("Halo"), **_run(user_id, new_thread))
            await agent.ainvoke(_say("Halo"), **_run(other_user, str(uuid.uuid4())))
            old = await agent.aget_state({"configurable": {"thread_id": old_thread}})

        prompts: list[list[BaseMessage]] = model.seen
        assert PREFERENCE in str(prompts[0][0].content), (
            "memory user hilang setelah restart"
        )
        assert PREFERENCE not in str(prompts[1][0].content), "memory bocor ke user lain"
        texts = [m.text for m in old.values["messages"]]
        assert "Ingat ya, aku suka bullet point." in texts
        assert texts[-1] == "Oke."
    finally:
        async with db.open_postgres(db_url) as storage:
            await storage.store.adelete(("memories", user_id), "/profil.md")


async def test_users_are_unique_by_email(storage: db.Storage) -> None:
    assert storage.pool is not None
    email = f"Teman-{uuid.uuid4()}@Example.com"
    first = await db.get_or_create_user(storage.pool, email)
    again = await db.get_or_create_user(storage.pool, f"  {email.lower()} ")
    assert first == again
    uuid.UUID(first)


async def test_thread_owner(storage: db.Storage) -> None:
    pool = storage.pool
    assert pool is not None
    owner = await db.get_or_create_user(pool, f"a-{uuid.uuid4()}@example.com")
    thread_id = await db.create_thread(pool, owner, "Riset framework")
    assert await db.thread_owner(pool, thread_id) == owner
    assert await db.thread_owner(pool, str(uuid.uuid4())) is None
    assert await db.thread_owner(pool, "bukan-uuid'; DROP TABLE threads;--") is None


async def test_thread_needs_existing_user(storage: db.Storage) -> None:
    assert storage.pool is not None
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        await db.create_thread(storage.pool, str(uuid.uuid4()))


async def test_thread_page_search_detail_and_rename(storage: db.Storage) -> None:
    """Dipakai sidebar Chainlit (`ui_chainlit/data_layer.py`)."""
    pool = storage.pool
    assert pool is not None
    owner = await db.get_or_create_user(pool, f"p-{uuid.uuid4()}@example.com")
    other = await db.get_or_create_user(pool, f"q-{uuid.uuid4()}@example.com")
    ids = [await db.create_thread(pool, owner, f"Chat {i} 100%") for i in range(5)]
    await db.create_thread(pool, other, "Chat orang lain")

    first = await db.list_threads_page(pool, owner, limit=2)
    second = await db.list_threads_page(pool, owner, limit=2, after=first[-1].id)
    rest = await db.list_threads_page(pool, owner, limit=10, after=second[-1].id)
    # Terbaru dulu, tiap halaman lanjut dari halaman sebelumnya, tanpa thread user lain.
    assert [t.id for t in first + second + rest] == ids[::-1]
    assert await db.list_threads_page(pool, owner, limit=2, after="bukan-uuid") == []

    found = await db.list_threads_page(pool, owner, limit=10, search=" chat 3 ")
    assert [t.id for t in found] == [ids[3]]
    # "%" dicari apa adanya, bukan wildcard.
    assert len(await db.list_threads_page(pool, owner, limit=10, search="100%")) == 5
    assert await db.list_threads_page(pool, owner, limit=10, search="1_0") == []

    detail = await db.thread_detail(pool, ids[0])
    assert detail is not None
    assert detail.title == "Chat 0 100%" and detail.owner.id == owner
    assert detail.owner.email.startswith("p-")
    assert await db.thread_detail(pool, str(uuid.uuid4())) is None
    assert await db.thread_detail(pool, "bukan-uuid") is None

    assert await db.rename_thread(pool, ids[0], owner, "Judul baru")
    assert (await db.thread_detail(pool, ids[0])).title == "Judul baru"  # type: ignore[union-attr]
    # Thread milik orang lain tidak bisa diganti namanya.
    assert not await db.rename_thread(pool, ids[1], other, "Dibajak")
    assert (await db.thread_detail(pool, ids[1])).title == "Chat 1 100%"  # type: ignore[union-attr]
