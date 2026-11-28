"""Unit test agent: cek struktur graph, tanpa memanggil LLM."""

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
