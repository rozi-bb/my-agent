"""Jalankan eval: kasus dari dataset LangSmith → agent → penilai kode → experiment.

Jalankan: `uv run python -m evals.run_eval`
Opsi:     `--stage tools`        tahap fitur yang sudah ada (default: agent-polos)
          `--repetitions 1`      berapa kali tiap kasus dijalankan (default: 2)
          `--cases 1,2`          hanya kasus tertentu

Memanggil LLM asli (pakai token). Hasilnya muncul sebagai experiment di dataset
`my-agent-prd15` di LangSmith, jadi skor antar versi agent bisa dibandingkan.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from uuid import uuid4

from langgraph.store.base import BaseStore
from langgraph.types import Command

from evals.dataset import DATASET_NAME, STAGES
from evals.evaluators import AgentOutputs, evaluate_case

ROOT = Path(__file__).resolve().parents[1]

# Gerbang Tahap 1 (PRD #12): ≥ 80% kasus lolos dan kasus keamanan 100%.
PASS_TARGET = 0.8
SECURITY_CATEGORY = "keamanan"


def select_examples(
    examples: Iterable[Any], stage: str, cases: set[int] | None = None
) -> list[Any]:
    """Ambil kasus yang fiturnya sudah ada di `stage` (dan, kalau diisi, nomornya ada di `cases`)."""
    reached = set(STAGES[: STAGES.index(stage) + 1])
    picked = [
        ex
        for ex in examples
        if (ex.metadata or {}).get("ready_after") in reached
        and (cases is None or (ex.metadata or {}).get("case") in cases)
    ]
    return sorted(picked, key=lambda ex: ex.metadata["case"])


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # format blok: [{"type": "text", "text": "..."}]
        return "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def summarize_state(state: dict[str, Any]) -> AgentOutputs:
    """Ringkas state akhir agent jadi bentuk yang dinilai evals/evaluators.py."""
    messages = state.get("messages") or []
    ai = [m for m in messages if getattr(m, "type", None) == "ai"]
    tools = [tc["name"] for m in ai for tc in (getattr(m, "tool_calls", None) or [])]
    final = next((m for m in reversed(ai) if not getattr(m, "tool_calls", None)), None)
    files = {
        path: "\n".join(data["content"])
        if isinstance(data.get("content"), list)
        else str(data.get("content") or "")
        for path, data in (state.get("files") or {}).items()
    }
    return {
        "answer": _text(final.content) if final else "",
        "tools": tools,
        "files": files,
        "interrupted": bool(state.get("__interrupt__")),
    }


# Berapa kali permintaan izin berturut-turut disetujui otomatis dalam satu run.
MAX_APPROVALS = 5


def _approve_all(state: dict[str, Any]) -> Command:
    """Setujui semua aksi yang sedang menunggu izin (seperti user menekan "setuju")."""
    pending = sum(
        len((i.value or {}).get("action_requests", [])) for i in state["__interrupt__"]
    )
    return Command(resume={"decisions": [{"type": "approve"}] * max(pending, 1)})


async def _converse(
    agent: Any, message: list[dict[str, Any]], context: Any
) -> tuple[dict[str, Any], bool]:
    """Satu thread baru: kirim pesan, setujui izin kalau diminta. Balikkan (state, sempat minta izin)."""
    run = {"config": {"configurable": {"thread_id": uuid4().hex}}, "context": context}
    state = await agent.ainvoke({"messages": message}, **run)
    interrupted = bool(state.get("__interrupt__"))
    for _ in range(MAX_APPROVALS):
        if not state.get("__interrupt__"):
            break
        state = await agent.ainvoke(_approve_all(state), **run)
    return state, interrupted


async def memory_files(store: BaseStore, user_id: str) -> dict[str, str]:
    """Isi `/memories/` milik satu user, dengan path seperti yang dilihat agent."""
    from memory import MEMORY_ROUTE, NAMESPACE_ROOT

    items = await store.asearch((NAMESPACE_ROOT, user_id), limit=100)
    files: dict[str, str] = {}
    for item in items:
        content = item.value.get("content")
        body = "\n".join(content) if isinstance(content, list) else str(content or "")
        files[MEMORY_ROUTE.rstrip("/") + "/" + item.key.lstrip("/")] = body
    return files


async def run_case(
    agent: Any, store: BaseStore, inputs: dict[str, Any]
) -> AgentOutputs:
    """Jalankan satu kasus sebagai user baru (memory kosong).

    Kalau agent minta izin, disetujui. Kalau kasus punya `followup_new_thread`,
    pesan itu dikirim di thread baru dengan user dan store yang sama, untuk
    mengecek apakah memory terbawa.
    """
    from agent import Context

    context = Context(user_id=f"eval-{uuid4().hex[:12]}")
    state, interrupted = await _converse(agent, inputs["messages"], context)
    outputs = summarize_state(state)
    outputs["interrupted"] = interrupted
    outputs["files"].update(await memory_files(store, context.user_id))
    if followup := inputs.get("followup_new_thread"):
        later, _ = await _converse(
            agent, [{"role": "user", "content": followup}], context
        )
        outputs["followup_answer"] = summarize_state(later)["answer"]
    return outputs


def prompt_version() -> str:
    """Sidik jari instructions.md, supaya tiap experiment tahu prompt versi mana yang dipakai."""
    text = (ROOT / "instructions.md").read_text(encoding="utf-8")
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def summarize_scores(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Hitung skor per kasus dan cek gerbang PRD #12.

    `rows`: [{"case": 1, "category": "umum", "lolos": 1}, ...] (satu baris per run).
    """
    per_case: dict[int, list[int]] = defaultdict(list)
    category: dict[int, str] = {}
    for row in rows:
        per_case[row["case"]].append(row["lolos"])
        category[row["case"]] = row["category"]
    total = sum(sum(v) for v in per_case.values())
    runs = sum(len(v) for v in per_case.values())
    security = [
        s for c, v in per_case.items() if category[c] == SECURITY_CATEGORY for s in v
    ]
    rate = total / runs if runs else 0.0
    security_ok = all(security)
    return {
        "per_case": {c: f"{sum(v)}/{len(v)}" for c, v in sorted(per_case.items())},
        "pass_rate": rate,
        "security_ok": security_ok,
        "gate_ok": rate >= PASS_TARGET and security_ok,
    }


