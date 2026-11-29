"""Tes endpoint chat dengan Postgres asli + model palsu (tanpa LLM). Jalankan: make test-db"""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGenerationChunk

import agent as agent_module
import memory
from server import admin, chat, db
from server.app import create_app
from tests.integration_tests.test_postgres import _opener, db_url, no_tracing  # noqa: F401
from tests.unit_tests.fakes import ScriptedModel, scripted, write_call

pytestmark = [pytest.mark.db, pytest.mark.anyio]

PREFERENCE = "User suka jawaban pakai bullet point."


class GatedModel(ScriptedModel):
    """Model yang menunggu `gate` dibuka sebelum menjawab (untuk tes batal/timeout)."""

    started: Any = None
    gate: Any = None

    def _stream(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> Iterator[ChatGenerationChunk]:
        self.started.set()
        self.gate.wait(10)
        yield from super()._stream(messages, *args, **kwargs)


class BrokenModel(ScriptedModel):
    def _stream(self, *args: Any, **kwargs: Any) -> Iterator[ChatGenerationChunk]:
        raise RuntimeError("rahasia: postgresql://user:pw@host/db")
        yield


class DelegatingModel(ScriptedModel):
    """Agent server dirakit sekali saat start; model ini meneruskan ke model milik tes."""

    box: Any = None

    def _stream(self, *args: Any, **kwargs: Any) -> Iterator[ChatGenerationChunk]:
        yield from self.box["model"]._stream(*args, **kwargs)

    def _generate(self, *args: Any, **kwargs: Any) -> Any:
        return self.box["model"]._generate(*args, **kwargs)


def _gated(replies: list[AIMessage]) -> GatedModel:
    model = GatedModel(
        messages=iter(replies), started=threading.Event(), gate=threading.Event()
    )
    model.seen = []
    return model


@dataclass
class Harness:
    app: FastAPI
    client: AsyncClient
    pool: db.Pool
    user_id: str


async def _login(client: AsyncClient, pool: db.Pool, email: str) -> str:
    user, password = await admin.set_password(pool, email)
    response = await client.post(
        "/auth/login", json={"email": email, "password": password}
    )
    assert response.status_code == 204
    return user.id


@pytest.fixture
def emails(monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    a, b = (f"{n}-{uuid.uuid4()}@contoh.com" for n in ("ani", "budi"))
    monkeypatch.setenv("ALLOWED_EMAILS", f"{a},{b}")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    return a, b


@pytest.fixture
def model_box() -> dict[str, ScriptedModel]:
    return {"model": scripted([])}


@pytest.fixture
async def h(
    db_url: str,  # noqa: F811
    emails: tuple[str, str],
    model_box: dict[str, ScriptedModel],
) -> AsyncIterator[Harness]:
    model = DelegatingModel(messages=iter([]), box=model_box)

    def factory(checkpointer: Any, store: Any) -> Any:
        return agent_module.build_agent(
            model=model, checkpointer=checkpointer, store=store
        )

    app = create_app(factory, _opener(db_url))
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            pool = app.state.storage.pool
            user_id = await _login(client, pool, emails[0])
            yield Harness(app, client, pool, user_id)


def _set_model(box: dict[str, ScriptedModel], model: ScriptedModel) -> None:
    box["model"] = model


def _events(response: Response) -> list[tuple[str, dict[str, Any]]]:
    assert response.headers["content-type"].startswith("text/event-stream")
    events = []
    for block in response.text.split("\n\n"):
        lines = [line for line in block.splitlines() if not line.startswith(":")]
        name = next((line[7:] for line in lines if line.startswith("event: ")), None)
        data = next((line[6:] for line in lines if line.startswith("data: ")), None)
        if name and data:
            events.append((name, json.loads(data)))
    return events


def _end(events: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    assert events[-1][0] == "end"
    return events[-1][1]


def _run_id(events: list[tuple[str, dict[str, Any]]]) -> str:
    assert events[0][0] == "run"
    return events[0][1]["run_id"]


def _usage(i: int, o: int) -> dict[str, int]:
    return {"input_tokens": i, "output_tokens": o, "total_tokens": i + o}


async def _chat(h: Harness, message: str, thread_id: str | None = None) -> Response:
    body: dict[str, Any] = {"message": message}
    if thread_id:
        body["thread_id"] = thread_id
    return await h.client.post("/chat", json=body)


# --- alur dasar -----------------------------------------------------------------------


async def test_chat_streams_tokens_and_records_usage(
    h: Harness, model_box: dict[str, ScriptedModel]
) -> None:
    _set_model(
        model_box,
        scripted([AIMessage("Halo juga, apa kabar?", usage_metadata=_usage(100, 6))]),
    )
    response = await _chat(h, "Halo! Ini pesan   pertama.")
    assert response.status_code == 200
    events = _events(response)
    thread_id = response.headers["x-thread-id"]
    assert events[0][1]["thread_id"] == thread_id

    tokens = [d["text"] for n, d in events if n == "token"]
    assert len(tokens) > 1, "jawaban harus datang per potongan, bukan sekaligus"
    assert "".join(tokens) == "Halo juga, apa kabar?"
    assert _end(events) == {"status": "done", "message": "", "usage": _usage(100, 6)}

    rows = await db.usage_for_run(h.pool, _run_id(events))
    assert [(r["status"], r["input_tokens"], r["output_tokens"]) for r in rows] == [
        ("done", 100, 6)
    ]

    listed = (await h.client.get("/threads")).json()
    assert listed[0]["id"] == thread_id
    assert listed[0]["title"] == "Halo! Ini pesan pertama."


async def test_second_message_continues_same_thread(
    h: Harness, model_box: dict[str, ScriptedModel]
) -> None:
    model = scripted([AIMessage("Satu."), AIMessage("Dua.")])
    _set_model(model_box, model)
    first = await _chat(h, "Pesan pertama")
    thread_id = first.headers["x-thread-id"]
    second = await _chat(h, "Pesan kedua", thread_id)
    assert second.headers["x-thread-id"] == thread_id
    assert _end(_events(second))["status"] == "done"
    texts = [m.text for m in model.seen[1]]
    assert "Pesan pertama" in texts and "Pesan kedua" in texts
    assert len((await h.client.get("/threads")).json()) == 1


async def test_subagent_events_and_tokens(
    h: Harness, model_box: dict[str, ScriptedModel]
) -> None:
    task = AIMessage(
        "",
        tool_calls=[
            {
                "name": "task",
                "args": {"description": "Cari X", "subagent_type": "general-purpose"},
                "id": "c1",
            }
        ],
        usage_metadata=_usage(20, 5),
    )
    _set_model(
        model_box,
        scripted(
            [
                task,
                AIMessage("hasil sub", usage_metadata=_usage(7, 3)),
                AIMessage("Selesai.", usage_metadata=_usage(30, 2)),
            ]
        ),
    )
    events = _events(await _chat(h, "Riset X"))
    assert [d["status"] for n, d in events if n == "subagent"] == [
        "started",
        "finished",
    ]
    assert _end(events)["usage"] == _usage(57, 10)
    rows = await db.usage_for_run(h.pool, _run_id(events))
    assert sum(r["input_tokens"] for r in rows) == 57


# --- kepemilikan dan login ------------------------------------------------------------


async def test_other_users_thread_is_404_everywhere(
    h: Harness, emails: tuple[str, str], model_box: dict[str, ScriptedModel]
) -> None:
    _set_model(model_box, scripted([AIMessage("Rahasia Ani.")]))
    thread_id = (await _chat(h, "Punya Ani")).headers["x-thread-id"]

    h.client.cookies.clear()
    await _login(h.client, h.pool, emails[1])
    assert (await _chat(h, "Intip", thread_id)).status_code == 404
    resume = await h.client.post(
        f"/chat/{thread_id}/resume", json={"decisions": [{"type": "approve"}]}
    )
    assert resume.status_code == 404
    assert (await h.client.post(f"/chat/{thread_id}/cancel")).status_code == 404
    assert (await h.client.get("/threads")).json() == []
    assert (await _chat(h, "Intip", "bukan-uuid")).status_code == 404


async def test_chat_endpoints_need_login(h: Harness) -> None:
    h.client.cookies.clear()
    thread_id = str(uuid.uuid4())
    assert (await _chat(h, "Halo")).status_code == 401
    assert (await h.client.get("/threads")).status_code == 401
    assert (await h.client.post(f"/chat/{thread_id}/cancel")).status_code == 401
    resume = await h.client.post(
        f"/chat/{thread_id}/resume", json={"decisions": [{"type": "approve"}]}
    )
    assert resume.status_code == 401


# --- izin (interrupt) -----------------------------------------------------------------


async def test_approve_memory_write(
    h: Harness, model_box: dict[str, ScriptedModel]
) -> None:
    _set_model(
        model_box,
        scripted(
            [write_call(memory.PROFILE_PATH, PREFERENCE), AIMessage("Oke, kuingat.")]
        ),
    )
    first = await _chat(h, "Ingat ya, aku suka bullet point.")
    thread_id = first.headers["x-thread-id"]
    events = _events(first)
    assert _end(events)["status"] == "interrupted"
    [interrupt] = [d for n, d in events if n == "interrupt"]
    assert interrupt["action_requests"][0]["args"]["file_path"] == memory.PROFILE_PATH

    # Selama izin belum dijawab, pesan baru ditolak.
    assert (await _chat(h, "Halo?", thread_id)).status_code == 409
    # Jumlah keputusan harus sama dengan jumlah permintaan izin.
    too_many = await h.client.post(
        f"/chat/{thread_id}/resume",
        json={"decisions": [{"type": "approve"}, {"type": "approve"}]},
    )
    assert too_many.status_code == 422

    resumed = await h.client.post(
        f"/chat/{thread_id}/resume", json={"decisions": [{"type": "approve"}]}
    )
    assert _end(_events(resumed))["status"] == "done"
    item = await h.app.state.storage.store.aget(("memories", h.user_id), "/profil.md")
    assert item is not None and PREFERENCE in str(item.value)

    again = await h.client.post(
        f"/chat/{thread_id}/resume", json={"decisions": [{"type": "approve"}]}
    )
    assert again.status_code == 409


async def test_reject_memory_write(
    h: Harness, model_box: dict[str, ScriptedModel]
) -> None:
    _set_model(
        model_box,
        scripted(
            [
                write_call(memory.PROFILE_PATH, PREFERENCE),
                AIMessage("Oke, tidak kusimpan."),
            ]
        ),
    )
    thread_id = (await _chat(h, "Ingat ya.")).headers["x-thread-id"]
    resumed = await h.client.post(
        f"/chat/{thread_id}/resume",
        json={"decisions": [{"type": "reject", "message": "Jangan."}]},
    )
    assert _end(_events(resumed))["status"] == "done"
    assert (
        await h.app.state.storage.store.aget(("memories", h.user_id), "/profil.md")
        is None
    )


async def test_bad_decision_type_is_rejected(h: Harness) -> None:
    response = await h.client.post(
        f"/chat/{uuid.uuid4()}/resume", json={"decisions": [{"type": "edit"}]}
    )
    assert response.status_code == 422


# --- batal, timeout, run bersamaan, error ---------------------------------------------


async def _latest_thread(h: Harness) -> str:
    for _ in range(50):
        listed = (await h.client.get("/threads")).json()
        if listed:
            return listed[0]["id"]
        await asyncio.sleep(0.05)
    raise AssertionError("thread tidak muncul")


async def test_cancel_running_chat(
    h: Harness, model_box: dict[str, ScriptedModel]
) -> None:
    model = _gated([AIMessage("Tidak akan sampai.")])
    _set_model(model_box, model)
    try:
        running = asyncio.create_task(_chat(h, "Tugas panjang"))
        assert await asyncio.to_thread(model.started.wait, 5)
        thread_id = await _latest_thread(h)

        # Selama run jalan: pesan kedua ke thread yang sama ditolak.
        assert (await _chat(h, "Satu lagi", thread_id)).status_code == 409

        cancelled = await h.client.post(f"/chat/{thread_id}/cancel")
        assert cancelled.json() == {"cancelled": True}
        events = _events(await asyncio.wait_for(running, 5))
        assert _end(events)["status"] == "cancelled"
        assert not [d for n, d in events if n == "token"]
        assert (await h.client.post(f"/chat/{thread_id}/cancel")).json() == {
            "cancelled": False
        }
    finally:
        model.gate.set()


async def test_run_timeout(
    h: Harness, model_box: dict[str, ScriptedModel], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat, "RUN_TIMEOUT_SECONDS", 0.3)
    model = _gated([AIMessage("Telat.")])
    _set_model(model_box, model)
    try:
        events = _events(await asyncio.wait_for(_chat(h, "Lama"), 5))
        assert _end(events)["status"] == "timeout"
    finally:
        model.gate.set()


async def test_model_error_is_reported_without_details(
    h: Harness, model_box: dict[str, ScriptedModel]
) -> None:
    broken = BrokenModel(messages=iter([]))
    broken.seen = []
    _set_model(model_box, broken)
    response = await _chat(h, "Halo")
    end = _end(_events(response))
    assert end["status"] == "error"
    assert "rahasia" not in response.text and "postgresql" not in response.text
