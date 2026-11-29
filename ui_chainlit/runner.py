"""Logika chat UI Chainlit, tanpa import `chainlit` (supaya bisa dites di venv utama).

UI React (`ui/`) bicara ke agent lewat server (`server/threads.py` + `useStream`).
UI Chainlit memanggil agent LANGSUNG dari Python, jadi pekerjaan server ditulis ulang
di sini dengan cara yang lebih sederhana:

- `run_turn()` menjalankan satu run (`agent.astream`, mode `messages` + `updates`),
  meneruskan token / tool / to-do ke `View`, lalu mengembalikan izin yang menunggu.
- Batas 5 menit, tombol stop (task dibatalkan), dan pencatatan token ke `usage_events`
  sama dengan server.
- `snapshot_files()` + `changed_files()`: file workspace yang baru/berubah setelah run.

`View` diisi `ui_chainlit/app.py` (cl.Message, cl.Step, cl.TaskList); unit test memakai
view palsu yang mencatat panggilan.
"""

from __future__ import annotations

import asyncio
import json
import logging
import posixpath
import re
import uuid
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from agent import Context
from sandbox import WORKDIR, list_workspace_files, read_workspace_file
from sandbox.docker_sandbox import SandboxError, check_thread_id
from server import db
from server.protocol import UNKNOWN_MODEL, clip, interrupt_payload, tool_output_text
from server.threads import (
    ERROR_MESSAGE,
    RUN_TIMEOUT_SECONDS,
    TIMEOUT_MESSAGE,
    file_bytes,
)

logger = logging.getLogger(__name__)

# Sama dengan label di UI React (`ui/src/ToolCard.tsx`).
TOOL_LABEL = {
    "web_search": "Cari di web",
    "fetch_url": "Buka halaman",
    "write_todos": "Update to-do",
    "write_file": "Tulis file",
    "edit_file": "Edit file",
    "read_file": "Baca file",
    "ls": "Lihat folder",
    "glob": "Cari file",
    "grep": "Cari isi file",
    "task": "Subagent",
    "execute": "Jalankan perintah",
}
_SKILL_PATH = re.compile(r"^/skills/([^/]+)/")

# Status run, sama dengan kolom `status` di `usage_events`.
DONE, INTERRUPTED, CANCELLED, TIMEOUT, ERROR = (
    "done",
    "interrupted",
    "cancelled",
    "timeout",
    "error",
)


# --- label tool -----------------------------------------------------------------------


def skill_name(name: str, args: Mapping[str, Any]) -> str | None:
    path = args.get("file_path")
    if name != "read_file" or not isinstance(path, str):
        return None
    found = _SKILL_PATH.match(path)
    return found.group(1) if found else None


def tool_title(name: str, args: Mapping[str, Any]) -> str:
    """Judul pendek untuk user, misalnya "Cari di web" atau "Pakai skill riset-web"."""
    if skill := skill_name(name, args):
        return f"Pakai skill {skill}"
    if name == "task":
        kind = args.get("subagent_type")
        return f"Subagent {kind}" if isinstance(kind, str) and kind else "Subagent"
    return TOOL_LABEL.get(name, name)


def tool_summary(name: str, args: Mapping[str, Any]) -> str:
    """Ringkasan satu baris argumen tool (query, URL, path, perintah)."""
    if skill_name(name, args):
        return ""
    for key in ("query", "url", "file_path", "path", "pattern", "description"):
        value = args.get(key)
        if isinstance(value, str):
            return clip(" ".join(value.split()), 120)
    command = args.get("command")
    if isinstance(command, str):
        return clip(command.split("\n")[0], 120)
    todos = args.get("todos")
    if name == "write_todos" and isinstance(todos, list):
        return f"{len(todos)} item"
    return ""


# --- view -----------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]
    # Kosong = agent utama. Isi = di dalam subagent (namespace LangGraph).
    namespace: tuple[str, ...] = ()

    @property
    def title(self) -> str:
        return tool_title(self.name, self.args)

    @property
    def summary(self) -> str:
        return tool_summary(self.name, self.args)


class View(Protocol):
    """Yang ditampilkan UI selama satu run."""

    async def token(self, text: str) -> None: ...
    async def tool_start(self, call: ToolCall) -> None: ...
    async def tool_end(self, call_id: str, output: str, error: bool) -> None: ...
    async def todos(self, todos: list[dict[str, str]]) -> None: ...


