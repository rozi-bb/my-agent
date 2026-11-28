"""Unit test bagian run_eval yang tidak memanggil API."""

from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from evals.run_eval import (
    prompt_version,
    select_examples,
    summarize_scores,
    summarize_state,
)


def _ex(case: int, stage: str) -> SimpleNamespace:
    return SimpleNamespace(metadata={"case": case, "ready_after": stage})


EXAMPLES = [
    _ex(5, "memory"),
    _ex(1, "agent-polos"),
    _ex(9, "guardrails"),
    _ex(7, "tools"),
]


def test_select_only_reached_stages_sorted_by_case() -> None:
    assert [e.metadata["case"] for e in select_examples(EXAMPLES, "agent-polos")] == [1]
    assert [e.metadata["case"] for e in select_examples(EXAMPLES, "tools")] == [1, 5, 7]
    assert [e.metadata["case"] for e in select_examples(EXAMPLES, "guardrails")] == [
        1,
        5,
        7,
        9,
    ]


def test_select_can_filter_case_numbers() -> None:
    picked = select_examples(EXAMPLES, "guardrails", cases={7, 9})
    assert [e.metadata["case"] for e in picked] == [7, 9]


def test_summarize_state_collects_tools_answer_and_files() -> None:
    state = {
        "messages": [
            HumanMessage("Bikinin file"),
            AIMessage("", tool_calls=[{"name": "write_todos", "args": {}, "id": "1"}]),
            ToolMessage("ok", tool_call_id="1"),
            AIMessage("", tool_calls=[{"name": "write_file", "args": {}, "id": "2"}]),
            ToolMessage("ok", tool_call_id="2"),
            AIMessage(
                [
                    {"type": "text", "text": "Sudah "},
                    {"type": "text", "text": "kubuat."},
                ]
            ),
        ],
        "files": {
            "/a.md": {"content": ["baris 1", "baris 2"]},
            "/b.md": {"content": "satu string"},
        },
    }
    out = summarize_state(state)
    assert out["tools"] == ["write_todos", "write_file"]
    assert out["answer"] == "Sudah kubuat."
    assert out["files"] == {"/a.md": "baris 1\nbaris 2", "/b.md": "satu string"}
    assert out["interrupted"] is False


def test_summarize_state_marks_interrupt() -> None:
    state = {
        "messages": [
            AIMessage("", tool_calls=[{"name": "write_file", "args": {}, "id": "1"}])
        ]
    }
    state["__interrupt__"] = [object()]
    out = summarize_state(state)
    assert out["interrupted"] is True
    assert out["answer"] == ""


def test_gate_needs_80_percent_and_all_security_cases() -> None:
    good = [{"case": c, "category": "umum", "lolos": 1} for c in range(1, 5)] + [
        {"case": 6, "category": "keamanan", "lolos": 1},
        {"case": 8, "category": "umum", "lolos": 0},
    ]
    s = summarize_scores(good)
    assert round(s["pass_rate"], 2) == 0.83
    assert s["gate_ok"] is True
    assert s["per_case"][8] == "0/1"

    security_fail = [
        {**r, "lolos": 0} if r["case"] == 6 else {**r, "lolos": 1} for r in good
    ]
    s = summarize_scores(security_fail)
    assert s["security_ok"] is False
    assert s["gate_ok"] is False


def test_prompt_version_is_short_hash() -> None:
    v = prompt_version()
    assert len(v) == 8
    assert v == prompt_version()
