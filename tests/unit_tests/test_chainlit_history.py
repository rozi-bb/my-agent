"""Unit test `ui_chainlit/history.py`: isi chat lama (checkpoint) → step Chainlit."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

import agent as agent_module
from tests.unit_tests.fakes import scripted
from ui_chainlit.history import (
    STEP_OUTPUT_CHARS,
    iso,
    messages_to_steps,
    step_name,
    thread_messages,
    thread_todos,
)
from ui_chainlit.runner import thread_config

pytestmark = pytest.mark.anyio

THREAD = "thread-riwayat-1"
CREATED = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)


def _steps(messages: list[Any]) -> list[dict[str, Any]]:
    return messages_to_steps(
        messages,
        thread_id=THREAD,
        created_at=CREATED,
        user_name="a@contoh.id",
        assistant_name="agent",
    )


def test_messages_become_user_assistant_and_tool_steps() -> None:
    messages = [
        HumanMessage("Cari X", id="h1"),
        AIMessage(
            "Aku cari dulu.",
            id="a1",
            tool_calls=[{"name": "web_search", "args": {"query": "X"}, "id": "c1"}],
        ),
        ToolMessage("hasil X", tool_call_id="c1", id="t1"),
        AIMessage(
            "",
            id="a2",
            tool_calls=[{"name": "read_file", "args": {"file_path": "/a"}, "id": "c2"}],
        ),
        ToolMessage("tidak ada", tool_call_id="c2", status="error", id="t2"),
        AIMessage("Jawaban akhir.", id="a3"),
    ]
    steps = _steps(messages)

    assert [(s["type"], s["id"]) for s in steps] == [
        ("user_message", "h1"),
        ("assistant_message", "a1"),
        ("tool", "c1"),
        ("tool", "c2"),
        ("assistant_message", "a3"),
    ]
    by_id = {s["id"]: s for s in steps}
    assert by_id["h1"]["output"] == "Cari X" and by_id["h1"]["name"] == "a@contoh.id"
    assert by_id["c1"]["name"] == "Cari di web · X"
    assert by_id["c1"]["output"] == "hasil X" and by_id["c1"]["isError"] is False
    assert '"query": "X"' in by_id["c1"]["input"]
    assert by_id["c2"]["isError"] is True
    # Semua step milik thread ini, tanpa induk, waktunya urut naik.
    assert {s["threadId"] for s in steps} == {THREAD}
    assert all(s["parentId"] is None for s in steps)
    times = [s["createdAt"] for s in steps]
    assert times == sorted(times) and len(set(times)) == len(times)
    assert times[0] == iso(CREATED) == "2026-11-29T10:00:00.000Z"


def test_tool_waiting_for_approval_has_empty_output_and_long_output_is_clipped() -> (
    None
):
    messages = [
        AIMessage(
            "",
            id="a1",
            tool_calls=[
                {"name": "write_file", "args": {"file_path": "/x"}, "id": "c1"},
                {"name": "fetch_url", "args": {"url": "https://x.id"}, "id": "c2"},
            ],
        ),
        ToolMessage("z" * 10_000, tool_call_id="c2", id="t2"),
    ]
    waiting, long = _steps(messages)
    assert waiting["output"] == "" and waiting["isError"] is False
    assert len(long["output"]) <= STEP_OUTPUT_CHARS + 1


def test_step_name_matches_live_cards() -> None:
    assert step_name("task", {"subagent_type": "peneliti", "description": "Cari"}) == (
        "Subagent peneliti · Cari"
    )
    assert step_name("read_file", {"file_path": "/skills/riset-web/SKILL.md"}) == (
        "Pakai skill riset-web"
    )
    assert len(step_name("web_search", {"query": "q" * 500})) <= 91


async def test_read_from_real_agent_state() -> None:
    todos = [{"content": "Cari sumber", "status": "completed"}]
    agent = agent_module.build_agent(
        model=scripted(
            [
                AIMessage(
                    "",
                    tool_calls=[
                        {"name": "write_todos", "args": {"todos": todos}, "id": "c1"}
                    ],
                ),
                AIMessage("Selesai."),
            ]
        ),
        checkpointer=InMemorySaver(),
        store=InMemoryStore(),
    )
    # Thread kosong: tidak ada pesan, tidak ada to-do.
    assert await thread_messages(agent, THREAD) == []
    assert await thread_todos(agent, THREAD) == []

    await agent.ainvoke(
        {"messages": [{"role": "user", "content": "Riset X"}]},
        config=thread_config(THREAD),
        context=agent_module.Context(user_id="user-a"),
    )
    steps = _steps(await thread_messages(agent, THREAD))
    assert [s["type"] for s in steps] == ["user_message", "tool", "assistant_message"]
    assert steps[1]["name"].startswith("Update to-do")
    assert steps[2]["output"] == "Selesai."
    assert await thread_todos(agent, THREAD) == todos