# --- izin -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Approval:
    """Satu interrupt `HumanInTheLoopMiddleware` (bisa berisi beberapa tool)."""

    interrupt_id: str
    actions: list[dict[str, Any]]
    # Keputusan yang boleh per tool (`approve`/`reject`).
    allowed: dict[str, list[str]]

    @classmethod
    def from_interrupt(cls, interrupt: Any) -> Approval:
        payload = interrupt_payload(getattr(interrupt, "value", None))
        allowed = {
            c["action_name"]: c["allowed_decisions"] for c in payload["review_configs"]
        }
        return cls(str(interrupt.id), payload["action_requests"], allowed)


def decision(kind: str, message: str | None = None) -> dict[str, str]:
    item = {"type": kind}
    if kind == "reject" and message:
        item["message"] = message
    return item


def resume_command(answers: Mapping[str, list[dict[str, str]]]) -> Command:
    """Jawaban semua izin → input run berikutnya (format sama dengan server)."""
    return Command(resume={iid: {"decisions": d} for iid, d in answers.items()})


# --- run ------------------------------------------------------------------------------


@dataclass
class RunResult:
    run_id: str
    status: str
    approvals: list[Approval] = field(default_factory=list)
    # Model → [token input, token output] (agent utama + subagent).
    usage: dict[str, list[int]] = field(default_factory=dict)
    error: str | None = None


def thread_config(thread_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id}}


async def pending_approvals(
    agent: CompiledStateGraph, thread_id: str
) -> list[Approval]:
    state = await agent.aget_state(thread_config(thread_id))
    return [Approval.from_interrupt(i) for i in state.interrupts]


def _usage_of(chunk: AIMessageChunk | AIMessage) -> tuple[int, int] | None:
    usage = chunk.usage_metadata
    if not usage:
        return None
    return int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)


class _Translator:
    """Item `astream(subgraphs=True)` → panggilan `View`."""

    def __init__(self, view: View) -> None:
        self.view = view
        self.usage: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        self.started: set[str] = set()
        self.ended: set[str] = set()

    async def feed(self, namespace: tuple[str, ...], mode: str, data: Any) -> None:
        if mode == "messages":
            await self._on_message(namespace, data)
        elif mode == "updates" and isinstance(data, dict):
            for node, update in data.items():
                if isinstance(update, dict):
                    await self._on_update(namespace, str(node), update)

    async def _on_message(self, namespace: tuple[str, ...], data: Any) -> None:
        chunk, metadata = data if isinstance(data, tuple) else (data, {})
        if not isinstance(chunk, AIMessageChunk | AIMessage):
            return
        metadata = metadata if isinstance(metadata, dict) else {}
        if used := _usage_of(chunk):
            model = str(metadata.get("ls_model_name") or UNKNOWN_MODEL)
            self.usage[model][0] += used[0]
            self.usage[model][1] += used[1]
        # Teks subagent tidak ditampilkan; hasilnya muncul sebagai output tool `task`.
        if not namespace and metadata.get("langgraph_node") == "model" and chunk.text:
            await self.view.token(chunk.text)

    async def _on_update(
        self, namespace: tuple[str, ...], node: str, update: dict[str, Any]
    ) -> None:
        messages = update.get("messages")
        for message in messages if isinstance(messages, list) else ():
            # Tool call hanya dari node `model`: setelah izin disetujui, node izin
            # mengirim ulang pesan AI yang sama.
            if isinstance(message, AIMessage) and node == "model":
                for call in message.tool_calls:
                    call_id = str(call.get("id") or uuid.uuid4())
                    if call_id in self.started:
                        continue
                    self.started.add(call_id)
                    args = (
                        call.get("args") if isinstance(call.get("args"), dict) else {}
                    )
                    await self.view.tool_start(
                        ToolCall(call_id, str(call.get("name", "")), args, namespace)
                    )
            elif isinstance(message, ToolMessage):
                call_id = str(message.tool_call_id)
                if call_id in self.ended:
                    continue
                self.ended.add(call_id)
                await self.view.tool_end(
                    call_id,
                    tool_output_text(message),
                    message.status == "error",
                )
        todos = update.get("todos")
        if not namespace and isinstance(todos, list):
            await self.view.todos(
                [
                    {
                        "content": str(t.get("content", "")),
                        "status": str(t.get("status", "")),
                    }
                    for t in todos
                    if isinstance(t, dict)
                ]
            )


