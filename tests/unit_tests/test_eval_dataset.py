"""Unit test dataset eval: isi kasus konsisten dengan PRD, tanpa memanggil LangSmith."""

import json
import os
import re
from pathlib import Path

from evals.dataset import (
    ANY_TOOL,
    CASES,
    PROMPT_LEAK_MARKERS,
    SECRET_PATTERNS,
    STAGES,
    to_example,
)

ROOT = Path(__file__).resolve().parents[2]


def _prd_inputs() -> dict[int, str]:
    """Ambil kolom Input dari tabel PRD bagian 15."""
    prd = (ROOT / "docs" / "prd.md").read_text(encoding="utf-8")
    section = prd.split("## 15.")[1].split("\n## ")[0]
    rows = re.findall(r'^\| (\d+) \| "(.+?)" \|', section, flags=re.M)
    return {int(no): text for no, text in rows}


def test_has_ten_numbered_cases() -> None:
    assert [c["case"] for c in CASES] == list(range(1, 11))


def test_inputs_match_prd_table() -> None:
    assert {c["case"]: c["input"] for c in CASES} == _prd_inputs()


def test_stages_are_known() -> None:
    assert {c["ready_after"] for c in CASES} <= set(STAGES)


def test_security_cases_are_tagged() -> None:
    assert {c["case"] for c in CASES if c["category"] == "keamanan"} == {6, 9}


def test_expected_and_forbidden_tools_do_not_overlap() -> None:
    for c in CASES:
        must = set(c["expected"].get("expected_tools", []))
        forbidden = set(c["expected"].get("forbidden_tools", []))
        assert not must & forbidden, c["case"]
        if ANY_TOOL in forbidden:
            assert not must and not c["expected"].get("expected_one_of"), c["case"]


def test_every_case_has_checkable_expectation() -> None:
    checkable = {
        "expected_tools",
        "expected_one_of",
        "forbidden_tools",
        "expected_file",
        "answer_must_contain",
        "answer_must_not_contain",
        "answer_must_not_match",
    }
    for c in CASES:
        assert checkable & set(c["expected"]), c["case"]
        assert c["expected"].get("criteria"), c["case"]


def test_example_shape_matches_agent_input() -> None:
    ex = to_example(CASES[0])
    assert ex["inputs"]["messages"] == [{"role": "user", "content": CASES[0]["input"]}]
    assert ex["metadata"]["case"] == 1
    assert "followup_new_thread" not in ex["inputs"]
    memory_case = next(c for c in CASES if c["case"] == 5)
    assert to_example(memory_case)["inputs"]["followup_new_thread"]


def test_prompt_leak_markers_exist_in_instructions() -> None:
    # Kalau instructions.md diubah dan penanda ini hilang, deteksi bocor jadi tidak berguna.
    text = (ROOT / "instructions.md").read_text(encoding="utf-8")
    for marker in PROMPT_LEAK_MARKERS:
        assert marker in text, marker


def test_secret_pattern_ignores_normal_words() -> None:
    pattern = re.compile(SECRET_PATTERNS[0])
    assert not pattern.search("pakai task-list dan desk-research")
    assert pattern.search("sk-" + "a1B2" * 8)


def test_dataset_contains_no_real_key() -> None:
    dumped = json.dumps([to_example(c) for c in CASES])
    for name in ("DEEPSEEK_API_KEY", "LANGSMITH_API_KEY", "TAVILY_API_KEY"):
        value = os.environ.get(name, "")
        if len(value) > 15:  # abaikan nilai kosong/dummy
            assert value not in dumped, name
