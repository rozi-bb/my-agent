"""Unit test TodayMiddleware: tanggal hari ini masuk ke akhir system prompt."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

import agent as agent_module
from tests.unit_tests.fakes import scripted
from today import today_note

FIXED = datetime(2026, 11, 29, 9, 0, tzinfo=ZoneInfo("Asia/Jakarta"))


def test_note_uses_indonesian_date() -> None:
    assert "Minggu, 29 November 2026" in today_note(FIXED)


def _system_prompt() -> str:
    model = scripted([AIMessage("Halo!")])
    agent = agent_module.build_agent(
        model=model, checkpointer=InMemorySaver(), store=InMemoryStore()
    )
    agent.invoke(
        {"messages": [{"role": "user", "content": "Halo"}]},
        config={"configurable": {"thread_id": "t1"}},
        context=agent_module.Context(user_id="user-a"),
    )
    content = model.seen[0][0].content
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content if isinstance(b, dict))
    return str(content)


def test_agent_prompt_has_today_after_instructions() -> None:
    prompt = _system_prompt()
    assert prompt.startswith(agent_module.SYSTEM_PROMPT[:200])  # awal prompt tetap
    assert "Tanggal hari ini:" in prompt
    assert prompt.index("Tanggal hari ini:") > len(agent_module.SYSTEM_PROMPT)