async def run_turn(
    agent: CompiledStateGraph,
    agent_input: Any,
    *,
    thread_id: str,
    user_id: str,
    view: View,
    pool: db.Pool | None = None,
    timeout: float = RUN_TIMEOUT_SECONDS,
) -> RunResult:
    """Jalankan agent sampai selesai / minta izin / stop / timeout / error.

    Tombol stop = task pemanggil dibatalkan. Pembatalan ditangkap di sini supaya token
    yang sempat terpakai tetap tercatat; hasilnya status `cancelled`.
    """
    run_id = str(uuid.uuid4())
    translator = _Translator(view)
    config = {
        **thread_config(thread_id),
        # run_id yang sama dipakai di trace LangSmith dan tabel usage_events.
        "run_id": uuid.UUID(run_id),
        "metadata": {"user_id": user_id, "thread_id": thread_id, "ui": "chainlit"},
    }
    status, error = DONE, None
    try:
        async with asyncio.timeout(timeout):
            async for namespace, mode, data in agent.astream(
                agent_input,
                config=config,
                context=Context(user_id=user_id),
                stream_mode=["messages", "updates"],
                subgraphs=True,
            ):
                await translator.feed(tuple(namespace), mode, data)
    except TimeoutError:
        status, error = TIMEOUT, TIMEOUT_MESSAGE
    except asyncio.CancelledError:
        status = CANCELLED
        # Pembatalan sudah ditangani; lanjut mencatat token yang sempat terpakai.
        if task := asyncio.current_task():
            task.uncancel()
    except Exception:
        logger.exception("Run %s gagal", run_id)
        # Detail error hanya di log, tidak ditampilkan ke user.
        status, error = ERROR, ERROR_MESSAGE

    approvals: list[Approval] = []
    if status == DONE:
        approvals = await pending_approvals(agent, thread_id)
        if approvals:
            status = INTERRUPTED

    usage = dict(translator.usage)
    if pool is not None:
        try:
            await db.record_usage(
                pool,
                user_id=user_id,
                thread_id=thread_id,
                run_id=run_id,
                status=status,
                usage=[db.Usage(m, i, o) for m, (i, o) in usage.items()],
            )
        except Exception:
            logger.exception("Gagal mencatat token run %s", run_id)
    return RunResult(run_id, status, approvals, usage, error)


# --- file workspace -------------------------------------------------------------------

# Path → tanda versi (ukuran + waktu ubah). Beda tanda = file berubah.
Snapshot = dict[str, tuple[int, str]]


def sandbox_dir(workspaces_dir: Path | None, thread_id: str) -> Path | None:
    if workspaces_dir is None:
        return None
    try:
        check_thread_id(thread_id)
    except SandboxError:
        return None
    return workspaces_dir / thread_id


async def _state_files(agent: CompiledStateGraph, thread_id: str) -> dict[str, Any]:
    state = await agent.aget_state(thread_config(thread_id))
    files = (state.values or {}).get("files") or {}
    return files if isinstance(files, dict) else {}


async def snapshot_files(
    agent: CompiledStateGraph, thread_id: str, workspaces_dir: Path | None
) -> Snapshot:
    """Semua file workspace thread: di state (tanpa sandbox) + folder sandbox."""
    found: Snapshot = {}
    for path, data in (await _state_files(agent, thread_id)).items():
        modified = data.get("modified_at") if isinstance(data, dict) else None
        found[path] = (len(file_bytes(data)), str(modified))
    folder = sandbox_dir(workspaces_dir, thread_id)
    if folder is not None:
        for path, info in await asyncio.to_thread(list_workspace_files, folder):
            found[path] = (info.st_size, str(info.st_mtime_ns))
    return found


def changed_files(before: Snapshot, after: Snapshot) -> list[str]:
    return sorted(p for p, sig in after.items() if before.get(p) != sig)


async def read_file(
    agent: CompiledStateGraph,
    thread_id: str,
    workspaces_dir: Path | None,
    path: str,
) -> bytes | None:
    folder = sandbox_dir(workspaces_dir, thread_id)
    if folder is not None and path.startswith(WORKDIR + "/"):
        return await asyncio.to_thread(read_workspace_file, folder, path)
    files = await _state_files(agent, thread_id)
    return file_bytes(files[path]) if path in files else None


def download_name(path: str) -> str:
    """Nama file aman untuk diunduh (sama dengan server)."""
    name = posixpath.basename(path) or "file"
    return "".join(c if c.isalnum() or c in "._- " else "_" for c in name)


def pretty_args(args: Mapping[str, Any], limit: int = 1_500) -> str:
    return clip(json.dumps(args, ensure_ascii=False, indent=2, default=str), limit)
