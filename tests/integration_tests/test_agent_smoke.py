"""Smoke test ke LLM asli (pakai token). Jalankan: uv run pytest -m integration"""

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from agent import Context, build_agent

pytestmark = [pytest.mark.integration, pytest.mark.anyio]


async def test_agent_replies_to_greeting() -> None:
    # Memory dimuat tiap run, jadi agent butuh store dan user_id walaupun cuma menyapa.
    agent = build_agent(checkpointer=InMemorySaver(), store=InMemoryStore())
    result = await agent.ainvoke(
        {"messages": [{"role": "user", "content": "Halo! Jawab dalam satu kalimat."}]},
        # Sapaan tanpa tool butuh 12 langkah graph (diukur pakai model palsu, setelah
        # middleware pembatas M7). 20 cukup untuk menangkap agent yang muter.
        config={"recursion_limit": 20, "configurable": {"thread_id": "smoke"}},
        context=Context(user_id="smoke-test"),
    )
    last = result["messages"][-1]
    assert last.type == "ai"
    assert last.text.strip()
    assert not last.tool_calls
    assert not result.get("__interrupt__")
