"""Ubah stream agent jadi event untuk UI, sekaligus hitung token.

Agent dipanggil dengan `stream_mode=["messages", "updates"]` dan `subgraphs=True`,
jadi tiap potongan berbentuk `(namespace, mode, data)`. Namespace kosong = agent utama,
namespace `("tools:<id>", ...)` = subagent yang dipanggil lewat tool `task`.

Event yang dikirim (nama → isi):
- `token`       {text, source}                  potongan jawaban (source: main/subagent)
- `tool_call`   {id, name, args, source}        agent memanggil tool
- `tool_result` {id, name, status, preview, source}
- `todos`       {todos}                         isi to-do list terbaru
- `subagent`    {id, status, description, subagent_type}   status: started/finished
- `interrupt`   {id, action_requests, allowed_decisions}    agent minta izin
Event `run` (awal) dan `end` (akhir) dikirim oleh server/chat.py.

Token dijumlahkan dari `usage_metadata` semua pesan AI di stream, termasuk subagent.
`UsageMetadataCallbackHandler` bawaan LangChain tidak dipakai karena hanya mencatat
model yang mengirim nama model di metadata respons.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, ToolMessage

# Isi tool (hasil web, isi file) bisa panjang dan berisi teks dari luar. UI cukup
# melihat cuplikannya; isi lengkap tetap ada di state thread.
PREVIEW_CHARS = 300
ARG_CHARS = 500
SUBAGENT_TOOL = "task"
MODEL_NODE = "model"
UNKNOWN_MODEL = "unknown"


@dataclass(frozen=True)
class Event:
    name: str
    data: dict[str, Any]


def _source(namespace: tuple[str, ...]) -> str:
    return "subagent" if namespace else "main"


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def _clip_args(args: dict[str, Any]) -> dict[str, Any]:
    clipped: dict[str, Any] = {}
    for key, value in args.items():
        if isinstance(value, str):
            clipped[key] = _clip(value, ARG_CHARS)
        else:
            text = json.dumps(value, ensure_ascii=False, default=str)
            clipped[key] = value if len(text) <= ARG_CHARS else _clip(text, ARG_CHARS)
    return clipped


def _new_messages(update: Any) -> list[BaseMessage]:
    if not isinstance(update, dict):
        return []
    messages = update.get("messages")
    if isinstance(messages, BaseMessage):
        return [messages]
    if isinstance(messages, list):
        return [m for m in messages if isinstance(m, BaseMessage)]
    return []


@dataclass
class StreamTranslator:
    """Menerima potongan stream satu run, mengeluarkan event UI."""

    usage: dict[str, list[int]] = field(
        default_factory=lambda: defaultdict(lambda: [0, 0])
    )
    interrupted: bool = False
    _seen_interrupts: set[str] = field(default_factory=set)
    _tool_names: dict[str, str] = field(default_factory=dict)

    def feed(self, namespace: tuple[str, ...], mode: str, data: Any) -> list[Event]:
        if mode == "messages":
            message, metadata = data
            return self._on_message(namespace, message, metadata)
        if mode == "updates" and isinstance(data, dict):
            events: list[Event] = []
            for node, update in data.items():
                if node == "__interrupt__":
                    events += self._on_interrupt(update)
                else:
                    events += self._on_update(namespace, node, update)
            return events
        return []

    # --- messages: token + hitung token ------------------------------------------------

    def _on_message(
        self, namespace: tuple[str, ...], message: Any, metadata: dict[str, Any]
    ) -> list[Event]:
        if not isinstance(message, AIMessage | AIMessageChunk):
            return []
        if message.usage_metadata:
            model = str(metadata.get("ls_model_name") or UNKNOWN_MODEL)
            self.usage[model][0] += message.usage_metadata.get("input_tokens", 0)
            self.usage[model][1] += message.usage_metadata.get("output_tokens", 0)
        text = message.text
        if not text:
            return []
        return [Event("token", {"text": text, "source": _source(namespace)})]

    # --- updates: tool call, hasil tool, to-do, subagent --------------------------------

    def _on_update(
        self, namespace: tuple[str, ...], node: str, update: Any
    ) -> list[Event]:
        events: list[Event] = []
        if not namespace and isinstance(update, dict) and "todos" in update:
            events.append(Event("todos", {"todos": update["todos"]}))
        for message in _new_messages(update):
            # Hanya dari node `model`: node izin (HumanInTheLoop) mengirim ulang pesan AI
            # yang sama saat run dilanjutkan, jadi tool call-nya akan tampil dua kali.
            if isinstance(message, AIMessage) and node == MODEL_NODE:
                for call in message.tool_calls:
                    events += self._on_tool_call(namespace, call)
            elif isinstance(message, ToolMessage):
                events += self._on_tool_result(namespace, message)
        return events

    def _on_tool_call(
        self, namespace: tuple[str, ...], call: dict[str, Any]
    ) -> list[Event]:
        call_id = str(call.get("id") or "")
        name = str(call.get("name") or "")
        args = call.get("args") or {}
        self._tool_names[call_id] = name
        events = [
            Event(
                "tool_call",
                {
                    "id": call_id,
                    "name": name,
                    "args": _clip_args(args),
                    "source": _source(namespace),
                },
            )
        ]
        if name == SUBAGENT_TOOL and not namespace:
            events.append(
                Event(
                    "subagent",
                    {
                        "id": call_id,
                        "status": "started",
                        "description": _clip(
                            str(args.get("description", "")), ARG_CHARS
                        ),
                        "subagent_type": str(args.get("subagent_type", "")),
                    },
                )
            )
        return events

    def _on_tool_result(
        self, namespace: tuple[str, ...], message: ToolMessage
    ) -> list[Event]:
        call_id = str(message.tool_call_id or "")
        name = message.name or self._tool_names.get(call_id, "")
        status = "error" if message.status == "error" else "ok"
        events = [
            Event(
                "tool_result",
                {
                    "id": call_id,
                    "name": name,
                    "status": status,
                    "preview": _clip(message.text, PREVIEW_CHARS),
                    "source": _source(namespace),
                },
            )
        ]
        if name == SUBAGENT_TOOL and not namespace:
            events.append(
                Event(
                    "subagent",
                    {
                        "id": call_id,
                        "status": "finished",
                        "description": "",
                        "subagent_type": "",
                    },
                )
            )
        return events

    # --- interrupt --------------------------------------------------------------------

    def _on_interrupt(self, interrupts: Any) -> list[Event]:
        events: list[Event] = []
        for item in interrupts or ():
            interrupt_id = str(getattr(item, "id", ""))
            if interrupt_id in self._seen_interrupts:
                continue  # interrupt subagent bisa muncul di namespace subagent dan utama
            self._seen_interrupts.add(interrupt_id)
            self.interrupted = True
            value = getattr(item, "value", None)
            value = value if isinstance(value, dict) else {}
            events.append(
                Event(
                    "interrupt",
                    {
                        "id": interrupt_id,
                        "action_requests": [
                            {
                                "name": r.get("name", ""),
                                "args": _clip_args(r.get("args") or {}),
                                "description": _clip(
                                    str(r.get("description", "")), ARG_CHARS
                                ),
                            }
                            for r in value.get("action_requests", [])
                        ],
                        # UI baru mendukung setuju/tolak.
                        "allowed_decisions": ["approve", "reject"],
                    },
                )
            )
        return events

    def usage_totals(self) -> dict[str, int]:
        input_tokens = sum(v[0] for v in self.usage.values())
        output_tokens = sum(v[1] for v in self.usage.values())
        return {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        }
