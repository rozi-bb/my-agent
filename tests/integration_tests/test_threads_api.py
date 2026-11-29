"""Tes endpoint thread (protokol `useStream`) dengan Postgres asli + model palsu.

Server dijalankan dengan uvicorn sungguhan di port acak, karena stream SSE kita tidak
pernah selesai sendiri dan klien httpx tanpa jaringan (`ASGITransport`) baru memberi
respons setelah selesai. Jalankan: make test-db
"""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI
from httpx import AsyncClient, Response
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGenerationChunk

import agent as agent_module
import memory
from server import admin, db, threads
from server.app import create_app
from server.protocol import SessionRegistry, ThreadSession
from tests.integration_tests.test_postgres import _opener, db_url, no_tracing  # noqa: F401
from tests.unit_tests.fakes import ScriptedModel, scripted, write_call

pytestmark = [pytest.mark.db, pytest.mark.anyio]

PREFERENCE = "User suka jawaban pakai bullet point."
ALL_CHANNELS = ["values", "messages", "tools", "lifecycle", "input"]
TERMINAL = {"completed", "failed", "interrupted"}


# --- model palsu ------------------------------------------------------------------------


class GatedModel(ScriptedModel):
    """Model yang menunggu `gate` dibuka sebelum menjawab (untuk tes stop/timeout)."""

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


def _usage(i: int, o: int) -> dict[str, int]:
    return {"input_tokens": i, "output_tokens": o, "total_tokens": i + o}


# --- harness ----------------------------------------------------------------------------


@dataclass
class Harness:
    app: FastAPI
    client: AsyncClient
    pool: db.Pool
    user_id: str
    box: dict[str, ScriptedModel]

    def use(self, model: ScriptedModel) -> None:
        self.box["model"] = model

    def session(self, thread_id: str) -> ThreadSession:
        found = self.app.state.sessions.find(thread_id)
        assert found is not None
        return found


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
async def h(
    db_url: str,  # noqa: F811
    emails: tuple[str, str],
    tmp_path: Path,
) -> AsyncIterator[Harness]:
    box: dict[str, ScriptedModel] = {"model": scripted([])}
    model = DelegatingModel(messages=iter([]), box=box)

    def factory(checkpointer: Any, store: Any) -> Any:
        return agent_module.build_agent(
            model=model, checkpointer=checkpointer, store=store
        )

    app = create_app(factory, _opener(db_url), workspaces_dir=tmp_path)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=0,
            log_level="warning",
            timeout_graceful_shutdown=2,
        )
    )
    serving = asyncio.create_task(server.serve())
    for _ in range(500):
        if server.started:
            break
        await asyncio.sleep(0.01)
    assert server.started, "server tes tidak mau start"
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        async with AsyncClient(
            base_url=f"http://127.0.0.1:{port}", timeout=10
        ) as client:
            pool = app.state.storage.pool
            user_id = await _login(client, pool, emails[0])
            yield Harness(app, client, pool, user_id, box)
    finally:
        server.should_exit = True
        await serving


# --- helper protokol --------------------------------------------------------------------


async def _command(
    h: Harness, thread_id: str, method: str, params: dict[str, Any]
) -> Response:
    return await h.client.post(
        f"/threads/{thread_id}/commands",
        json={"id": 1, "method": method, "params": params},
    )


def _human(text: str) -> dict[str, Any]:
    return {"messages": [{"type": "human", "content": text}]}