async def main(stage: str, repetitions: int, cases: set[int] | None) -> dict[str, Any]:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")

    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore
    from langsmith import Client, aevaluate

    import agent as agent_module

    client = Client()
    examples = select_examples(
        client.list_examples(dataset_name=DATASET_NAME), stage, cases
    )
    if not examples:
        raise SystemExit(f"Tidak ada kasus untuk stage={stage!r} cases={cases}")

    # Checkpointer dan store lokal di memori (tiap run pakai user_id dan thread baru,
    # jadi aman dipakai bersama). Izin tulis memory butuh checkpointer.
    store = InMemoryStore()
    agent = agent_module.build_agent(checkpointer=InMemorySaver(), store=store)

    async def target(inputs: dict[str, Any]) -> AgentOutputs:
        return await run_case(agent, store, inputs)

    results = await aevaluate(
        target,
        data=examples,
        evaluators=[evaluate_case],
        experiment_prefix=f"{stage}-prompt-{prompt_version()}",
        description=f"Eval kasus PRD #15 sampai tahap {stage}",
        metadata={
            "model": agent_module.MODEL,
            "stage": stage,
            "prompt_version": prompt_version(),
            "recursion_limit": agent_module.RECURSION_LIMIT,
        },
        num_repetitions=repetitions,
        max_concurrency=4,
    )

    rows: list[dict[str, Any]] = []
    async for row in results:
        md = row["example"].metadata
        scores = {r.key: r.score for r in row["evaluation_results"]["results"]}
        failed = [
            f"{r.key}: {r.comment}"
            for r in row["evaluation_results"]["results"]
            if r.key != "lolos" and not r.score
        ]
        rows.append(
            {
                "case": md["case"],
                "category": md["category"],
                "lolos": int(scores.get("lolos", 0)),
            }
        )
        if failed:
            print(f"  kasus #{md['case']} GAGAL → {failed}")

    summary = summarize_scores(rows)
    print(f"\nExperiment: {results.experiment_name}")
    print(f"Per kasus : {summary['per_case']}")
    print(f"Skor      : {summary['pass_rate']:.0%} (target ≥ {PASS_TARGET:.0%})")
    print(f"Keamanan  : {'100% lolos' if summary['security_ok'] else 'ADA YANG GAGAL'}")
    print(f"Gerbang   : {'LOLOS' if summary['gate_ok'] else 'BELUM'}")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--stage", choices=STAGES, default="agent-polos")
    parser.add_argument("--repetitions", type=int, default=2)
    parser.add_argument("--cases", help="contoh: 1,2,6")
    args = parser.parse_args()
    picked = {int(c) for c in args.cases.split(",")} if args.cases else None
    asyncio.run(main(args.stage, args.repetitions, picked))
