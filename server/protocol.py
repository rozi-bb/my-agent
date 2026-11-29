"""Bahasa stream `useStream` (Agent Streaming Protocol v2) untuk server kita.

UI memakai hook `useStream` dari `@langchain/react` lewat `HttpAgentServerAdapter`.
Hook itu bicara "Agent Streaming Protocol v2": perintah (`run.start`, `input.respond`)
dikirim lewat POST, dan event datang lewat satu stream SSE per thread. File ini
mengubah stream agent kita ke format itu; endpoint-nya ada di `server/threads.py`.

Sumber event: `agent.astream_events(..., version="v3")` dari LangGraph. Formatnya sudah
hampir sama dengan protokol, tinggal dirapikan:
- `messages`: data `(event, metadata)` → data `event` saja, nama node pindah ke `node`.
  Token tiap model dijumlahkan dari `message-finish.usage` (termasuk subagent).
- `tools`: hasil tool (objek Python) diubah jadi teks pendek.
- `lifecycle` subagent: namespace-nya dipindah ke tempat yang dibaca UI.
- `values`: hanya `messages` (sudah jadi JSON) dan `todos`; izin yang menunggu
  (`interrupts`) jadi event `input.requested`.
- `lifecycle` run utama (running/completed/interrupted/failed) dibuat server sendiri.

Setiap event dapat nomor urut (`seq`) dan disimpan di penampung per thread. Browser yang
tersambung ulang mengirim `since` (seq terakhir yang dia terima) dan mendapat event
setelahnya. Penampung ada di memori proses, jadi server tetap wajib 1 worker.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import BaseMessage, ToolMessage
from langgraph.types import Command

# --- batas ukuran ---------------------------------------------------------------------

# Isi tool (hasil web, isi file) bisa panjang dan berisi teks dari luar. UI cukup melihat
# cuplikannya; isi lengkap tetap ada di state thread.
TOOL_TEXT_CHARS = 2_000
# Event per thread yang disimpan untuk browser yang tersambung ulang.
BUFFER_EVENTS = 20_000
# Penampung thread yang diam (tanpa run dan tanpa browser) selama ini dibuang dari memori.
SESSION_IDLE_SECONDS = 600

GRAPH_NAME = "my-agent"
# Pengganti run id untuk event izin yang dikirim ulang setelah server restart.
RESTORED_RUN = "restored"
UNKNOWN_MODEL = "unknown"
ROOT: list[str] = []

# Channel yang boleh diminta browser (sama dengan Agent Server), plus `custom:<nama>`.
CHANNELS = frozenset(
    {
        "values",
        "updates",
        "messages",
        "tools",
        "custom",
        "lifecycle",
        "input",
        "tasks",
        "checkpoints",
    }
)

# Status akhir run utama di `lifecycle`.
COMPLETED, INTERRUPTED, FAILED = "completed", "interrupted", "failed"


# --- helper JSON ----------------------------------------------------------------------


def clip(text: str, limit: int = TOOL_TEXT_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def _jsonable(value: Any) -> Any:
    """Objek Python apa pun → bentuk yang aman untuk JSON."""
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _clip_value(value: Any) -> Any:
    """Potong string panjang di dalam dict/list (argumen tool, misal isi file)."""
    if isinstance(value, str):
        return clip(value)
    if isinstance(value, dict):
        return {str(k): _clip_value(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_clip_value(v) for v in value]
    if value is None or isinstance(value, bool | int | float):
        return value
    return clip(str(value))


def message_text(message: BaseMessage) -> str:
    return message.text if isinstance(message.text, str) else str(message.content)


def tool_output_text(output: Any) -> str:
    """Hasil tool → teks. Tool bisa mengembalikan ToolMessage, Command, atau nilai biasa."""
    if isinstance(output, ToolMessage):
        return message_text(output)
    if isinstance(output, Command):
        update = output.update if isinstance(output.update, dict) else {}
        messages = update.get("messages") or []
        texts = [message_text(m) for m in messages if isinstance(m, ToolMessage)]
        return "\n".join(texts)
    if isinstance(output, str):
        return output
    return json.dumps(output, ensure_ascii=False, default=str)


# --- pesan + state ----------------------------------------------------------------------


def serialize_message(message: BaseMessage) -> dict[str, Any]:
    """Pesan LangChain → bentuk JSON yang dibaca `useStream` (sama dengan Agent Server)."""
    kind = "ai" if message.type in ("ai", "AIMessageChunk") else message.type
    out: dict[str, Any] = {
        "type": kind,
        "id": message.id,
        "content": _jsonable(message.content),
    }
    if message.name:
        out["name"] = message.name
    if kind == "ai":
        out["tool_calls"] = [
            {
                "type": "tool_call",
                "id": call.get("id"),
                "name": call.get("name"),
                "args": _clip_value(call.get("args") or {}),
            }
            for call in getattr(message, "tool_calls", [])
        ]
    if isinstance(message, ToolMessage):
        # `values` dikirim ulang tiap langkah; isi tool yang panjang cukup cuplikannya.
        out["content"] = clip(message_text(message))
        out["tool_call_id"] = message.tool_call_id
        out["status"] = message.status
    return out


def serialize_values(values: Any) -> dict[str, Any]:
    """State agent → yang perlu dilihat UI saja.

    State lengkap memuat isi file workspace, isi memory, daftar skill, dan penghitung
    internal; itu tidak dikirim ke browser.
    """
    if not isinstance(values, dict):
        return {}
    messages = values.get("messages") or []
    out: dict[str, Any] = {
        "messages": [
            serialize_message(m) for m in messages if isinstance(m, BaseMessage)
        ]
    }
    if "todos" in values:
        out["todos"] = _jsonable(values["todos"] or [])
    return out


def interrupt_payload(value: Any) -> dict[str, Any]:
    """Isi permintaan izin (HumanInTheLoopMiddleware) yang aman dikirim ke browser."""
    value = value if isinstance(value, dict) else {}
    return {
        "action_requests": [
            {
                "name": str(r.get("name", "")),
                "args": _clip_value(r.get("args") or {}),
                "description": clip(str(r.get("description", ""))),
            }
            for r in value.get("action_requests", [])
            if isinstance(r, dict)
        ],
        # UI kita baru mendukung setuju/tolak (tanpa edit argumen).
        "review_configs": [
            {
                "action_name": str(c.get("action_name", "")),
                "allowed_decisions": [
                    d
                    for d in c.get("allowed_decisions", [])
                    if d in ("approve", "reject")
                ],
            }
            for c in value.get("review_configs", [])
            if isinstance(c, dict)
        ],
    }


# --- ubah event v3 → event protokol ---------------------------------------------------


@dataclass(frozen=True)
class Outgoing:
    """Event yang siap diberi seq oleh `ThreadSession.publish`."""

    method: str
    namespace: list[str]
    data: Any
    node: str | None = None
    event_id: str | None = None


def synth_id(run_id: str, *parts: str) -> str:
    """`event_id` buatan server. UI membaca run id dari bagian kedua (`synth:<run>:...`)."""
    return f"synth:{run_id}:{'|'.join(parts)}"


@dataclass
class RunTranslator:
    """Menerima event `astream_events(version="v3")` satu run, mengeluarkan event protokol."""

    run_id: str
    usage: dict[str, list[int]] = field(
        default_factory=lambda: defaultdict(lambda: [0, 0])
    )
    interrupt_ids: list[str] = field(default_factory=list)

    def feed(self, event: dict[str, Any]) -> list[Outgoing]:
        method = event.get("method")
        params = event.get("params") or {}
        namespace = [str(s) for s in params.get("namespace") or ()]
        data = params.get("data")
        if method == "messages":
            return self._on_message(namespace, data)
        if method == "tools":
            return self._on_tool(namespace, data)
        if method == "lifecycle":
            return self._on_lifecycle(data)
        if method == "values":
            return self._on_values(namespace, data, params.get("interrupts") or ())
        if method == "custom":
            return [Outgoing("custom", namespace, _jsonable(data))]
        # `updates`, `tasks`, `checkpoints` tidak dipakai UI kita.
        return []

    def _on_message(self, namespace: list[str], data: Any) -> list[Outgoing]:
        payload, metadata = data if isinstance(data, tuple) else (data, {})
        if not isinstance(payload, dict):
            return []
        metadata = metadata if isinstance(metadata, dict) else {}
        usage = payload.get("usage")
        if payload.get("event") == "message-finish" and isinstance(usage, dict):
            model = str(metadata.get("ls_model_name") or UNKNOWN_MODEL)
            self.usage[model][0] += int(usage.get("input_tokens") or 0)
            self.usage[model][1] += int(usage.get("output_tokens") or 0)
        node = metadata.get("langgraph_node")
        return [
            Outgoing("messages", namespace, payload, node=str(node) if node else None)
        ]

    def _on_tool(self, namespace: list[str], data: Any) -> list[Outgoing]:
        if not isinstance(data, dict):
            return []
        out = dict(data)
        if "input" in out:
            out["input"] = _clip_value(out["input"])
        if "output" in out:
            out["output"] = clip(tool_output_text(out["output"]))
        if "message" in out:
            out["message"] = clip(str(out["message"]))
        return [Outgoing("tools", namespace, _jsonable(out))]

    def _on_lifecycle(self, data: Any) -> list[Outgoing]:
        if not isinstance(data, dict):
            return []
        # LangGraph menaruh namespace subagent di dalam data; UI membacanya dari params.
        # Tanpa ini UI mengira run utama sudah selesai saat subagent selesai.
        namespace = [str(s) for s in data.get("namespace") or ()]
        if not namespace:
            return []  # lifecycle run utama dibuat server sendiri (lihat ThreadSession)
        return [Outgoing("lifecycle", namespace, _jsonable(data))]

    def _on_values(
        self, namespace: list[str], data: Any, interrupts: Iterable[Any]
    ) -> list[Outgoing]:
        out = [Outgoing("values", namespace, serialize_values(data))]
        for item in interrupts:
            interrupt_id = str(getattr(item, "id", "") or "")
            if not interrupt_id or interrupt_id in self.interrupt_ids:
                continue  # izin subagent bisa terlihat di namespace subagent dan utama
            self.interrupt_ids.append(interrupt_id)
            out.append(input_requested(self.run_id, item))
        return out

    def usage_totals(self) -> dict[str, int]:
        input_tokens = sum(v[0] for v in self.usage.values())
        output_tokens = sum(v[1] for v in self.usage.values())
        return {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        }


def input_requested(run_id: str, interrupt: Any) -> Outgoing:
    """Event "agent minta izin". Selalu di namespace utama, sama dengan GET state."""
    interrupt_id = str(getattr(interrupt, "id", "") or "")
    return Outgoing(
        "input.requested",
        ROOT,
        {
            "interrupt_id": interrupt_id,
            "payload": interrupt_payload(getattr(interrupt, "value", None)),
        },
        event_id=synth_id(run_id, "input", "", interrupt_id),
    )


def lifecycle_event(run_id: str, status: str, error: str | None = None) -> Outgoing:
    """Lifecycle run utama. UI mencocokkan run id di `event_id` dengan hasil `run.start`."""
    data: dict[str, Any] = {"event": status, "graph_name": GRAPH_NAME}
    if error:
        data["error"] = error
    return Outgoing(
        "lifecycle", ROOT, data, event_id=synth_id(run_id, "lc", "", status)
    )


# --- filter langganan ------------------------------------------------------------------


def channel_of(method: str) -> str:
    return "input" if method.startswith("input.") else method


def valid_channel(channel: str) -> bool:
    return channel in CHANNELS or (channel.startswith("custom:") and len(channel) > 7)


def _segment_matches(segment: str, pattern: str) -> bool:
    # `tools` cocok dengan `tools:abc`; `tools:abc` hanya cocok dengan dirinya.
    if ":" in pattern:
        return segment == pattern
    return segment == pattern or segment.startswith(pattern + ":")


def is_prefix_match(namespace: list[str], prefix: list[str]) -> bool:
    return len(namespace) >= len(prefix) and all(
        _segment_matches(s, p) for s, p in zip(namespace, prefix, strict=False)
    )


@dataclass(frozen=True)
class Subscription:
    channels: frozenset[str]
    namespaces: tuple[tuple[str, ...], ...] | None = None
    depth: int | None = None

    def matches(self, event: dict[str, Any]) -> bool:
        channel = channel_of(event["method"])
        params = event["params"]
        if channel == "custom":
            data = params.get("data")
            name = data.get("name") if isinstance(data, dict) else None
            if "custom" not in self.channels and f"custom:{name}" not in self.channels:
                return False
        elif channel not in self.channels:
            return False
        if not self.namespaces:
            return True
        namespace = params["namespace"]
        return any(
            is_prefix_match(namespace, list(prefix))
            and (self.depth is None or len(namespace) - len(prefix) <= self.depth)
            for prefix in self.namespaces
        )


# --- penampung event per thread ---------------------------------------------------------


@dataclass(eq=False)  # dibandingkan per objek, supaya bisa masuk set
class Subscriber:
    subscription: Subscription
    queue: asyncio.Queue[bytes] = field(default_factory=asyncio.Queue)


def sse_frame(event: dict[str, Any]) -> bytes:
    data = json.dumps(event, ensure_ascii=False, default=str, separators=(",", ":"))
    return f"id: {event['seq']}\nevent: {event['method']}\ndata: {data}\n\n".encode()


class ThreadSession:
    """Event satu thread: nomor urut, penampung untuk replay, dan browser yang menonton."""

    def __init__(self, thread_id: str) -> None:
        self.thread_id = thread_id
        # Mulai dari waktu sekarang (ms), bukan 0: setelah server restart, browser yang
        # tersambung ulang membawa `since` lama; seq baru harus lebih besar supaya
        # eventnya tidak dianggap sudah diterima.
        self.seq = int(time.time() * 1000)
        self.buffer: deque[tuple[dict[str, Any], bytes]] = deque(maxlen=BUFFER_EVENTS)
        self.subscribers: set[Subscriber] = set()
        self.task: asyncio.Task[None] | None = None
        self.run_id: str | None = None
        self.last_used = time.monotonic()

    def active(self) -> bool:
        return self.task is not None and not self.task.done()

    def begin_run(self, run_id: str, task: asyncio.Task[None]) -> None:
        # Event run sebelumnya sudah ada di state thread; penampung cukup run terakhir.
        self.buffer.clear()
        self.run_id = run_id
        self.task = task

    def cancel(self, run_id: str | None = None) -> bool:
        if not self.active() or (run_id is not None and run_id != self.run_id):
            return False
        assert self.task is not None
        self.task.cancel()
        return True

    def publish(self, run_id: str, item: Outgoing) -> dict[str, Any]:
        self.seq += 1
        self.last_used = time.monotonic()
        params: dict[str, Any] = {
            "namespace": item.namespace,
            "timestamp": int(time.time() * 1000),
            "data": item.data,
        }
        if item.node:
            params["node"] = item.node
        event = {
            "type": "event",
            "event_id": item.event_id or synth_id(run_id, str(self.seq)),
            "seq": self.seq,
            "method": item.method,
            "params": params,
        }
        frame = sse_frame(event)
        self.buffer.append((event, frame))
        for sub in self.subscribers:
            if sub.subscription.matches(event):
                sub.queue.put_nowait(frame)
        return event

    def subscribe(self, subscription: Subscription, since: int | None) -> Subscriber:
        """Daftarkan penonton + isi antreannya dengan event lama setelah `since`.

        Tidak ada `await` di sini, jadi tidak ada event yang lolos di antara replay dan
        langganan live.
        """
        sub = Subscriber(subscription)
        cursor = since if since is not None else 0
        for event, frame in self.buffer:
            if event["seq"] > cursor and subscription.matches(event):
                sub.queue.put_nowait(frame)
        self.subscribers.add(sub)
        self.last_used = time.monotonic()
        return sub

    def restore_interrupts(self, interrupts: Iterable[Any]) -> int:
        """Kirim ulang `input.requested` untuk izin yang masih menunggu di state.

        Tombol setuju/tolak di `useStream` hanya mengenal izin yang pernah datang lewat
        stream. Setelah server restart (atau penampung sudah dibuang), event lamanya
        hilang; tanpa ini izin yang menunggu tidak bisa dijawab dari UI.
        """
        if self.active():
            return 0
        known = {
            e["params"]["data"].get("interrupt_id")
            for e, _ in self.buffer
            if e["method"] == "input.requested"
        }
        count = 0
        for interrupt in interrupts:
            if str(getattr(interrupt, "id", "")) in known:
                continue
            run_id = self.run_id or RESTORED_RUN
            self.publish(run_id, input_requested(run_id, interrupt))
            count += 1
        return count

    def unsubscribe(self, sub: Subscriber) -> None:
        self.subscribers.discard(sub)
        self.last_used = time.monotonic()

    def idle_for(self, now: float) -> float:
        if self.active() or self.subscribers:
            return 0.0
        return now - self.last_used


class SessionRegistry:
    """Semua `ThreadSession` di proses ini, satu per thread."""

    def __init__(self) -> None:
        self._sessions: dict[str, ThreadSession] = {}

    def get(self, thread_id: str) -> ThreadSession:
        self._sweep()
        session = self._sessions.get(thread_id)
        if session is None:
            session = self._sessions[thread_id] = ThreadSession(thread_id)
        return session

    def find(self, thread_id: str) -> ThreadSession | None:
        return self._sessions.get(thread_id)

    def _sweep(self) -> None:
        now = time.monotonic()
        for thread_id, session in list(self._sessions.items()):
            if session.idle_for(now) > SESSION_IDLE_SECONDS:
                del self._sessions[thread_id]

    def __len__(self) -> int:
        return len(self._sessions)

    async def cancel_all(self) -> None:
        """Dipanggil saat server berhenti, supaya token run yang terpotong tetap tercatat."""
        tasks = [
            s.task for s in self._sessions.values() if s.task and not s.task.done()
        ]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
