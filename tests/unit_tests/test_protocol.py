"""Unit test server/protocol.py: event agent → event protokol `useStream` (tanpa server)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

import agent as agent_module
import memory
from server.protocol import (
    TOOL_TEXT_CHARS,
    Outgoing,
    RunTranslator,
    SessionRegistry,
    Subscription,
    ThreadSession,
    is_prefix_match,
    lifecycle_event,
    serialize_message,
    serialize_values,
    sse_frame,
    tool_output_text,
    valid_channel,
)
from tests.unit_tests.fakes import scripted, write_call

pytestmark = [
    pytest.mark.anyio,
    # `astream_events(version="v3")` masih berlabel beta di LangGraph.
    pytest.mark.filterwarnings("ignore:The v3 streaming protocol"),
]

RUN = "11111111-1111-1111-1111-111111111111"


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


async def _run(replies: list[AIMessage]) -> tuple[list[Outgoing], RunTranslator]:
    agent = agent_module.build_agent(
        model=scripted(replies), checkpointer=InMemorySaver(), store=InMemoryStore()
    )
    translator = RunTranslator(RUN)
    out: list[Outgoing] = []
    stream = await agent.astream_events(
        {"messages": [{"role": "user", "content": "Riset X"}]},
        config={"configurable": {"thread_id": "t1"}},
        context=agent_module.Context(user_id="user-a"),
        version="v3",
    )
    async for event in stream:
        out += translator.feed(event)
    return out, translator


def _of(events: list[Outgoing], method: str) -> list[Outgoing]:
    return [e for e in events if e.method == method]


def _text(events: list[Outgoing], namespace: list[str]) -> str:
    return "".join(
        e.data["delta"]["text"]
        for e in _of(events, "messages")
        if e.namespace == namespace
        and e.data["event"] == "content-block-delta"
        and e.data["delta"].get("type") == "text-delta"
    )


# --- konversi event dari agent asli (model palsu) ---------------------------------------


async def test_tokens_tools_subagent_todos_and_usage() -> None:
    todos = [{"content": "Cari sumber", "status": "in_progress"}]
    events, translator = await _run(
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
    # Semua event bisa dijadikan JSON (tidak ada objek Python yang tersisa).
    for e in events:
        json.dumps(e.data)

    # Token: data `messages` berupa dict (bukan tuple), node ada di `node`.
    assert _text(events, []) == "Jawaban akhir."
    assert all(isinstance(e.data, dict) for e in _of(events, "messages"))
    assert {e.node for e in _of(events, "messages") if not e.namespace} == {"model"}

    # Subagent: lifecycle dengan namespace subagent, token di namespace yang sama.
    lifecycles = _of(events, "lifecycle")
    assert [e.data["event"] for e in lifecycles] == ["started", "completed"]
    sub_ns = lifecycles[0].namespace
    assert len(sub_ns) == 1 and sub_ns[0].startswith("tools:")
    assert _text(events, sub_ns) == "hasil subagent"

    # Tool: mulai + selesai, hasil subagent jadi teks.
    tools = _of(events, "tools")
    started = [e.data["tool_name"] for e in tools if e.data["event"] == "tool-started"]
    assert started[:2] == ["write_todos", "task"]
    [task_done] = [
        e.data
        for e in tools
        if e.data["event"] == "tool-finished" and e.data["tool_call_id"] == "c2"
    ]
    assert task_done["output"] == "hasil subagent"

    # values: hanya messages + todos, tanpa isi file/memory/penghitung internal.
    last = [e for e in _of(events, "values") if not e.namespace][-1].data
    assert set(last) == {"messages", "todos"}
    assert last["todos"] == todos
    assert [m["type"] for m in last["messages"]][:2] == ["human", "ai"]

    # Token subagent ikut terhitung; tidak ada izin.
    assert translator.usage_totals() == _usage(10 + 20 + 7 + 30, 5 + 5 + 3 + 4)
    assert translator.interrupt_ids == []
    assert not _of(events, "input.requested")


async def test_memory_write_becomes_input_requested() -> None:
    events, translator = await _run([write_call(memory.PROFILE_PATH, "suka bullet")])
    [request] = _of(events, "input.requested")
    assert request.namespace == []
    assert request.event_id == f"synth:{RUN}:input||{translator.interrupt_ids[0]}"
    assert request.data["interrupt_id"] == translator.interrupt_ids[0]
    [action] = request.data["payload"]["action_requests"]
    assert action["name"] == "write_file"
    assert action["args"]["file_path"] == memory.PROFILE_PATH
    [config] = request.data["payload"]["review_configs"]
    # UI kita hanya setuju/tolak; "edit" disaring.
    assert config["allowed_decisions"] == ["approve", "reject"]


async def test_long_tool_input_and_output_are_clipped() -> None:
    events, _ = await _run([write_call("/catatan.md", "x" * 5000), AIMessage("Sudah.")])
    [started] = [
        e.data
        for e in _of(events, "tools")
        if e.data["event"] == "tool-started" and e.data["tool_name"] == "write_file"
    ]
    assert len(started["input"]["content"]) <= TOOL_TEXT_CHARS + 1
    for e in _of(events, "values"):
        for m in e.data["messages"]:
            if m["type"] == "ai":
                for call in m["tool_calls"]:
                    assert len(call["args"].get("content", "")) <= TOOL_TEXT_CHARS + 1


# --- potongan kecil ---------------------------------------------------------------------


class FakeInterrupt:
    id = "i1"
    value = {
        "action_requests": [{"name": "write_file", "args": {}, "description": ""}],
        "review_configs": [
            {"action_name": "write_file", "allowed_decisions": ["approve", "edit"]}
        ],
    }


def _values_event(namespace: list[str], interrupts: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "method": "values",
        "params": {"namespace": namespace, "data": {}, "interrupts": interrupts},
    }


def test_interrupt_seen_twice_is_sent_once() -> None:
    translator = RunTranslator(RUN)
    first = translator.feed(_values_event(["tools:abc"], (FakeInterrupt(),)))
    second = translator.feed(_values_event([], (FakeInterrupt(),)))
    assert [e.method for e in first] == ["values", "input.requested"]
    assert [e.method for e in second] == ["values"]


def test_root_lifecycle_from_langgraph_is_dropped_and_subagent_promoted() -> None:
    translator = RunTranslator(RUN)
    root = {
        "method": "lifecycle",
        "params": {"namespace": [], "data": {"event": "completed"}},
    }
    sub = {
        "method": "lifecycle",
        "params": {
            "namespace": [],
            "data": {"event": "completed", "namespace": ["tools:x"]},
        },
    }
    assert translator.feed(root) == []
    [promoted] = translator.feed(sub)
    assert promoted.namespace == ["tools:x"]


def test_unknown_methods_are_ignored() -> None:
    translator = RunTranslator(RUN)
    for method in ("updates", "tasks", "checkpoints", "debug"):
        assert translator.feed({"method": method, "params": {"data": {}}}) == []
    assert translator.usage_totals() == _usage(0, 0)


def test_tool_output_text_handles_command_and_message() -> None:
    message = ToolMessage("isi", tool_call_id="c1")
    assert tool_output_text(message) == "isi"
    assert tool_output_text(Command(update={"messages": [message]})) == "isi"
    assert tool_output_text({"a": 1}) == '{"a": 1}'


def test_serialize_message_shapes() -> None:
    ai = AIMessage(
        "Halo",
        id="a1",
        tool_calls=[{"name": "web_search", "args": {"q": "x"}, "id": "c1"}],
    )
    assert serialize_message(ai) == {
        "type": "ai",
        "id": "a1",
        "content": "Halo",
        "tool_calls": [
            {"type": "tool_call", "id": "c1", "name": "web_search", "args": {"q": "x"}}
        ],
    }
    tool = serialize_message(ToolMessage("y" * 5000, tool_call_id="c1", id="t1"))
    assert tool["type"] == "tool" and tool["tool_call_id"] == "c1"
    assert len(tool["content"]) <= TOOL_TEXT_CHARS + 1
    assert serialize_message(HumanMessage("Hai", id="h1"))["type"] == "human"


def test_serialize_values_hides_internal_state() -> None:
    values = {
        "messages": [HumanMessage("Hai", id="h1")],
        "files": {"/a.md": {"content": "rahasia"}},
        "memory_contents": {"x": "y"},
    }
    assert serialize_values(values) == {
        "messages": [{"type": "human", "id": "h1", "content": "Hai"}]
    }


# --- filter langganan ---------------------------------------------------------------------


def _event(method: str, namespace: list[str], data: Any = None) -> dict[str, Any]:
    return {"method": method, "params": {"namespace": namespace, "data": data or {}}}


def test_channels() -> None:
    sub = Subscription(channels=frozenset({"messages", "input"}))
    assert sub.matches(_event("messages", []))
    assert sub.matches(_event("input.requested", []))
    assert not sub.matches(_event("values", []))
    named = Subscription(channels=frozenset({"custom:progress"}))
    assert named.matches(_event("custom", [], {"name": "progress"}))
    assert not named.matches(_event("custom", [], {"name": "lain"}))
    assert valid_channel("custom:progress") and not valid_channel("rahasia")


def test_namespace_prefix_and_depth() -> None:
    assert is_prefix_match(["tools:abc", "model"], ["tools"])
    assert is_prefix_match(["tools:abc"], ["tools:abc"])
    assert not is_prefix_match(["tools:abc"], ["tools:xyz"])
    assert not is_prefix_match([], ["tools"])
    root_only = Subscription(
        channels=frozenset({"messages"}), namespaces=((),), depth=0
    )
    assert root_only.matches(_event("messages", []))
    assert not root_only.matches(_event("messages", ["tools:a"]))
    one_level = Subscription(
        channels=frozenset({"messages"}), namespaces=((),), depth=1
    )
    assert one_level.matches(_event("messages", ["tools:a"]))
    assert not one_level.matches(_event("messages", ["tools:a", "tools:b"]))


# --- penampung + replay --------------------------------------------------------------------


def _frames(sub: Any) -> list[dict[str, Any]]:
    out = []
    while not sub.queue.empty():
        frame = sub.queue.get_nowait().decode()
        out.append(json.loads(frame.split("data: ", 1)[1]))
    return out


async def test_session_seq_replay_since_and_live() -> None:
    session = ThreadSession("t1")
    session.publish(RUN, lifecycle_event(RUN, "running"))
    second = session.publish(RUN, Outgoing("messages", [], {"event": "message-start"}))
    session.publish(RUN, Outgoing("values", [], {"messages": []}))

    everything = session.subscribe(
        Subscription(frozenset({"lifecycle", "messages"})), None
    )
    replayed = _frames(everything)
    assert [e["method"] for e in replayed] == ["lifecycle", "messages"]
    assert replayed[0]["event_id"] == f"synth:{RUN}:lc||running"
    assert replayed[1]["event_id"] == f"synth:{RUN}:{second['seq']}"
    assert replayed[1]["seq"] == replayed[0]["seq"] + 1
    assert replayed[0]["type"] == "event" and "timestamp" in replayed[0]["params"]

    after = session.subscribe(
        Subscription(frozenset({"messages", "lifecycle"})), second["seq"]
    )
    assert _frames(after) == []

    session.publish(RUN, lifecycle_event(RUN, "completed"))
    assert [e["params"]["data"]["event"] for e in _frames(after)] == ["completed"]
    session.unsubscribe(after)
    session.publish(RUN, Outgoing("messages", [], {}))
    assert after.queue.empty()


def test_sse_frame_format() -> None:
    frame = sse_frame(
        {"seq": 7, "method": "messages", "params": {"data": "é"}}
    ).decode()
    lines = frame.split("\n")
    assert lines[0] == "id: 7" and lines[1] == "event: messages"
    assert json.loads(lines[2][len("data: ") :])["params"]["data"] == "é"
    assert frame.endswith("\n\n")


async def test_new_run_clears_buffer_but_seq_keeps_growing() -> None:
    session = ThreadSession("t1")
    first = session.publish(RUN, Outgoing("messages", [], {}))

    async def noop() -> None:
        return None

    task = asyncio.create_task(noop())
    session.begin_run("run-2", task)
    assert len(session.buffer) == 0
    assert session.publish("run-2", Outgoing("messages", [], {}))["seq"] > first["seq"]
    await task


async def test_cancel_only_matching_run() -> None:
    session = ThreadSession("t1")
    task = asyncio.create_task(asyncio.sleep(10))
    session.begin_run("run-1", task)
    assert not session.cancel("run-lain")
    assert session.cancel("run-1")
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not session.cancel()


def test_idle_sessions_are_swept(monkeypatch: pytest.MonkeyPatch) -> None:
    import server.protocol as protocol

    registry = SessionRegistry()
    old = registry.get("t-lama")
    old.last_used -= protocol.SESSION_IDLE_SECONDS + 1
    watched = registry.get("t-ditonton")
    watched.subscribe(Subscription(frozenset({"values"})), None)
    watched.last_used -= protocol.SESSION_IDLE_SECONDS + 1
    registry.get("t-baru")
    assert registry.find("t-lama") is None
    assert registry.find("t-ditonton") is watched
    assert len(registry) == 2


def test_restore_interrupts_once_and_not_while_running() -> None:
    session = ThreadSession("t1")
    assert session.restore_interrupts([FakeInterrupt()]) == 1
    [(event, _)] = list(session.buffer)
    assert event["method"] == "input.requested"
    assert event["event_id"] == "synth:restored:input||i1"
    assert (
        event["params"]["data"]["payload"]["action_requests"][0]["name"] == "write_file"
    )
    # Sudah ada di penampung → tidak dikirim dua kali.
    assert session.restore_interrupts([FakeInterrupt()]) == 0


async def test_restore_interrupts_skipped_while_run_active() -> None:
    session = ThreadSession("t1")
    task = asyncio.create_task(asyncio.sleep(10))
    session.begin_run("run-1", task)
    assert session.restore_interrupts([FakeInterrupt()]) == 0
    task.cancel()
