"""Unit test memory: namespace per user, routing backend, dan izin tulis.

Alur lengkap dicoba pakai model palsu (tanpa API): tulis memory -> berhenti minta
izin -> disetujui -> tersimpan di store user itu -> thread baru membacanya.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from deepagents.backends import StateBackend, StoreBackend
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

import agent as agent_module
import memory
from tests.unit_tests.fakes import scripted as _model
from tests.unit_tests.fakes import write_call as _write

PREFERENCE = "User suka jawaban pakai bullet point."


def _run(user_id: str, thread_id: str) -> dict[str, Any]:
    return {
        "config": {"configurable": {"thread_id": thread_id}},
        "context": agent_module.Context(user_id=user_id),
    }


def _say(text: str) -> dict[str, Any]:
    return {"messages": [{"role": "user", "content": text}]}


# --- namespace ---------------------------------------------------------------


def _rt(user_id: str | None) -> Any:
    return SimpleNamespace(context=SimpleNamespace(user_id=user_id))


def test_namespace_is_per_user() -> None:
    assert memory.memory_namespace(_rt("user-a")) == ("memories", "user-a")
    assert memory.memory_namespace(_rt("user-a")) != memory.memory_namespace(
        _rt("user-b")
    )


@pytest.mark.parametrize("user_id", [None, "", "   "])
def test_namespace_without_user_id_is_error(user_id: str | None) -> None:
    with pytest.raises(memory.MissingUserIdError):
        memory.memory_namespace(_rt(user_id))


def test_namespace_without_context_is_error() -> None:
    with pytest.raises(memory.MissingUserIdError):
        memory.memory_namespace(SimpleNamespace(context=None))
    with pytest.raises(memory.MissingUserIdError):
        memory.memory_namespace(None)


# --- konfigurasi ---------------------------------------------------------------


def test_backend_routes_only_memories_to_store() -> None:
    backend = memory.build_backend()
    assert isinstance(backend.default, StateBackend)
    assert set(backend.routes) == {"/memories/"}
    assert isinstance(backend.routes["/memories/"], StoreBackend)


def test_profile_lives_under_memory_route() -> None:
    assert memory.PROFILE_PATH.startswith(memory.MEMORY_ROUTE)


def test_memory_writes_need_approval() -> None:
    [rule] = memory.MEMORY_PERMISSIONS
    assert rule.operations == ["write"]
    assert rule.paths == ["/memories/**"]
    assert rule.mode == "interrupt"


def test_agent_has_approval_step() -> None:
    assert "HumanInTheLoopMiddleware.after_model" in agent_module.agent.nodes


# --- alur lengkap pakai model palsu ---------------------------------------------


@pytest.fixture
def store() -> Iterator[InMemoryStore]:
    yield InMemoryStore()


def _agent(replies: list[AIMessage], store: InMemoryStore) -> Any:
    return agent_module.build_agent(
        model=_model(replies), checkpointer=InMemorySaver(), store=store
    )


def test_memory_write_waits_for_approval_then_saves_for_that_user_only(
    store: InMemoryStore,
) -> None:
    agent = _agent([_write(memory.PROFILE_PATH, PREFERENCE), AIMessage("Oke.")], store)
    run = _run("user-a", "t1")

    first = agent.invoke(_say("Ingat ya, aku suka bullet point."), **run)
    assert first["__interrupt__"], "tulis memory harus berhenti minta izin"
    assert store.search(("memories", "user-a")) == []

    agent.invoke(Command(resume={"decisions": [{"type": "approve"}]}), **run)
    [item] = store.search(("memories", "user-a"))
    assert PREFERENCE in str(item.value)
    assert store.search(("memories", "user-b")) == []


def test_rejected_memory_write_saves_nothing(store: InMemoryStore) -> None:
    agent = _agent(
        [_write(memory.PROFILE_PATH, PREFERENCE), AIMessage("Oke, tidak kusimpan.")],
        store,
    )
    run = _run("user-a", "t1")
    agent.invoke(_say("Ingat ya, aku suka bullet point."), **run)
    agent.invoke(Command(resume={"decisions": [{"type": "reject"}]}), **run)
    assert store.search(("memories", "user-a")) == []


def test_workspace_write_does_not_need_approval(store: InMemoryStore) -> None:
    agent = _agent([_write("/catatan.md", "isi"), AIMessage("Sudah.")], store)
    result = agent.invoke(_say("Tulis catatan."), **_run("user-a", "t1"))
    assert not result.get("__interrupt__")
    assert "/catatan.md" in result["files"]
    assert store.search(("memories", "user-a")) == []


def test_new_thread_loads_saved_memory_only_for_owner(store: InMemoryStore) -> None:
    store.put(
        ("memories", "user-a"),
        "/profil.md",
        {"content": PREFERENCE, "encoding": "utf-8"},
    )

    def system_prompt_for(user_id: str) -> str:
        model = _model([AIMessage("Halo!")])
        agent = agent_module.build_agent(
            model=model, checkpointer=InMemorySaver(), store=store
        )
        agent.invoke(_say("Halo"), **_run(user_id, f"thread-{user_id}"))
        return str(model.seen[0][0].content)

    assert PREFERENCE in system_prompt_for("user-a")
    assert PREFERENCE not in system_prompt_for("user-b")


def test_run_without_user_id_fails(store: InMemoryStore) -> None:
    agent = _agent([AIMessage("Halo!")], store)
    with pytest.raises(memory.MissingUserIdError):
        agent.invoke(_say("Halo"), config={"configurable": {"thread_id": "t1"}})