async def _start(h: Harness, thread_id: str, text: str) -> str:
    response = await _command(
        h, thread_id, "run.start", {"assistant_id": "agent", "input": _human(text)}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["type"] == "success" and body["id"] == 1
    return body["result"]["run_id"]


async def _respond(
    h: Harness, thread_id: str, interrupt_id: str, response: Any
) -> Response:
    return await _command(
        h,
        thread_id,
        "input.respond",
        {"namespace": [], "interrupt_id": interrupt_id, "response": response},
    )


async def _finish(h: Harness, thread_id: str) -> None:
    task = h.session(thread_id).task
    assert task is not None
    await asyncio.wait_for(asyncio.shield(task), 10)


def _is_root_end(event: dict[str, Any]) -> bool:
    return (
        event["method"] == "lifecycle"
        and event["params"]["namespace"] == []
        and event["params"]["data"]["event"] in TERMINAL
    )


async def _read(
    h: Harness,
    thread_id: str,
    *,
    since: int | None = None,
    channels: list[str] | None = None,
    until: Callable[[dict[str, Any]], bool] = _is_root_end,
    started: asyncio.Event | None = None,
) -> list[dict[str, Any]]:
    """Baca stream SSE thread sampai `until` terpenuhi, lalu tutup koneksinya."""
    body: dict[str, Any] = {"channels": channels or ALL_CHANNELS}
    if since is not None:
        body["since"] = since
    events: list[dict[str, Any]] = []
    async with h.client.stream(
        "POST", f"/threads/{thread_id}/stream/events", json=body
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        if started:
            started.set()
        frame: dict[str, str] = {}
        async for line in response.aiter_lines():
            if line.startswith(":"):
                continue
            if line:
                key, _, value = line.partition(": ")
                frame[key] = value
                continue
            event = json.loads(frame["data"])
            assert frame["id"] == str(event["seq"])
            assert frame["event"] == event["method"]
            events.append(event)
            frame = {}
            if until(event):
                break
    return events


def _root_lifecycle(events: list[dict[str, Any]]) -> list[str]:
    return [
        e["params"]["data"]["event"]
        for e in events
        if e["method"] == "lifecycle" and e["params"]["namespace"] == []
    ]


def _text(
    events: list[dict[str, Any]], namespace: list[str] | None = None
) -> list[str]:
    return [
        e["params"]["data"]["delta"]["text"]
        for e in events
        if e["method"] == "messages"
        and e["params"]["namespace"] == (namespace or [])
        and e["params"]["data"]["event"] == "content-block-delta"
        and e["params"]["data"]["delta"].get("type") == "text-delta"
    ]


def _content_text(message: dict[str, Any]) -> str:
    """Isi pesan bisa string atau daftar blok `{type: text, text}`."""
    content = message["content"]
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content if b.get("type") == "text")


# --- alur dasar -------------------------------------------------------------------------


async def test_run_streams_protocol_events_and_records_usage(h: Harness) -> None:
    h.use(scripted([AIMessage("Halo juga, apa kabar?", usage_metadata=_usage(100, 6))]))
    thread_id = str(uuid.uuid4())  # dibuat browser, seperti `useStream`
    run_id = await _start(h, thread_id, "Halo! Ini pesan   pertama.")
    events = await _read(h, thread_id)

    assert _root_lifecycle(events) == ["running", "completed"]
    assert events[0]["event_id"] == f"synth:{run_id}:lc||running"
    assert events[-1]["event_id"] == f"synth:{run_id}:lc||completed"
    seqs = [e["seq"] for e in events]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert len({e["event_id"] for e in events}) == len(events)

    tokens = _text(events)
    assert len(tokens) > 1, "jawaban harus datang per potongan, bukan sekaligus"
    assert "".join(tokens) == "Halo juga, apa kabar?"
    [last_values] = [e for e in events if e["method"] == "values"][-1:]
    assert [m["type"] for m in last_values["params"]["data"]["messages"]] == [
        "human",
        "ai",
    ]

    rows = await db.usage_for_run(h.pool, run_id)
    assert [(r["status"], r["input_tokens"], r["output_tokens"]) for r in rows] == [
        ("done", 100, 6)
    ]
    listed = (await h.client.get("/threads")).json()
    assert listed[0]["id"] == thread_id
    assert listed[0]["title"] == "Halo! Ini pesan pertama."


async def test_live_stream_then_reconnect_with_since(h: Harness) -> None:
    h.use(scripted([AIMessage("Satu dua tiga empat.")]))
    thread_id = str(uuid.uuid4())
    # Thread baru belum punya baris: stream ditolak sampai pesan pertama terkirim.
    assert (
        await h.client.post(
            f"/threads/{thread_id}/stream/events", json={"channels": ["values"]}
        )
    ).status_code == 404
    await _start(h, thread_id, "Mulai")
    await _finish(h, thread_id)

    # Run berikutnya ditonton live dari awal.
    h.use(scripted([AIMessage("Lima enam tujuh.")]))
    opened = asyncio.Event()
    reading = asyncio.create_task(
        _read(
            h,
            thread_id,
            since=h.session(thread_id).seq,  # tanpa replay run pertama
            started=opened,
        )
    )
    await asyncio.wait_for(opened.wait(), 5)
    await _start(h, thread_id, "Lanjut")
    live = await asyncio.wait_for(reading, 10)
    assert _root_lifecycle(live) == ["running", "completed"]
    assert "".join(_text(live)) == "Lima enam tujuh."

    # Tersambung ulang: hanya event setelah `since`.
    cut = live[3]["seq"]
    replay = await _read(h, thread_id, since=cut)
    assert [e["seq"] for e in replay] == [e["seq"] for e in live if e["seq"] > cut]


async def test_second_message_continues_thread_and_state_is_hydrated(
    h: Harness,
) -> None:
    model = scripted([AIMessage("Satu."), AIMessage("Dua.")])
    h.use(model)
    thread_id = str(uuid.uuid4())
    await _start(h, thread_id, "Pesan pertama")
    await _finish(h, thread_id)
    await _start(h, thread_id, "Pesan kedua")
    await _finish(h, thread_id)
    texts = [m.text for m in model.seen[1]]
    assert "Pesan pertama" in texts and "Pesan kedua" in texts
    assert len((await h.client.get("/threads")).json()) == 1

    state = (await h.client.get(f"/threads/{thread_id}/state")).json()
    assert [m["type"] for m in state["values"]["messages"]] == ["human", "ai"] * 2
    assert _content_text(state["values"]["messages"][-1]) == "Dua."
    assert set(state["values"]) <= {"messages", "todos"}
    assert state["next"] == [] and state["tasks"] == []
    assert state["checkpoint"]["checkpoint_id"] and state["created_at"]
    assert (await h.client.post(f"/threads/{thread_id}/history", json={})).json() == []


async def test_subagent_events_and_tokens(h: Harness) -> None:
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
    h.use(
        scripted(
            [
                task,
                AIMessage("hasil sub", usage_metadata=_usage(7, 3)),
                AIMessage("Selesai.", usage_metadata=_usage(30, 2)),
            ]
        )
    )
    thread_id = str(uuid.uuid4())
    run_id = await _start(h, thread_id, "Riset X")
    events = await _read(h, thread_id)
    sub = [
        e
        for e in events
        if e["method"] == "lifecycle" and e["params"]["namespace"] != []
    ]
    assert [e["params"]["data"]["event"] for e in sub] == ["started", "completed"]
    namespace = sub[0]["params"]["namespace"]
    assert "".join(_text(events, namespace)) == "hasil sub"
    assert _root_lifecycle(events) == ["running", "completed"]
    rows = await db.usage_for_run(h.pool, run_id)
    assert sum(r["input_tokens"] for r in rows) == 57
    assert sum(r["output_tokens"] for r in rows) == 10


# --- kepemilikan, login, input tidak valid ------------------------------------------------


async def test_other_users_thread_is_404_everywhere(
    h: Harness, emails: tuple[str, str]
) -> None:
    h.use(scripted([AIMessage("Rahasia Ani.")]))
    thread_id = str(uuid.uuid4())
    run_id = await _start(h, thread_id, "Punya Ani")
    await _finish(h, thread_id)

    h.client.cookies.clear()
    await _login(h.client, h.pool, emails[1])
    start = await _command(h, thread_id, "run.start", {"input": _human("Intip")})
    assert start.status_code == 404
    assert start.json()["type"] == "error"
    assert (await _respond(h, thread_id, "x", {"decisions": []})).status_code == 404
    for response in (
        await h.client.post(
            f"/threads/{thread_id}/stream/events", json={"channels": ["values"]}
        ),
        await h.client.get(f"/threads/{thread_id}/state"),
        await h.client.post(f"/threads/{thread_id}/history", json={}),
        await h.client.post(f"/threads/{thread_id}/runs/{run_id}/cancel"),
        await h.client.get(f"/threads/{thread_id}/files"),
        await h.client.get(
            f"/threads/{thread_id}/files/content", params={"path": "/a"}
        ),
    ):
        assert response.status_code == 404
    assert (await h.client.get("/threads")).json() == []
    # Pemilik tidak berubah walaupun Budi mencoba memakai id yang sama.
    assert await db.thread_owner(h.pool, thread_id) == h.user_id
    bad = await _command(h, "bukan-uuid", "run.start", {"input": _human("Hai")})
    assert bad.status_code == 404


async def test_endpoints_need_login(h: Harness) -> None:
    h.client.cookies.clear()
    thread_id = str(uuid.uuid4())
    for response in (
        await _command(h, thread_id, "run.start", {"input": _human("Halo")}),
        await h.client.post(
            f"/threads/{thread_id}/stream/events", json={"channels": ["values"]}
        ),
        await h.client.get(f"/threads/{thread_id}/state"),
        await h.client.post(f"/threads/{thread_id}/runs/{uuid.uuid4()}/cancel"),
        await h.client.get("/threads"),
        await h.client.get(f"/threads/{thread_id}/files"),
    ):
        assert response.status_code == 401


@pytest.mark.parametrize(
    "params",
    [
        {"input": {"messages": []}},
        {"input": {"messages": [{"type": "ai", "content": "palsu"}]}},
        {"input": {"messages": [{"type": "human", "content": "   "}]}},
        {"input": _human("a") | {"messages": [{"type": "human", "content": "a"}] * 2}},
        {"input": _human("x" * (threads.MESSAGE_CHARS + 1))},
        {"input": None},
    ],
)
async def test_bad_run_input_is_rejected(h: Harness, params: dict[str, Any]) -> None:
    response = await _command(h, str(uuid.uuid4()), "run.start", params)
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_argument"
    assert (await h.client.get("/threads")).json() == []


async def test_unknown_command_and_channel(h: Harness) -> None:
    h.use(scripted([AIMessage("Oke.")]))
    thread_id = str(uuid.uuid4())
    await _start(h, thread_id, "Halo")
    await _finish(h, thread_id)
    response = await _command(h, thread_id, "state.fork", {})
    assert response.status_code == 400
    assert response.json() == {
        "type": "error",
        "id": 1,
        "error": "not_supported",
        "message": response.json()["message"],
    }
    bad = await h.client.post(
        f"/threads/{thread_id}/stream/events", json={"channels": ["rahasia"]}
    )
    assert bad.status_code == 400


async def test_text_blocks_and_client_message_id_are_kept(h: Harness) -> None:
    h.use(scripted([AIMessage("Oke.")]))
    thread_id = str(uuid.uuid4())
    message = {
        "type": "human",
        "id": "pesan-dari-browser",
        "content": [
            {"type": "text", "text": "Halo "},
            {"type": "text", "text": "dunia"},
        ],
    }
    response = await _command(
        h, thread_id, "run.start", {"input": {"messages": [message]}}
    )
    assert response.status_code == 200
    await _finish(h, thread_id)
    state = (await h.client.get(f"/threads/{thread_id}/state")).json()
    first = state["values"]["messages"][0]
    assert first["id"] == "pesan-dari-browser" and first["content"] == "Halo dunia"


# --- izin (interrupt) -------------------------------------------------------------------


async def _interrupted_thread(h: Harness, replies: list[AIMessage]) -> tuple[str, str]:
    h.use(scripted([write_call(memory.PROFILE_PATH, PREFERENCE), *replies]))
    thread_id = str(uuid.uuid4())
    await _start(h, thread_id, "Ingat ya, aku suka bullet point.")
    events = await _read(h, thread_id)
    assert _root_lifecycle(events) == ["running", "interrupted"]
    [request] = [e for e in events if e["method"] == "input.requested"]
    assert request["params"]["namespace"] == []
    return thread_id, request["params"]["data"]["interrupt_id"]


async def test_approve_memory_write(h: Harness) -> None:
    thread_id, interrupt_id = await _interrupted_thread(h, [AIMessage("Oke, kuingat.")])
    run_rows = await db.usage_for_run(h.pool, h.session(thread_id).run_id or "")
    assert {r["status"] for r in run_rows} <= {"interrupted"}

    # Saat halaman dibuka ulang, izin yang menunggu ada di `tasks[].interrupts`.
    state = (await h.client.get(f"/threads/{thread_id}/state")).json()
    [pending] = [i for t in state["tasks"] for i in t["interrupts"]]
    assert pending["id"] == interrupt_id
    action = pending["value"]["action_requests"][0]
    assert action["args"]["file_path"] == memory.PROFILE_PATH

    # Selama izin belum dijawab, pesan baru ditolak.
    busy = await _command(h, thread_id, "run.start", {"input": _human("Halo?")})
    assert busy.status_code == 409
    # Jumlah keputusan harus sama dengan jumlah permintaan izin.
    too_many = await _respond(
        h, thread_id, interrupt_id, {"decisions": [{"type": "approve"}] * 2}
    )
    assert too_many.status_code == 400
    unknown = await _respond(
        h, thread_id, "bukan-id", {"decisions": [{"type": "approve"}]}
    )
    assert unknown.status_code == 404
    assert unknown.json()["error"] == "no_such_interrupt"

    resumed = await _respond(
        h, thread_id, interrupt_id, {"decisions": [{"type": "approve"}]}
    )
    assert resumed.status_code == 200
    events = await _read(h, thread_id)
    assert _root_lifecycle(events) == ["running", "completed"]
    assert events[0]["event_id"].startswith(
        f"synth:{resumed.json()['result']['run_id']}:"
    )
    item = await h.app.state.storage.store.aget(("memories", h.user_id), "/profil.md")
    assert item is not None and PREFERENCE in str(item.value)

    again = await _respond(
        h, thread_id, interrupt_id, {"decisions": [{"type": "approve"}]}
    )
    assert again.status_code == 404


async def test_pending_approval_survives_server_restart(h: Harness) -> None:
    thread_id, interrupt_id = await _interrupted_thread(h, [AIMessage("Oke.")])
    # Server restart = penampung event hilang.
    h.app.state.sessions = SessionRegistry()
    events = await _read(h, thread_id, until=lambda e: e["method"] == "input.requested")
    [request] = events
    assert request["params"]["data"]["interrupt_id"] == interrupt_id
    assert request["event_id"] == f"synth:restored:input||{interrupt_id}"
    resumed = await _respond(
        h, thread_id, interrupt_id, {"decisions": [{"type": "approve"}]}
    )
    assert resumed.status_code == 200
    await _finish(h, thread_id)


async def test_reject_memory_write_with_reason(h: Harness) -> None:
    thread_id, interrupt_id = await _interrupted_thread(
        h, [AIMessage("Oke, tidak kusimpan.")]
    )
    resumed = await _respond(
        h,
        thread_id,
        interrupt_id,
        {"decisions": [{"type": "reject", "message": "Jangan."}]},
    )
    assert resumed.status_code == 200
    await _finish(h, thread_id)
    assert (
        await h.app.state.storage.store.aget(("memories", h.user_id), "/profil.md")
        is None
    )
    state = (await h.client.get(f"/threads/{thread_id}/state")).json()
    assert state["tasks"] == []


async def test_respond_all_and_bad_decisions(h: Harness) -> None:
    thread_id, interrupt_id = await _interrupted_thread(h, [AIMessage("Oke.")])
    for response in (
        {"decisions": [{"type": "edit"}]},
        {"decisions": []},
        {"approved": True},
        "approve",
    ):
        bad = await _respond(h, thread_id, interrupt_id, response)
        assert bad.status_code == 400, response
    # Bentuk `respondAll()` dari `useStream`: daftar jawaban per interrupt.
    resumed = await _command(
        h,
        thread_id,
        "input.respond",
        {
            "responses": [
                {
                    "namespace": [],
                    "interrupt_id": interrupt_id,
                    "response": {"decisions": [{"type": "approve"}]},
                }
            ]
        },
    )
    assert resumed.status_code == 200
    await _finish(h, thread_id)


# --- stop, timeout, error -------------------------------------------------------------


async def test_stop_running_run(h: Harness) -> None:
    model = _gated([AIMessage("Tidak akan sampai.")])
    h.use(model)
    thread_id = str(uuid.uuid4())
    try:
        run_id = await _start(h, thread_id, "Tugas panjang")
        assert await asyncio.to_thread(model.started.wait, 5)

        # Selama run jalan: pesan kedua ke thread yang sama ditolak.
        busy = await _command(h, thread_id, "run.start", {"input": _human("Satu lagi")})
        assert busy.status_code == 409
        wrong = await h.client.post(f"/threads/{thread_id}/runs/{uuid.uuid4()}/cancel")
        assert wrong.status_code == 404

        stopped = await h.client.post(f"/threads/{thread_id}/runs/{run_id}/cancel")
        assert stopped.status_code == 204
        events = await _read(h, thread_id)
        assert _root_lifecycle(events) == ["running", "interrupted"]
        assert not _text(events)
        again = await h.client.post(f"/threads/{thread_id}/runs/{run_id}/cancel")
        assert again.status_code == 404
        # Run yang di-stop tidak boleh terlihat masih jalan saat halaman dibuka ulang.
        state = (await h.client.get(f"/threads/{thread_id}/state")).json()
        assert state["next"] == [] and state["tasks"] == []
    finally:
        model.gate.set()


async def test_closing_stream_does_not_stop_run(h: Harness) -> None:
    model = _gated([AIMessage("Tetap jalan.")])
    h.use(model)
    thread_id = str(uuid.uuid4())
    try:
        run_id = await _start(h, thread_id, "Tugas")
        assert await asyncio.to_thread(model.started.wait, 5)
        # Tutup stream setelah event pertama (seperti tab browser ditutup).
        await _read(h, thread_id, until=lambda e: True)
    finally:
        model.gate.set()
    await _finish(h, thread_id)
    assert h.session(thread_id).subscribers == set()
    events = await _read(h, thread_id)
    assert _root_lifecycle(events)[-1] == "completed"
    assert events[-1]["event_id"] == f"synth:{run_id}:lc||completed"


async def test_run_timeout(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(threads, "RUN_TIMEOUT_SECONDS", 0.3)
    model = _gated([AIMessage("Telat.")])
    h.use(model)
    thread_id = str(uuid.uuid4())
    try:
        await _start(h, thread_id, "Lama")
        events = await _read(h, thread_id)
    finally:
        model.gate.set()
    assert _root_lifecycle(events) == ["running", "failed"]
    assert events[-1]["params"]["data"]["error"] == threads.TIMEOUT_MESSAGE


async def test_model_error_is_reported_without_details(h: Harness) -> None:
    broken = BrokenModel(messages=iter([]))
    broken.seen = []
    h.use(broken)
    thread_id = str(uuid.uuid4())
    await _start(h, thread_id, "Halo")
    events = await _read(h, thread_id)
    assert _root_lifecycle(events) == ["running", "failed"]
    raw = json.dumps(events)
    assert "rahasia" not in raw and "postgresql" not in raw


# --- file workspace ---------------------------------------------------------------------


async def test_list_and_download_workspace_files(h: Harness) -> None:
    h.use(scripted([write_call("/laporan.md", "# Judul\nisi"), AIMessage("Sudah.")]))
    thread_id = str(uuid.uuid4())
    await _start(h, thread_id, "Tulis laporan")
    await _finish(h, thread_id)

    listed = (await h.client.get(f"/threads/{thread_id}/files")).json()
    assert [(f["path"], f["size"]) for f in listed] == [("/laporan.md", 11)]

    response = await h.client.get(
        f"/threads/{thread_id}/files/content", params={"path": "/laporan.md"}
    )
    assert response.status_code == 200
    assert response.content == b"# Judul\nisi"
    assert response.headers["content-type"] == "application/octet-stream"
    assert (
        response.headers["content-disposition"] == 'attachment; filename="laporan.md"'
    )
    assert response.headers["x-content-type-options"] == "nosniff"

    missing = await h.client.get(
        f"/threads/{thread_id}/files/content", params={"path": "/memories/profil.md"}
    )
    assert missing.status_code == 404


async def test_sandbox_workspace_files_listed_and_downloaded(h: Harness) -> None:
    """File di /workspace sandbox (folder di laptop) ikut tampil; symlink tidak diikuti."""
    thread_id = str(uuid.uuid4())
    h.use(scripted([AIMessage("Halo.")]))
    await _start(h, thread_id, "Halo")
    await _finish(h, thread_id)

    folder = Path(h.app.state.workspaces_dir) / thread_id
    (folder / "data").mkdir(parents=True)
    (folder / "data" / "hasil.csv").write_text("a,b\n1,2\n")
    secret = folder.parent / "rahasia.txt"
    secret.write_text("jangan bocor")
    (folder / "bocor.txt").symlink_to(secret)

    listed = (await h.client.get(f"/threads/{thread_id}/files")).json()
    assert [(f["path"], f["size"]) for f in listed] == [
        ("/workspace/data/hasil.csv", 8)
    ]
    assert listed[0]["modified_at"]

    ok = await h.client.get(
        f"/threads/{thread_id}/files/content",
        params={"path": "/workspace/data/hasil.csv"},
    )
    assert ok.status_code == 200
    assert ok.content == b"a,b\n1,2\n"
    assert ok.headers["content-type"] == "application/octet-stream"

    for path in ["/workspace/bocor.txt", "/workspace/../rahasia.txt", "/workspace/"]:
        response = await h.client.get(
            f"/threads/{thread_id}/files/content", params={"path": path}
        )
        assert response.status_code == 404, path
