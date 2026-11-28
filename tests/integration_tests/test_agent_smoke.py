"""Smoke test ke LLM asli (pakai token). Jalankan: uv run pytest -m integration"""

import pytest

from agent import agent

pytestmark = [pytest.mark.integration, pytest.mark.anyio]


async def test_agent_replies_to_greeting() -> None:
    result = await agent.ainvoke(
        {"messages": [{"role": "user", "content": "Halo! Jawab dalam satu kalimat."}]},
        config={"recursion_limit": 10},
    )
    last = result["messages"][-1]
    assert last.type == "ai"
    assert last.text.strip()
    assert not last.tool_calls
