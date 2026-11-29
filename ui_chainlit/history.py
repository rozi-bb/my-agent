"""Isi chat lama untuk sidebar Chainlit, dibaca dari state agent (tanpa import `chainlit`).

Chainlit tidak menyimpan pesan sendiri (lihat `data_layer.py`). Saat chat lama dibuka,
pesan di checkpoint LangGraph thread itu diubah jadi "step" Chainlit: pesan user, teks
agent, dan kartu tool. Sumbernya sama dengan UI React, jadi isinya sama persis.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.graph.state import CompiledStateGraph

from server.protocol import clip, tool_output_text
from ui_chainlit.runner import pretty_args, thread_config, tool_summary, tool_title

# Batas isi output kartu tool (hasil web/isi file bisa panjang), live + riwayat.
STEP_OUTPUT_CHARS = 4_000


def iso(moment: datetime) -> str:
    """Waktu UTC + "Z" seperti `utc_now()` Chainlit, selalu dengan milidetik.

    Panjangnya dibuat tetap supaya urutan teks = urutan waktu (tanpa milidetik,
    "10:00:00Z" malah dianggap sesudah "10:00:00.001Z").
    """
    if moment.tzinfo is not None:
        moment = moment.astimezone(UTC).replace(tzinfo=None)
    return moment.isoformat(timespec="milliseconds") + "Z"


def step_name(name: str, args: dict[str, Any]) -> str:
    """Judul kartu tool, sama dengan kartu saat chat berjalan."""
    title, summary = tool_title(name, args), tool_summary(name, args)
    return clip(f"{title} · {summary}" if summary else title, 90)


def messages_to_steps(
    messages: list[BaseMessage],
    *,
    thread_id: str,
    created_at: datetime,
    user_name: str,
    assistant_name: str,
) -> list[dict[str, Any]]:
    """Pesan LangGraph → daftar step Chainlit (`StepDict`), urut seperti chat aslinya.

    Pesan tidak punya jam sendiri, jadi waktunya dibuat urut 1 milidetik per step mulai
    dari waktu thread dibuat (Chainlit mengurutkan tampilan pakai waktu ini).
    """
    results = {m.tool_call_id: m for m in messages if isinstance(m, ToolMessage)}
    steps: list[dict[str, Any]] = []

    def add(step: dict[str, Any]) -> None:
        moment = iso(created_at + timedelta(milliseconds=len(steps)))
        steps.append(
            {
                "threadId": thread_id,
                "parentId": None,
                "createdAt": moment,
                "start": moment,
                "end": moment,
                "metadata": {},
                "streaming": False,
                **step,
            }
        )

    for i, message in enumerate(messages):
        key = message.id or f"{thread_id}-{i}"
        if isinstance(message, HumanMessage):
            add(
                {
                    "id": key,
                    "type": "user_message",
                    "name": user_name,
                    "output": message.text,
                }
            )
        elif isinstance(message, AIMessage):
            if message.text:
                add(
                    {
                        "id": key,
                        "type": "assistant_message",
                        "name": assistant_name,
                        "output": message.text,
                    }
                )
            for call in message.tool_calls:
                call_id = str(call.get("id") or f"{key}-tool")
                name = str(call.get("name", ""))
                args = call.get("args") if isinstance(call.get("args"), dict) else {}
                result = results.get(call_id)
                add(
                    {
                        "id": call_id,
                        "type": "tool",
                        "name": step_name(name, args),
                        "input": pretty_args(args),
                        "showInput": "json",
                        "output": clip(tool_output_text(result), STEP_OUTPUT_CHARS)
                        if result is not None
                        else "",
                        "isError": result is not None and result.status == "error",
                        "language": "markdown" if name == "task" else None,
                    }
                )
    return steps


async def thread_messages(
    agent: CompiledStateGraph, thread_id: str
) -> list[BaseMessage]:
    state = await agent.aget_state(thread_config(thread_id))
    messages = (state.values or {}).get("messages") or []
    return [m for m in messages if isinstance(m, BaseMessage)]


async def thread_todos(
    agent: CompiledStateGraph, thread_id: str
) -> list[dict[str, str]]:
    """To-do terakhir thread (untuk ditampilkan lagi saat chat lama dibuka)."""
    state = await agent.aget_state(thread_config(thread_id))
    todos = (state.values or {}).get("todos") or []
    return [
        {"content": str(t.get("content", "")), "status": str(t.get("status", ""))}
        for t in todos
        if isinstance(t, dict)
    ]
