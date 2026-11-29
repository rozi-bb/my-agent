"""Unit test penerjemah stream agent → event UI (model palsu, tanpa server)."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

import agent as agent_module
import memory
from server.stream import PREVIEW_CHARS, Event, StreamTranslator
from tests.unit_tests.fakes import scripted, write_call

pytestmark = pytest.mark.anyio


def _usage(i: int, o: int) -> dict[str, int]:
    return {"input_tokens": i, "output_tokens": o, "total_tokens": i + o}


def _call(
    name: str, args: dict[str, Any], call_id: str, usage: dict[str, int]
) -> AIMessage:
    return AIMessage(
        "",
        tool_calls=[{"name": name, "args": args, "id": call_id}],
        usage_metadata=usage,
    )


async def _events(replies: list[AIMessage]) -> tuple[list[Event], StreamTranslator]:
    agent = agent_module.build_agent(
        model=scripted(replies), checkpointer=InMemorySaver(), store=InMemoryStore()
    )
    translator = StreamTranslator()
    events: list[Event] = []
    async for namespace, mode, data in agent.astream(
        {"messages": [{"role": "user", "content": "Riset X"}]},
        config={"configurable": {"thread_id": "t1"}},
        context=agent_module.Context(user_id="user-a"),
        stream_mode=["messages", "updates"],
        subgraphs=True,
    ):
        events += translator.feed(namespace, mode, data)
    return events, translator


def _named(events: list[Event], name: str) -> list[dict[str, Any]]:
    return [e.data for e in events if e.name == name]


async def test_todos_tools_subagent_tokens_and_usage() -> None:
    todos = [{"content": "Cari sumber", "status": "in_progress"}]
    events, translator = await _events(
        [
            _call("write_todos", {"todos": todos}, "c1", _usage(10, 5)),
            _call(
                "task",
                {"description": "Cari X", "subagent_type": "general-purpose"},
                "c2",
                _usage(20, 5),
            ),
            AIMessage("hasil subagent", usage_metadata=_usage(7, 3)),
            AIMessage("Jawaban akhir.", usage_metadata=_usage(30, 4)),
        ]
    )
    assert _named(events, "todos") == [{"todos": todos}]
    assert [c["name"] for c in _named(events, "tool_call")] == ["write_todos", "task"]
    assert [s["status"] for s in _named(events, "subagent")] == ["started", "finished"]
    assert _named(events, "subagent")[0]["description"] == "Cari X"

    tokens = _named(events, "token")
    assert (
        "".join(t["text"] for t in tokens if t["source"] == "main") == "Jawaban akhir."
    )
    assert (
        "".join(t["text"] for t in tokens if t["source"] == "subagent")
        == "hasil subagent"
    )

    results = {r["name"]: r for r in _named(events, "tool_result")}
    assert results["task"]["preview"] == "hasil subagent"
    assert results["task"]["status"] == "ok"

    # Token subagent (7 + 3) ikut terhitung.
    assert translator.usage_totals() == _usage(10 + 20 + 7 + 30, 5 + 5 + 3 + 4)
    assert not translator.interrupted


async def test_memory_write_becomes_interrupt_event() -> None:
    events, translator = await _events([write_call(memory.PROFILE_PATH, "suka bullet")])
    [interrupt] = _named(events, "interrupt")
    assert translator.interrupted
    assert interrupt["id"]
    assert interrupt["allowed_decisions"] == ["approve", "reject"]
    [request] = interrupt["action_requests"]
    assert request["name"] == "write_file"
    assert request["args"]["file_path"] == memory.PROFILE_PATH


async def test_long_tool_output_is_clipped() -> None:
    long_text = "x" * 5000
    events, _ = await _events(
        [write_call("/catatan.md", long_text), AIMessage("Sudah.")]
    )
    [call] = [c for c in _named(events, "tool_call") if c["name"] == "write_file"]
    assert len(call["args"]["content"]) < 1000
    assert all(
        len(r["preview"]) <= PREVIEW_CHARS + 1 for r in _named(events, "tool_result")
    )


def test_interrupt_seen_twice_is_sent_once() -> None:
    class FakeInterrupt:
        id = "i1"
        value = {
            "action_requests": [{"name": "write_file", "args": {}, "description": ""}]
        }

    translator = StreamTranslator()
    first = translator.feed(
        ("tools:abc",), "updates", {"__interrupt__": (FakeInterrupt(),)}
    )
    second = translator.feed((), "updates", {"__interrupt__": (FakeInterrupt(),)})
    assert [e.name for e in first] == ["interrupt"]
    assert second == []


def test_unknown_chunks_are_ignored() -> None:
    translator = StreamTranslator()
    assert translator.feed((), "custom", {"x": 1}) == []
    assert translator.feed((), "updates", {"node": None}) == []
    assert translator.usage_totals() == _usage(0, 0)


def test_resumed_tool_call_from_approval_node_is_not_repeated() -> None:
    message = AIMessage("", tool_calls=[{"name": "write_file", "args": {}, "id": "c1"}])
    translator = StreamTranslator()
    from_model = translator.feed((), "updates", {"model": {"messages": [message]}})
    from_hitl = translator.feed(
        (), "updates", {"HumanInTheLoopMiddleware.after_model": {"messages": [message]}}
    )
    assert [e.name for e in from_model] == ["tool_call"]
    assert from_hitl == []
