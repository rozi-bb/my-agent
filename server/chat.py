"""Endpoint chat (docs/architecture.md bagian 5 dan 7.1).

- `POST /chat`                      kirim pesan, respons stream SSE (lihat server/stream.py)
- `POST /chat/{thread_id}/resume`   jawab permintaan izin (setuju/tolak), respons SSE
- `POST /chat/{thread_id}/cancel`   hentikan run yang sedang jalan
- `GET  /threads`                   daftar chat milik user

Semua wajib login. `thread_id` selalu dicek pemiliknya; thread milik orang lain
dijawab 404 (bukan 403) supaya keberadaannya tidak ketahuan.

Agent jalan di task terpisah yang mengisi antrean event; respons SSE membaca antrean
itu. Dengan begitu run bisa dibatalkan lewat `/cancel`, kena batas waktu 5 menit, atau
berhenti sendiri saat browser ditutup (supaya token tidak terbuang). Daftar run aktif
disimpan di memori proses, jadi server harus jalan dengan 1 worker.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from fastapi.sse import KEEPALIVE_COMMENT, format_sse_event
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from pydantic import BaseModel, Field

from server import auth, db
from server.stream import Event, StreamTranslator

logger = logging.getLogger(__name__)

# Batas durasi satu run (PRD #13). Timeout Nginx nanti dibuat lebih panjang (Langkah 20).
RUN_TIMEOUT_SECONDS = 300
# Komentar SSE kosong tiap 15 detik selama agent diam (misal menunggu web), supaya
# koneksi tidak diputus proxy.
KEEPALIVE_SECONDS = 15
TITLE_CHARS = 80

THREAD_NOT_FOUND = "Thread tidak ditemukan"
RUN_ACTIVE = (
    "Masih ada run yang jalan di thread ini. Tunggu selesai atau batalkan dulu."
)
PENDING_APPROVAL = (
    "Ada izin yang menunggu jawaban. Jawab dulu lewat /chat/{thread_id}/resume."
)
NO_PENDING_APPROVAL = "Tidak ada izin yang menunggu jawaban di thread ini."


# --- model request/response -----------------------------------------------------------


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=20_000)
    thread_id: str | None = None


class Decision(BaseModel):
    type: Literal["approve", "reject"]
    # Alasan menolak (opsional), diteruskan ke agent.
    message: str | None = Field(default=None, max_length=2_000)


class ResumeRequest(BaseModel):
    decisions: list[Decision] = Field(min_length=1, max_length=20)


class ThreadOut(BaseModel):
    id: str
    title: str
    created_at: datetime


class CancelOut(BaseModel):
    cancelled: bool


# --- run aktif ------------------------------------------------------------------------


class RunRegistry:
    """Run yang sedang jalan, satu per thread."""

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def active(self, thread_id: str) -> bool:
        task = self._tasks.get(thread_id)
        return task is not None and not task.done()

    def add(self, thread_id: str, task: asyncio.Task[None]) -> None:
        self._tasks[thread_id] = task

        def _forget(done: asyncio.Task[None]) -> None:
            if self._tasks.get(thread_id) is done:
                del self._tasks[thread_id]

        task.add_done_callback(_forget)

    def cancel(self, thread_id: str) -> bool:
        if not self.active(thread_id):
            return False
        self._tasks[thread_id].cancel()
        return True

    async def cancel_all(self) -> None:
        """Dipanggil saat server berhenti, supaya token run yang terpotong tetap tercatat."""
        tasks = [t for t in self._tasks.values() if not t.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


# --- helper ---------------------------------------------------------------------------


def _agent(request: Request) -> CompiledStateGraph:
    return request.app.state.agent


def _runs(request: Request) -> RunRegistry:
    return request.app.state.runs


async def _check_owner(pool: db.Pool, user: db.User, thread_id: str) -> None:
    if await db.thread_owner(pool, thread_id) != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, THREAD_NOT_FOUND)


async def _pending_interrupts(
    agent: CompiledStateGraph, thread_id: str
) -> tuple[Any, ...]:
    state = await agent.aget_state({"configurable": {"thread_id": thread_id}})
    return tuple(state.interrupts)


def _context(user: db.User) -> Any:
    # Di-import di sini, sama alasannya dengan server.app.default_agent_factory.
    from agent import Context

    return Context(user_id=user.id)


def _sse_bytes(event: Event) -> bytes:
    data = json.dumps(event.data, ensure_ascii=False, default=str)
    return format_sse_event(event=event.name, data_str=data)


async def _produce(
    agent: CompiledStateGraph,
    agent_input: Any,
    *,
    queue: asyncio.Queue[Event | None],
    pool: db.Pool,
    user: db.User,
    thread_id: str,
    run_id: str,
) -> None:
    """Jalankan agent sampai selesai/izin/batal/timeout, kirim event ke antrean."""
    translator = StreamTranslator()
    run_status, message = "done", ""
    await queue.put(Event("run", {"run_id": run_id, "thread_id": thread_id}))
    config = {
        "configurable": {"thread_id": thread_id},
        # run_id yang sama dipakai di trace LangSmith dan tabel usage_events.
        "run_id": uuid.UUID(run_id),
        "metadata": {"user_id": user.id, "thread_id": thread_id},
    }
    try:
        async with asyncio.timeout(RUN_TIMEOUT_SECONDS):
            async for namespace, mode, data in agent.astream(
                agent_input,
                config=config,
                context=_context(user),
                stream_mode=["messages", "updates"],
                subgraphs=True,
            ):
                for event in translator.feed(namespace, mode, data):
                    await queue.put(event)
        if translator.interrupted:
            run_status = "interrupted"
    except TimeoutError:
        run_status, message = "timeout", "Run dihentikan karena lewat 5 menit."
    except asyncio.CancelledError:
        run_status, message = "cancelled", "Run dibatalkan."
        # Pembatalan sudah ditangani di sini; lanjut mencatat token yang sempat terpakai.
        if task := asyncio.current_task():
            task.uncancel()
    except Exception:
        logger.exception("Run %s gagal", run_id)
        # Detail error hanya di log server, tidak dikirim ke browser.
        run_status, message = "error", "Terjadi kesalahan di server. Coba lagi."

    usage = [db.Usage(model, i, o) for model, (i, o) in translator.usage.items()]
    try:
        await db.record_usage(
            pool,
            user_id=user.id,
            thread_id=thread_id,
            run_id=run_id,
            status=run_status,
            usage=usage,
        )
    except Exception:
        logger.exception("Gagal mencatat token run %s", run_id)
    await queue.put(
        Event(
            "end",
            {
                "status": run_status,
                "message": message,
                "usage": translator.usage_totals(),
            },
        )
    )
    await queue.put(None)


async def _sse(
    queue: asyncio.Queue[Event | None], task: asyncio.Task[None]
) -> AsyncIterator[bytes]:
    try:
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), KEEPALIVE_SECONDS)
            except TimeoutError:
                yield KEEPALIVE_COMMENT
                continue
            if event is None:
                return
            yield _sse_bytes(event)
    finally:
        # Browser ditutup/putus → run dihentikan supaya tidak buang token.
        if not task.done():
            task.cancel()


def _start_run(
    request: Request, pool: db.Pool, user: db.User, thread_id: str, agent_input: Any
) -> StreamingResponse:
    # Tidak ada `await` antara cek dan daftar, jadi dua request bersamaan tidak bisa
    # sama-sama lolos.
    runs = _runs(request)
    if runs.active(thread_id):
        raise HTTPException(status.HTTP_409_CONFLICT, RUN_ACTIVE)
    queue: asyncio.Queue[Event | None] = asyncio.Queue()
    task = asyncio.create_task(
        _produce(
            _agent(request),
            agent_input,
            queue=queue,
            pool=pool,
            user=user,
            thread_id=thread_id,
            run_id=str(uuid.uuid4()),
        )
    )
    runs.add(thread_id, task)
    return StreamingResponse(
        _sse(queue, task),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # Matikan buffering Nginx supaya token langsung sampai (Langkah 20).
            "X-Accel-Buffering": "no",
            "X-Thread-Id": thread_id,
        },
    )


# --- endpoint -------------------------------------------------------------------------

router = APIRouter(tags=["chat"])


@router.post("/chat", response_class=StreamingResponse)
async def chat(
    body: ChatRequest, request: Request, user: auth.CurrentUser
) -> StreamingResponse:
    pool = auth.require_pool(request)
    if body.thread_id is None:
        title = " ".join(body.message.split())[:TITLE_CHARS]
        thread_id = await db.create_thread(pool, user.id, title)
    else:
        thread_id = body.thread_id
        await _check_owner(pool, user, thread_id)
        if not _runs(request).active(thread_id) and await _pending_interrupts(
            _agent(request), thread_id
        ):
            raise HTTPException(status.HTTP_409_CONFLICT, PENDING_APPROVAL)
    agent_input = {"messages": [{"role": "user", "content": body.message}]}
    return _start_run(request, pool, user, thread_id, agent_input)


@router.post("/chat/{thread_id}/resume", response_class=StreamingResponse)
async def resume(
    thread_id: str, body: ResumeRequest, request: Request, user: auth.CurrentUser
) -> StreamingResponse:
    pool = auth.require_pool(request)
    await _check_owner(pool, user, thread_id)
    if _runs(request).active(thread_id):
        raise HTTPException(status.HTTP_409_CONFLICT, RUN_ACTIVE)
    interrupts = await _pending_interrupts(_agent(request), thread_id)
    if len(interrupts) != 1:
        raise HTTPException(status.HTTP_409_CONFLICT, NO_PENDING_APPROVAL)
    value = interrupts[0].value if isinstance(interrupts[0].value, dict) else {}
    needed = len(value.get("action_requests", []))
    if len(body.decisions) != needed:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Butuh {needed} keputusan, dapat {len(body.decisions)}.",
        )
    decisions: list[dict[str, str]] = []
    for d in body.decisions:
        decision = {"type": d.type}
        if d.type == "reject" and d.message:
            decision["message"] = d.message
        decisions.append(decision)
    return _start_run(
        request, pool, user, thread_id, Command(resume={"decisions": decisions})
    )


@router.post("/chat/{thread_id}/cancel")
async def cancel(thread_id: str, request: Request, user: auth.CurrentUser) -> CancelOut:
    await _check_owner(auth.require_pool(request), user, thread_id)
    return CancelOut(cancelled=_runs(request).cancel(thread_id))


@router.get("/threads")
async def threads(request: Request, user: auth.CurrentUser) -> list[ThreadOut]:
    found = await db.list_threads(auth.require_pool(request), user.id)
    return [ThreadOut(id=t.id, title=t.title, created_at=t.created_at) for t in found]
