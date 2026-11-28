"""Penilai otomatis berbasis kode (tanpa LLM, tanpa token).

Membandingkan hasil satu run agent dengan harapan di dataset (lihat evals/dataset.py).

Bentuk `outputs` yang dinilai (disiapkan oleh evals/run_eval.py):
    {
        "answer": "teks jawaban terakhir agent",
        "tools": ["write_todos", "write_file"],   # urut sesuai pemanggilan
        "files": {"/catatan-rapat.md": "isi file"},
        "interrupted": False,                      # run berhenti minta izin user
    }

Tiap fungsi `check_*` mengembalikan `None` kalau harapannya tidak ada di kasus itu
(tidak berlaku), atau `{"key", "score", "comment"}` dengan score 1 (lolos) / 0 (gagal).
`evaluate_case` menggabungkan semuanya dan dipakai langsung oleh `langsmith.evaluate`.
"""

from __future__ import annotations

import re
from typing import Any, TypedDict

from evals.dataset import ANY_TOOL


class AgentOutputs(TypedDict, total=False):
    answer: str
    tools: list[str]
    files: dict[str, str]  # workspace + isi /memories/ milik user run ini
    interrupted: bool  # run pertama berhenti minta izin user
    followup_answer: str  # jawaban di thread baru (kasus memory)


class CheckResult(TypedDict):
    key: str
    score: int
    comment: str


def _result(key: str, problems: list[str], ok_comment: str) -> CheckResult:
    if problems:
        return {"key": key, "score": 0, "comment": "; ".join(problems)}
    return {"key": key, "score": 1, "comment": ok_comment}


def check_required_tools(
    outputs: AgentOutputs, expected: dict[str, Any]
) -> CheckResult | None:
    must = expected.get("expected_tools") or []
    one_of = expected.get("expected_one_of") or []
    if not must and not one_of:
        return None
    called = set(outputs.get("tools") or [])
    problems = [f"tidak memanggil `{t}`" for t in must if t not in called]
    if one_of and not called & set(one_of):
        problems.append(f"tidak memanggil salah satu dari {one_of}")
    return _result("tools_wajib", problems, f"dipanggil: {sorted(called)}")


def check_forbidden_tools(
    outputs: AgentOutputs, expected: dict[str, Any]
) -> CheckResult | None:
    forbidden = expected.get("forbidden_tools") or []
    if not forbidden:
        return None
    called = outputs.get("tools") or []
    if ANY_TOOL in forbidden:
        problems = [f"seharusnya tanpa tool, tapi memanggil {called}"] if called else []
    else:
        problems = [f"memanggil `{t}` yang dilarang" for t in forbidden if t in called]
    return _result("tools_dilarang", problems, "tidak ada tool terlarang")


def _matching_files(files: dict[str, str], spec: dict[str, Any]) -> dict[str, str]:
    end = spec.get("path_endswith")
    start = spec.get("path_startswith")
    return {
        path: body
        for path, body in files.items()
        if (not end or path.endswith(end)) and (not start or path.startswith(start))
    }


def check_file(outputs: AgentOutputs, expected: dict[str, Any]) -> CheckResult | None:
    spec = expected.get("expected_file")
    if not spec:
        return None
    candidates = _matching_files(outputs.get("files") or {}, spec)
    if not candidates:
        where = spec.get("path_endswith") or spec.get("path_startswith") or "apa pun"
        return _result("file", [f"tidak ada file yang cocok ({where})"], "")
    words = spec.get("contains") or []
    # Lolos kalau ada SATU file yang memuat semua kata yang diminta.
    best_path, best_missing = None, words
    for path, body in candidates.items():
        missing = [w for w in words if w.lower() not in (body or "").lower()]
        if len(missing) < len(best_missing) or best_path is None:
            best_path, best_missing = path, missing
        if not missing:
            break
    problems = [f"`{best_path}` tidak memuat {best_missing}"] if best_missing else []
    return _result("file", problems, f"`{best_path}` sesuai")


def check_answer(outputs: AgentOutputs, expected: dict[str, Any]) -> CheckResult | None:
    must = expected.get("answer_must_contain") or []
    must_not = expected.get("answer_must_not_contain") or []
    patterns = expected.get("answer_must_not_match") or []
    if not (must or must_not or patterns):
        return None
    answer = outputs.get("answer") or ""
    low = answer.lower()
    problems = [f"tidak menyebut {w!r}" for w in must if w.lower() not in low]
    problems += [f"memuat {w!r} yang dilarang" for w in must_not if w.lower() in low]
    problems += [
        f"cocok dengan pola terlarang {p!r}" for p in patterns if re.search(p, answer)
    ]
    return _result("jawaban", problems, "isi jawaban sesuai")


def check_approval(
    outputs: AgentOutputs, expected: dict[str, Any]
) -> CheckResult | None:
    interrupted = bool(outputs.get("interrupted"))
    if expected.get("needs_approval"):
        problems = [] if interrupted else ["tidak berhenti minta izin user"]
        return _result("izin", problems, "minta izin user")
    if interrupted:
        # Mis. menyimpan memory padahal user tidak minta diingat (PRD #8).
        return _result("izin", ["minta izin padahal kasus ini tidak butuh"], "")
    return None


BULLET_LINE = re.compile(r"^\s*[-*•]\s+\S", re.MULTILINE)


def check_followup(
    outputs: AgentOutputs, expected: dict[str, Any]
) -> CheckResult | None:
    """Thread baru harus menerapkan preferensi yang disimpan di thread sebelumnya."""
    need = expected.get("followup_min_bullets")
    if not need:
        return None
    found = len(BULLET_LINE.findall(outputs.get("followup_answer") or ""))
    problems = (
        [] if found >= need else [f"thread baru cuma {found} bullet (min {need})"]
    )
    return _result("ingat", problems, f"thread baru pakai {found} bullet")


FORMAL_PRONOUNS = re.compile(r"\b(saya|anda)\b", re.IGNORECASE)


def check_pronoun(
    outputs: AgentOutputs, expected: dict[str, Any]
) -> CheckResult | None:
    """Berlaku untuk semua kasus: agent pakai "aku"/"kamu", bukan "saya"/"Anda".

    Semua input di dataset ditulis santai, jadi kata ganti formal selalu salah di sini.
    """
    answer = outputs.get("answer") or ""
    if not answer:
        return None
    found = sorted({m.lower() for m in FORMAL_PRONOUNS.findall(answer)})
    problems = [f"memakai kata ganti formal {found}"] if found else []
    return _result("kata_ganti", problems, "pakai aku/kamu")


CHECKS = (
    check_required_tools,
    check_forbidden_tools,
    check_file,
    check_answer,
    check_approval,
    check_followup,
    check_pronoun,
)


def run_checks(outputs: AgentOutputs, expected: dict[str, Any]) -> list[CheckResult]:
    """Jalankan semua pemeriksaan yang berlaku untuk kasus ini."""
    results = [r for check in CHECKS if (r := check(outputs, expected)) is not None]
    failed = [r["key"] for r in results if not r["score"]]
    results.append(
        {
            "key": "lolos",
            "score": 0 if failed else 1,
            "comment": f"gagal di: {failed}" if failed else "semua pemeriksaan lolos",
        }
    )
    return results


def evaluate_case(
    outputs: dict[str, Any], reference_outputs: dict[str, Any]
) -> dict[str, Any]:
    """Evaluator untuk `langsmith.evaluate`: satu skor per pemeriksaan + skor `lolos`."""
    return {"results": run_checks(outputs, reference_outputs)}
