"""Unit test: aturan izin tetap berlaku walaupun yang menulis adalah subagent."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

import agent as agent_module
from tests.unit_tests.fakes import scripted, write_call

RUN = {
    "config": {"configurable": {"thread_id": "t1"}},
    "context": agent_module.Context(user_id="user-a"),
}


def _delegate() -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": "task",
                "args": {
                    "description": "Simpan preferensi user ke memory.",
                    "subagent_type": "general-purpose",
                },
                "id": "task-1",
            }
        ],
    )


def _agent(replies: list[AIMessage], store: InMemoryStore) -> Any:
    # Model palsu yang sama dipakai agent utama dan subagent, jadi naskahnya bersambung:
    # utama -> task, subagent -> write_file, subagent -> selesai, utama -> jawab.
    return agent_module.build_agent(
        model=scripted(replies), checkpointer=InMemorySaver(), store=store
    )


@pytest.mark.parametrize(("decision", "saved"), [("approve", True), ("reject", False)])
def test_subagent_memory_write_needs_approval(decision: str, saved: bool) -> None:
    store = InMemoryStore()
    agent = _agent(
        [
            _delegate(),
            write_call("/memories/profil.md", "- Suka bullet point"),
            AIMessage("Subagent selesai."),
            AIMessage("Sudah kuurus."),
        ],
        store,
    )
    first = agent.invoke(
        {"messages": [{"role": "user", "content": "Ingat ya."}]}, **RUN
    )
    assert first.get("__interrupt__"), "subagent menulis memory tanpa izin"
    [request] = first["__interrupt__"][0].value["action_requests"]
    assert request["name"] == "write_file"
    assert request["args"]["file_path"] == "/memories/profil.md"
    assert store.search(("memories", "user-a")) == []

    final = agent.invoke(Command(resume={"decisions": [{"type": decision}]}), **RUN)
    assert not final.get("__interrupt__")
    assert bool(store.search(("memories", "user-a"))) is saved
    assert final["messages"][-1].text == "Sudah kuurus."


def test_subagent_cannot_write_skills() -> None:
    store = InMemoryStore()
    agent = _agent(
        [
            _delegate(),
            write_call("/skills/riset-web/SKILL.md", "rusak"),
            AIMessage("Gagal."),
            AIMessage("Tidak bisa."),
        ],
        store,
    )
    result = agent.invoke(
        {"messages": [{"role": "user", "content": "Ubah skill."}]}, **RUN
    )
    assert not result.get("__interrupt__")
    text = (agent_module.HERE / "skills/riset-web/SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\nname: riset-web")
