"""Unit test kerangka server FastAPI (tanpa panggil LLM)."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore
from langgraph.types import Checkpointer

import agent as agent_module
from server.app import create_app, default_agent_factory
from tests.unit_tests.fakes import scripted


class RecordingFactory:
    """Factory palsu: mencatat checkpointer + store yang diberikan server."""

    def __init__(self) -> None:
        self.calls: list[tuple[Checkpointer, BaseStore]] = []

    def __call__(self, checkpointer: Checkpointer, store: BaseStore) -> Any:
        self.calls.append((checkpointer, store))
        return agent_module.build_agent(
            model=scripted([AIMessage("Halo!")]), checkpointer=checkpointer, store=store
        )


def test_health_ok() -> None:
    with TestClient(create_app(RecordingFactory())) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "agent": "ready"}


def test_agent_built_once_at_startup_with_checkpointer_and_store() -> None:
    factory = RecordingFactory()
    with TestClient(create_app(factory)) as client:
        for _ in range(3):
            client.get("/health")
        agent = client.app.state.agent  # type: ignore[attr-defined]
    assert len(factory.calls) == 1
    checkpointer, store = factory.calls[0]
    assert checkpointer is not None and store is not None
    assert agent.checkpointer is checkpointer
    assert agent.store is store


def test_default_factory_builds_real_agent_with_given_storage() -> None:
    checkpointer, store = InMemorySaver(), InMemoryStore()
    agent = default_agent_factory(checkpointer, store)
    assert agent.checkpointer is checkpointer
    assert agent.store is store
    assert "HumanInTheLoopMiddleware.after_model" in agent.nodes


def test_built_agent_runs_in_server() -> None:
    """Agent yang dirakit server bisa dipanggil (model palsu, thread + user_id)."""
    with TestClient(create_app(RecordingFactory())) as client:
        agent = client.app.state.agent  # type: ignore[attr-defined]
        result = agent.invoke(
            {"messages": [{"role": "user", "content": "Halo"}]},
            config={"configurable": {"thread_id": "t1"}},
            context=agent_module.Context(user_id="user-a"),
        )
    assert result["messages"][-1].text == "Halo!"
