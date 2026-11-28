"""Unit test agent: cek struktur graph, tanpa memanggil LLM."""

import dataclasses

import pytest
from langgraph.graph.state import CompiledStateGraph

import agent as agent_module


def _tool_names() -> set[str]:
    return set(agent_module.agent.nodes["tools"].bound.tools_by_name)


def test_agent_is_compiled_graph() -> None:
    assert isinstance(agent_module.agent, CompiledStateGraph)


def test_system_prompt_comes_from_instructions_md() -> None:
    text = (agent_module.HERE / "instructions.md").read_text(encoding="utf-8")
    assert text.strip()
    assert agent_module.SYSTEM_PROMPT == text


def test_planning_tool_is_available() -> None:
    # Dipasang manual lewat TodoListMiddleware (lihat agent.py).
    assert "write_todos" in _tool_names()


def test_recursion_limit_replaces_default() -> None:
    # Bawaan create_deep_agent 9999; kita pasang rem sendiri (lihat agent.py).
    assert agent_module.RECURSION_LIMIT == 300
    assert agent_module.agent.config["recursion_limit"] == agent_module.RECURSION_LIMIT


def test_builtin_file_and_subagent_tools_are_available() -> None:
    assert {
        "ls",
        "read_file",
        "write_file",
        "edit_file",
        "glob",
        "grep",
        "task",
    } <= _tool_names()


def test_context_schema_requires_user_id() -> None:
    # Studio dan API membaca schema ini untuk tahu field context apa yang harus diisi.
    assert agent_module.agent.context_schema is agent_module.Context
    schema = agent_module.agent.get_context_jsonschema()
    assert schema["properties"]["user_id"]["type"] == "string"
    assert schema["required"] == ["user_id"]


def test_context_is_immutable() -> None:
    ctx = agent_module.Context(user_id="user-a")
    with pytest.raises(dataclasses.FrozenInstanceError):
        ctx.user_id = "user-b"  # type: ignore[misc]


def test_web_tools_are_available() -> None:
    assert {"web_search", "fetch_url"} <= _tool_names()


def test_web_search_is_limited_per_run() -> None:
    # PRD #13: maks 10 pencarian web per run.
    assert agent_module.WEB_SEARCH_LIMIT == 10
    assert "ToolCallLimitMiddleware[web_search].after_model" in agent_module.agent.nodes
