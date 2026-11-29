"""Endpoint thread untuk UI `useStream` (docs/architecture.md bagian 5 dan 7.1).

Bentuk request/response mengikuti Agent Streaming Protocol v2, jadi hook `useStream`
dari `@langchain/react` bisa dipakai apa adanya lewat `HttpAgentServerAdapter`:

- `POST /threads/{id}/commands`              perintah `run.start` (kirim pesan) dan
                                             `input.respond` (jawab izin setuju/tolak)
- `POST /threads/{id}/stream/events`         stream SSE event thread (lihat protocol.py)
- `GET  /threads/{id}/state`                 isi chat terakhir (saat halaman dibuka ulang)
- `POST /threads/{id}/runs/{run_id}/cancel`  tombol stop
- `POST /threads/{id}/history`               selalu `[]` (fitur riwayat checkpoint belum ada)
- `GET  /threads`                            daftar chat milik user
- `GET  /threads/{id}/files`                 daftar file workspace thread
- `GET  /threads/{id}/files/content?path=`   download satu file workspace

Semua wajib login. Thread milik orang lain dijawab 404 (bukan 403) supaya
keberadaannya tidak ketahuan. Id thread dibuat browser (uuid acak); barisnya di tabel
`threads` dibuat saat pesan pertama.

Agent jalan di task terpisah, lepas dari koneksi browser: menutup tab tidak
menghentikan run (yang menghentikan: tombol stop atau batas 5 menit), dan browser yang
dibuka ulang bisa menonton run yang masih jalan. Run aktif dan penampung event ada di
memori proses, jadi server harus jalan dengan 1 worker.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import posixpath
import uuid
import warnings
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.sse import KEEPALIVE_COMMENT
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from pydantic import BaseModel, Field, ValidationError

from sandbox import WORKDIR, list_workspace_files, read_workspace_file
from sandbox.docker_sandbox import SandboxError, check_thread_id
from server import auth, db
from server.protocol import (
    COMPLETED,
    FAILED,
    INTERRUPTED,
    RunTranslator,
    SessionRegistry,
    Subscription,
    ThreadSession,
    interrupt_payload,
    lifecycle_event,
    serialize_values,
    valid_channel,
)

logger = logging.getLogger(__name__)

# `astream_events(version="v3")` masih berlabel beta di LangGraph; perilakunya dijaga tes.
warnings.filterwarnings("ignore", message="The v3 streaming protocol")

# Batas durasi satu run (PRD #13). Timeout Nginx nanti dibuat lebih panjang (Langkah 20).
RUN_TIMEOUT_SECONDS = 300
# Komentar SSE kosong tiap 15 detik selama tidak ada event, supaya koneksi tidak diputus
# proxy.
KEEPALIVE_SECONDS = 15
TITLE_CHARS = 80
MESSAGE_CHARS = 20_000
REJECT_MESSAGE_CHARS = 2_000

THREAD_NOT_FOUND = "Thread tidak ditemukan"
FILE_NOT_FOUND = "File tidak ditemukan"
RUN_ACTIVE = "Masih ada run yang jalan di thread ini. Tunggu selesai atau stop dulu."
PENDING_APPROVAL = "Ada izin yang menunggu jawaban. Setujui atau tolak dulu."
TIMEOUT_MESSAGE = "Run dihentikan karena lewat 5 menit."
ERROR_MESSAGE = "Terjadi kesalahan di server. Coba lagi."


# --- model ------------------------------------------------------------------------------


class ThreadOut(BaseModel):
    id: str
    title: str
    created_at: datetime


class FileOut(BaseModel):
    path: str
    size: int
    modified_at: str | None = None


class Decision(BaseModel):
    type: Literal["approve", "reject"]
    # Alasan menolak (opsional), diteruskan ke agent.
    message: str | None = Field(default=None, max_length=REJECT_MESSAGE_CHARS)


class HitlResponse(BaseModel):
    decisions: list[Decision] = Field(min_length=1, max_length=20)


class CommandError(Exception):
    """Dijawab sebagai `{type: "error", id, error, message}` (format protokol)."""

    def __init__(self, http_status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.code = code
        self.message = message


# --- helper -----------------------------------------------------------------------------


def _agent(request: Request) -> CompiledStateGraph:
    return request.app.state.agent


def _sessions(request: Request) -> SessionRegistry:
    return request.app.state.sessions


def _config(thread_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id}}


async def _check_owner(pool: db.Pool, user: db.User, thread_id: str) -> None:
    if await db.thread_owner(pool, thread_id) != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, THREAD_NOT_FOUND)


def _context(user: db.User) -> Any:
    # Di-import di sini, sama alasannya dengan server.app.default_agent_factory.
    from agent import Context

    return Context(user_id=user.id)


def _not_found() -> CommandError:
    return CommandError(status.HTTP_404_NOT_FOUND, "invalid_argument", THREAD_NOT_FOUND)


def _invalid(message: str) -> CommandError:
    return CommandError(status.HTTP_400_BAD_REQUEST, "invalid_argument", message)


def _busy(message: str) -> CommandError:
    return CommandError(status.HTTP_409_CONFLICT, "invalid_argument", message)


# --- menjalankan agent ------------------------------------------------------------------


async def _run_agent(
    agent: CompiledStateGraph,
    agent_input: Any,
    *,
    session: ThreadSession,
    pool: db.Pool,
    user: db.User,
    run_id: str,
) -> None:
    """Jalankan agent sampai selesai/izin/stop/timeout, kirim event ke penampung thread."""
    thread_id = session.thread_id
    translator = RunTranslator(run_id)
    session.publish(run_id, lifecycle_event(run_id, "running"))
    final, error, usage_status = COMPLETED, None, "done"
    config = {
        **_config(thread_id),
        # run_id yang sama dipakai di trace LangSmith, tabel usage_events, dan UI.
        "run_id": uuid.UUID(run_id),
        "metadata": {"user_id": user.id, "thread_id": thread_id},
    }
    stream: Any = None
    try:
        async with asyncio.timeout(RUN_TIMEOUT_SECONDS):
            stream = await agent.astream_events(
                agent_input, config=config, context=_context(user), version="v3"
            )
            async for event in stream:
                for item in translator.feed(event):
                    session.publish(run_id, item)
        if translator.interrupt_ids:
            final, usage_status = INTERRUPTED, "interrupted"
    except TimeoutError:
        final, error, usage_status = FAILED, TIMEOUT_MESSAGE, "timeout"
    except asyncio.CancelledError:
        # Tombol stop. Protokol tidak punya status "cancelled"; Agent Server juga
        # memakai "interrupted" untuk run yang dihentikan.
        final, usage_status = INTERRUPTED, "cancelled"
        # Pembatalan sudah ditangani di sini; lanjut mencatat token yang sempat terpakai.
        if task := asyncio.current_task():
            task.uncancel()
    except Exception:
        logger.exception("Run %s gagal", run_id)
        # Detail error hanya di log server, tidak dikirim ke browser.
        final, error, usage_status = FAILED, ERROR_MESSAGE, "error"
    finally:
        if stream is not None and final != COMPLETED and usage_status != "interrupted":
            try:
                await stream.abort()
            except Exception:
                logger.debug("Gagal menghentikan stream run %s", run_id, exc_info=True)

    usage = [db.Usage(model, i, o) for model, (i, o) in translator.usage.items()]
    try:
        await db.record_usage(
            pool,
            user_id=user.id,
            thread_id=thread_id,
            run_id=run_id,
            status=usage_status,
            usage=usage,
        )
    except Exception:
        logger.exception("Gagal mencatat token run %s", run_id)
    session.publish(run_id, lifecycle_event(run_id, final, error))


def _start(
    request: Request,
    session: ThreadSession,
    pool: db.Pool,
    user: db.User,
    agent_input: Any,
) -> str:
    # Tidak ada `await` antara cek dan daftar, jadi dua perintah bersamaan tidak bisa
    # sama-sama lolos.
    if session.active():
        raise _busy(RUN_ACTIVE)
    run_id = str(uuid.uuid4())
    task = asyncio.create_task(
        _run_agent(
            _agent(request),
            agent_input,
            session=session,
            pool=pool,
            user=user,
            run_id=run_id,
        )
    )
    session.begin_run(run_id, task)
    return run_id


async def _pending_interrupts(agent: CompiledStateGraph, thread_id: str) -> list[Any]:
    state = await agent.aget_state(_config(thread_id))
    return list(state.interrupts)


# --- perintah ---------------------------------------------------------------------------


def _human_text(agent_input: Any) -> tuple[str, str | None]:
    """Ambil teks (dan id) satu pesan user dari input `run.start`."""
    messages = agent_input.get("messages") if isinstance(agent_input, dict) else None
    if not isinstance(messages, list) or len(messages) != 1:
        raise _invalid("Input harus berisi tepat satu pesan.")
    message = messages[0]
    if not isinstance(message, dict):
        raise _invalid("Pesan tidak valid.")
    kind = message.get("type") or message.get("role")
    if kind not in ("human", "user"):
        raise _invalid("Pesan harus dari user.")
    content = message.get("content")
    if isinstance(content, list):
        content = "".join(
            str(b.get("text", ""))
            for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    if not isinstance(content, str) or not content.strip():
        raise _invalid("Pesan kosong.")
    if len(content) > MESSAGE_CHARS:
        raise _invalid(f"Pesan maksimal {MESSAGE_CHARS} karakter.")
    message_id = message.get("id")
    if not isinstance(message_id, str) or not 0 < len(message_id) <= 100:
        message_id = None
    return content, message_id


async def _run_start(
    request: Request, user: db.User, thread_id: str, params: dict[str, Any]
) -> dict[str, Any]:
    # `config`/`metadata` dari browser sengaja diabaikan: isinya (misal thread_id atau
    # user_id) tidak boleh ditentukan browser.
    text, message_id = _human_text(params.get("input"))
    pool = auth.require_pool(request)
    title = " ".join(text.split())[:TITLE_CHARS]
    owner = await db.ensure_thread(pool, thread_id, user.id, title)
    if owner != user.id:
        raise _not_found()
    session = _sessions(request).get(thread_id)
    if session.active():
        raise _busy(RUN_ACTIVE)
    if await _pending_interrupts(_agent(request), thread_id):
        raise _busy(PENDING_APPROVAL)
    message: dict[str, Any] = {"role": "user", "content": text}
    if message_id:
        # Id dari browser dipakai lagi supaya pesan yang sudah tampil tidak dobel.
        message["id"] = message_id
    run_id = _start(request, session, pool, user, {"messages": [message]})
    return {"run_id": run_id}


def _decisions(interrupt: Any, response: Any) -> dict[str, Any]:
    """Cek jawaban izin untuk satu interrupt, hasilnya siap dikirim ke agent."""
    try:
        parsed = HitlResponse.model_validate(response)
    except ValidationError as e:
        raise _invalid(
            "Jawaban izin harus {decisions: [{type: approve|reject}]}."
        ) from e
    payload = interrupt_payload(interrupt.value)
    actions = payload["action_requests"]
    if len(parsed.decisions) != len(actions):
        raise _invalid(
            f"Butuh {len(actions)} keputusan, dapat {len(parsed.decisions)}."
        )
    allowed = {
        c["action_name"]: c["allowed_decisions"] for c in payload["review_configs"]
    }
    decisions: list[dict[str, str]] = []
    for action, decision in zip(actions, parsed.decisions, strict=True):
        if decision.type not in allowed.get(action["name"], ["approve", "reject"]):
            raise _invalid(
                f"Keputusan {decision.type} tidak boleh untuk {action['name']}."
            )
        item = {"type": decision.type}
        if decision.type == "reject" and decision.message:
            item["message"] = decision.message
        decisions.append(item)
    return {"decisions": decisions}


async def _input_respond(
    request: Request, user: db.User, thread_id: str, params: dict[str, Any]
) -> dict[str, Any]:
    raw = params.get("responses")
    answers = raw if isinstance(raw, list) else [params]
    if not answers or len(answers) > 20:
        raise _invalid("Jawaban izin tidak valid.")
    pool = auth.require_pool(request)
    if await db.thread_owner(pool, thread_id) != user.id:
        raise _not_found()
    session = _sessions(request).get(thread_id)
    if session.active():
        raise _busy(RUN_ACTIVE)
    pending = {
        str(i.id): i for i in await _pending_interrupts(_agent(request), thread_id)
    }
    resume: dict[str, Any] = {}
    for answer in answers:
        interrupt_id = answer.get("interrupt_id") if isinstance(answer, dict) else None
        if not isinstance(interrupt_id, str) or interrupt_id not in pending:
            raise CommandError(
                status.HTTP_404_NOT_FOUND,
                "no_such_interrupt",
                "Izin ini sudah dijawab atau tidak ada.",
            )
        resume[interrupt_id] = _decisions(pending[interrupt_id], answer.get("response"))
    # Dipetakan per id interrupt, jadi aman juga kalau beberapa izin menunggu sekaligus.
    run_id = _start(request, session, pool, user, Command(resume=resume))
    return {"run_id": run_id}


COMMANDS = {"run.start": _run_start, "input.respond": _input_respond}


# --- endpoint ---------------------------------------------------------------------------

router = APIRouter(tags=["threads"])


@router.post("/threads/{thread_id}/commands")
async def commands(
    thread_id: str, request: Request, user: auth.CurrentUser
) -> JSONResponse:
    try:
        body = await request.json()
    except ValueError:
        body = None
    command_id = body.get("id") if isinstance(body, dict) else None
    try:
        if not isinstance(body, dict) or not isinstance(body.get("method"), str):
            raise _invalid("Perintah harus berbentuk {id, method, params}.")
        handler = COMMANDS.get(body["method"])
        if handler is None:
            raise CommandError(
                status.HTTP_400_BAD_REQUEST,
                "not_supported",
                f"Perintah {body['method']} belum didukung server ini.",
            )
        params = body.get("params")
        result = await handler(
            request, user, thread_id, params if isinstance(params, dict) else {}
        )
    except CommandError as e:
        return JSONResponse(
            {"type": "error", "id": command_id, "error": e.code, "message": e.message},
            status_code=e.http_status,
        )
    return JSONResponse({"type": "success", "id": command_id, "result": result})


class StreamRequest(BaseModel):
    channels: list[str] = Field(min_length=1, max_length=50)
    namespaces: list[list[str]] | None = Field(default=None, max_length=50)
    depth: int | None = Field(default=None, ge=0)
    since: int | None = Field(default=None, ge=0)


async def _sse(
    session: ThreadSession, subscription: Subscription, since: int | None
) -> AsyncIterator[bytes]:
    sub = session.subscribe(subscription, since)
    try:
        while True:
            try:
                frame = await asyncio.wait_for(sub.queue.get(), KEEPALIVE_SECONDS)
            except TimeoutError:
                yield KEEPALIVE_COMMENT
                continue
            yield frame
    finally:
        # Browser menutup stream. Run-nya tetap jalan.
        session.unsubscribe(sub)


@router.post("/threads/{thread_id}/stream/events", response_class=StreamingResponse)
async def stream_events(
    thread_id: str, body: StreamRequest, request: Request, user: auth.CurrentUser
) -> StreamingResponse:
    await _check_owner(auth.require_pool(request), user, thread_id)
    bad = [c for c in body.channels if not valid_channel(c)]
    if bad:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"Channel tidak dikenal: {bad[:5]}"
        )
    subscription = Subscription(
        channels=frozenset(body.channels),
        namespaces=tuple(tuple(ns) for ns in body.namespaces)
        if body.namespaces
        else None,
        depth=body.depth,
    )
    session = _sessions(request).get(thread_id)
    if not session.active():
        # Izin yang menunggu dikirim ulang, misal setelah server restart.
        session.restore_interrupts(
            await _pending_interrupts(_agent(request), thread_id)
        )
    return StreamingResponse(
        _sse(session, subscription, body.since),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # Matikan buffering Nginx supaya token langsung sampai (Langkah 20).
            "X-Accel-Buffering": "no",
        },
    )


def _checkpoint(config: Any, thread_id: str) -> dict[str, Any] | None:
    configurable = (config or {}).get("configurable") or {}
    checkpoint_id = configurable.get("checkpoint_id")
    if not checkpoint_id:
        return None
    return {
        "thread_id": thread_id,
        "checkpoint_ns": configurable.get("checkpoint_ns", ""),
        "checkpoint_id": checkpoint_id,
    }


@router.get("/threads/{thread_id}/state")
async def thread_state(
    thread_id: str, request: Request, user: auth.CurrentUser
) -> dict[str, Any]:
    """Isi thread untuk UI saat halaman dibuka. 404 = thread baru (belum ada pesan)."""
    await _check_owner(auth.require_pool(request), user, thread_id)
    state = await _agent(request).aget_state(_config(thread_id))
    if state.created_at is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, THREAD_NOT_FOUND)
    # Run yang di-stop/timeout/gagal meninggalkan `next` (node yang belum jalan) di
    # checkpoint. UI menganggap `next` berisi = run masih jalan dan menampilkan loading
    # terus, jadi `next` hanya dikirim kalau run memang jalan atau menunggu izin.
    session = _sessions(request).find(thread_id)
    running = session is not None and session.active()
    next_nodes = list(state.next) if running or state.interrupts else []
    tasks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for task in state.tasks:
        interrupts = [
            {"id": i.id, "value": interrupt_payload(i.value)} for i in task.interrupts
        ]
        seen.update(i["id"] for i in interrupts)
        if interrupts or running:
            tasks.append({"id": task.id, "name": task.name, "interrupts": interrupts})
    # Izin dari subagent tercatat di state utama tapi belum tentu di task utama.
    missing = [
        {"id": i.id, "value": interrupt_payload(i.value)}
        for i in state.interrupts
        if i.id not in seen
    ]
    if missing:
        tasks.append(
            {"id": "pending-approval", "name": "approval", "interrupts": missing}
        )
    return {
        "values": serialize_values(state.values),
        "next": next_nodes,
        "tasks": tasks,
        "checkpoint": _checkpoint(state.config, thread_id),
        "parent_checkpoint": _checkpoint(state.parent_config, thread_id),
        "metadata": {"step": (state.metadata or {}).get("step")},
        "created_at": state.created_at,
    }


@router.post("/threads/{thread_id}/history")
async def thread_history(
    thread_id: str, request: Request, user: auth.CurrentUser
) -> list[Any]:
    """`useStream` membaca riwayat checkpoint untuk fitur lanjutan; belum dipakai UI kita."""
    await _check_owner(auth.require_pool(request), user, thread_id)
    return []


@router.post(
    "/threads/{thread_id}/runs/{run_id}/cancel", status_code=status.HTTP_204_NO_CONTENT
)
async def cancel_run(
    thread_id: str, run_id: str, request: Request, user: auth.CurrentUser
) -> None:
    await _check_owner(auth.require_pool(request), user, thread_id)
    session = _sessions(request).find(thread_id)
    if session is None or not session.cancel(run_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Run tidak sedang jalan")


@router.get("/threads")
async def threads(request: Request, user: auth.CurrentUser) -> list[ThreadOut]:
    found = await db.list_threads(auth.require_pool(request), user.id)
    return [ThreadOut(id=t.id, title=t.title, created_at=t.created_at) for t in found]


# --- file workspace ---------------------------------------------------------------------


def _file_bytes(data: Any) -> bytes:
    """Isi `FileData` deepagents → bytes. Format lama menyimpan isi sebagai list baris."""
    if not isinstance(data, dict):
        return b""
    content = data.get("content", "")
    if isinstance(content, list):
        content = "\n".join(str(line) for line in content)
    if data.get("encoding") == "base64":
        return base64.b64decode(content)
    return str(content).encode()


async def _workspace_files(request: Request, thread_id: str) -> dict[str, Any]:
    """File workspace di state thread (tanpa sandbox, atau chat lama sebelum sandbox)."""
    state = await _agent(request).aget_state(_config(thread_id))
    files = (state.values or {}).get("files") or {}
    return files if isinstance(files, dict) else {}


def _sandbox_dir(request: Request, thread_id: str) -> Path | None:
    """Folder `/workspace` thread ini di laptop (`data/sandboxes/<id>`), kalau ada."""
    root = getattr(request.app.state, "workspaces_dir", None)
    if root is None:
        return None
    try:
        check_thread_id(thread_id)
    except SandboxError:
        return None
    return Path(root) / thread_id


@router.get("/threads/{thread_id}/files")
async def list_files(
    thread_id: str, request: Request, user: auth.CurrentUser
) -> list[FileOut]:
    """File yang ditulis agent di workspace thread ini (bukan `/memories/`)."""
    await _check_owner(auth.require_pool(request), user, thread_id)
    files = await _workspace_files(request, thread_id)
    found = [
        FileOut(
            path=path,
            size=len(_file_bytes(data)),
            modified_at=data.get("modified_at") if isinstance(data, dict) else None,
        )
        for path, data in sorted(files.items())
    ]
    folder = _sandbox_dir(request, thread_id)
    if folder is not None:
        for path, info in await asyncio.to_thread(list_workspace_files, folder):
            modified = datetime.fromtimestamp(info.st_mtime, tz=UTC).isoformat()
            found.append(FileOut(path=path, size=info.st_size, modified_at=modified))
    return found


@router.get("/threads/{thread_id}/files/content")
async def download_file(
    thread_id: str,
    request: Request,
    user: auth.CurrentUser,
    path: str = Query(min_length=1, max_length=1_000),
) -> Response:
    await _check_owner(auth.require_pool(request), user, thread_id)
    content: bytes | None = None
    folder = _sandbox_dir(request, thread_id)
    if folder is not None and path.startswith(WORKDIR + "/"):
        content = await asyncio.to_thread(read_workspace_file, folder, path)
    else:
        files = await _workspace_files(request, thread_id)
        if path in files:
            content = _file_bytes(files[path])
    if content is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, FILE_NOT_FOUND)
    name = posixpath.basename(path) or "file"
    safe_name = "".join(c if c.isalnum() or c in "._- " else "_" for c in name)
    return Response(
        content,
        # Selalu diunduh, tidak pernah dibuka sebagai halaman: isi file ditulis agent
        # (bisa dari teks web), jadi jangan sampai jadi HTML/JS yang jalan di situs kita.
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}"',
            "X-Content-Type-Options": "nosniff",
        },
    )
