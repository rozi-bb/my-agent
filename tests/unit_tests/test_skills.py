"""Unit test skills: file SKILL.md valid, dimuat ke prompt, dan hanya-baca."""

from __future__ import annotations

import re
from typing import Any

import pytest
from deepagents.backends import FilesystemBackend
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

import agent as agent_module
import memory
from tests.unit_tests.fakes import scripted

SKILLS = ["riset-web", "tulis-laporan"]
FRONTMATTER = re.compile(r"\A---\nname: (?P<name>.+)\ndescription: (?P<desc>.+)\n---\n")


@pytest.mark.parametrize("name", SKILLS)
def test_skill_file_has_valid_frontmatter(name: str) -> None:
    text = (memory.SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")
    match = FRONTMATTER.match(text)
    assert match, name
    assert match["name"] == name  # deepagents mewajibkan nama = nama folder
    assert 20 < len(match["desc"]) <= 1024


def test_skills_route_is_sandboxed_filesystem() -> None:
    backend = memory.build_backend().routes["/skills/"]
    assert isinstance(backend, FilesystemBackend)
    assert backend.virtual_mode


def test_skill_writes_are_denied() -> None:
    [rule] = [r for r in memory.FILE_PERMISSIONS if r.paths == ["/skills/**"]]
    assert (rule.operations, rule.mode) == (["write"], "deny")


def _call(name: str, args: dict[str, Any]) -> AIMessage:
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": args, "id": f"c-{name}"}]
    )


def _run(replies: list[AIMessage]) -> tuple[dict[str, Any], Any]:
    model = scripted(replies)
    agent = agent_module.build_agent(
        model=model, checkpointer=InMemorySaver(), store=InMemoryStore()
    )
    result = agent.invoke(
        {"messages": [{"role": "user", "content": "Bikin laporan."}]},
        config={"configurable": {"thread_id": "t1"}},
        context=agent_module.Context(user_id="user-a"),
    )
    return result, model


def test_skill_list_reaches_prompt_and_skill_can_be_read() -> None:
    result, model = _run(
        [
            _call("read_file", {"file_path": "/skills/tulis-laporan/SKILL.md"}),
            AIMessage("Oke."),
        ]
    )
    system = str(model.seen[0][0].content)
    for name in SKILLS:
        assert name in system
    tool_msg = next(m for m in result["messages"] if isinstance(m, ToolMessage))
    assert "Struktur file" in tool_msg.text


def test_agent_cannot_overwrite_skill() -> None:
    before = (memory.SKILLS_DIR / "riset-web" / "SKILL.md").read_text(encoding="utf-8")
    result, _ = _run(
        [
            _call(
                "write_file",
                {"file_path": "/skills/riset-web/SKILL.md", "content": "rusak"},
            ),
            AIMessage("Gagal."),
        ]
    )
    tool_msg = next(m for m in result["messages"] if isinstance(m, ToolMessage))
    assert "denied" in tool_msg.text.lower() or "izin" in tool_msg.text.lower()
    after = (memory.SKILLS_DIR / "riset-web" / "SKILL.md").read_text(encoding="utf-8")
    assert after == before


def test_skills_route_cannot_escape_folder() -> None:
    result, _ = _run(
        [_call("read_file", {"file_path": "/skills/../.env"}), AIMessage("Tidak bisa.")]
    )
    tool_msg = next(m for m in result["messages"] if isinstance(m, ToolMessage))
    assert "traversal" in tool_msg.text.lower()
    assert "DEEPSEEK_API_KEY" not in tool_msg.text
