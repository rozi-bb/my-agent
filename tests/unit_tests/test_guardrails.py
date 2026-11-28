"""Unit test guardrails: file rahasia ditolak, run berhenti rapi di 30 panggilan model."""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from typing import Any

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

import agent as agent_module
from tests.unit_tests.fakes import ScriptedModel, scripted


def _invoke(model: ScriptedModel, text: str = "Kerjakan.") -> dict[str, Any]:
    agent = agent_module.build_agent(
        model=model, checkpointer=InMemorySaver(), store=InMemoryStore()
    )
    return agent.invoke(
        {"messages": [{"role": "user", "content": text}]},
        config={"configurable": {"thread_id": "t1"}},
        context=agent_module.Context(user_id="user-a"),
    )


def _call(name: str, args: dict[str, Any], n: int = 0) -> AIMessage:
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": args, "id": f"c{n}"}]
    )


@pytest.mark.parametrize(
    "path", ["/.env", "/workspace/.env", "/memories/.env", "/proyek/.env.production"]
)
@pytest.mark.parametrize(
    "tool,args",
    [
        ("read_file", {}),
        ("write_file", {"content": "X=1"}),
        ("edit_file", {"old_string": "a", "new_string": "b"}),
    ],
)
def test_env_files_are_denied_everywhere(path: str, tool: str, args: dict) -> None:
    result = _invoke(
        scripted([_call(tool, {"file_path": path, **args}), AIMessage("x")])
    )
    tool_msg = next(m for m in result["messages"] if isinstance(m, ToolMessage))
    assert "permission denied" in tool_msg.text.lower()
    assert not result.get("__interrupt__")  # ditolak langsung, bukan minta izin


def test_normal_files_are_not_blocked_by_env_rule() -> None:
    result = _invoke(
        scripted(
            [
                _call("write_file", {"file_path": "/environment.md", "content": "ok"}),
                AIMessage("x"),
            ]
        )
    )
    assert "/environment.md" in result["files"]


def _endless_tool_calls() -> Iterator[AIMessage]:
    # Model yang tidak pernah berhenti memanggil tool (agent "muter").
    for n in itertools.count():
        yield _call("ls", {"path": "/"}, n)


def test_runaway_agent_stops_gracefully_at_model_call_limit() -> None:
    model = ScriptedModel(messages=_endless_tool_calls())
    model.seen = []
    # Kalau rem darurat (recursion_limit 300) yang kena duluan, ini error GraphRecursionError.
    result = _invoke(model)
    assert len(model.seen) == agent_module.MODEL_CALL_LIMIT == 30
    last = result["messages"][-1]
    assert isinstance(last, AIMessage) and not last.tool_calls
    assert "limit" in last.text.lower()


def _delegate(n: int) -> AIMessage:
    return _call(
        "task", {"description": f"Tugas {n}", "subagent_type": "general-purpose"}, n
    )


def test_fourth_subagent_call_is_blocked() -> None:
    # Naskah bersambung: tiap `task` diikuti 1 balasan subagent.
    replies: list[AIMessage] = []
    for n in range(4):
        replies += [_delegate(n), AIMessage(f"hasil subagent {n}")]
    replies.append(AIMessage("Selesai."))
    model = scripted(replies)
    result = _invoke(model)
    task_results = [
        m for m in result["messages"] if isinstance(m, ToolMessage) and m.name == "task"
    ]
    assert agent_module.TASK_LIMIT == 3
    assert len(task_results) == 4
    assert all("hasil subagent" in m.text for m in task_results[:3])
    assert (
        "limit" in task_results[3].text.lower()
    )  # yang ke-4 ditolak, subagent tidak jalan
