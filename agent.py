"""Agent utama: asisten serba bisa ala Claude Code, dibangun dengan Deep Agents.

`langgraph dev` memuat objek `agent` dari file ini (lihat langgraph.json).
Fitur ditambah bertahap sesuai docs/roadmap.md: memory, tools, skills,
subagent, guardrails, lalu human-in-the-loop.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from deepagents import create_deep_agent
from deepagents.backends.protocol import SandboxBackendProtocol
from langchain.agents.middleware import (
    ModelCallLimitMiddleware,
    TodoListMiddleware,
    ToolCallLimitMiddleware,
)
from langchain_core.language_models import BaseChatModel
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.types import Checkpointer

from memory import (
    FILE_PERMISSIONS,
    PROFILE_PATH,
    SANDBOX_FILE_PERMISSIONS,
    SKILLS_ROUTE,
    build_backend,
)
from today import TodayMiddleware
from tools.fetch_url import fetch_url
from tools.web_search import web_search

HERE = Path(__file__).resolve().parent

# Model bisa diganti lewat .env tanpa mengubah kode (format "provider:nama-model").
MODEL = os.getenv("AGENT_MODEL", "deepseek:deepseek-v4-pro")

# System prompt ada di instructions.md supaya gampang diedit (PRD #6, #10, #11).
# Deep Agents menambahkan prompt bawaannya (to-do, file, subagent) di belakang teks ini.
SYSTEM_PROMPT = (HERE / "instructions.md").read_text(encoding="utf-8")

# Rem darurat: batas total langkah graph per run (bawaan create_deep_agent 9999).
# Kalau lewat, run berhenti dengan GraphRecursionError. Ini hanya untuk agent yang rusak/muter;
# batas halus 30 panggilan model (PRD #13) nanti lewat ModelCallLimitMiddleware (Milestone 7).
# Diukur pakai model palsu: 30 panggilan model butuh ±92 langkah sekarang dan ±214 langkah
# setelah semua middleware pembatas Milestone 7 terpasang. 300 sengaja dibuat longgar
# supaya batas halus selalu kena duluan.
RECURSION_LIMIT = 300

# Batas per run (PRD #13). Lewat batas, tool-nya ditolak dengan pesan dan agent lanjut
# menjawab dengan bahan yang sudah ada (exit_behavior bawaan "continue").
WEB_SEARCH_LIMIT = 10
# Subagent (`task`) maks 3 per run. Tetap perlu walaupun Milestone 6 dilewati,
# karena subagent bawaan `general-purpose` selalu ada.
TASK_LIMIT = 3
# Lewat 30 panggilan model, run diakhiri dengan rapi (bukan error) sebelum kena rem darurat.
MODEL_CALL_LIMIT = 30

TOOLS = [web_search, fetch_url]


@dataclass(frozen=True)
class Context:
    """Data per run yang tidak ikut ke prompt model (beda dengan isi chat).

    Diisi pemanggil agent: nanti oleh FastAPI dari user yang login, sekarang dari
    Studio (`langgraph dev`) atau test. Dipakai memory untuk memisahkan catatan
    tiap user (lihat docs/architecture.md bagian Context).
    """

    user_id: str


def build_agent(
    model: str | BaseChatModel = MODEL,
    checkpointer: Checkpointer | None = None,
    store: BaseStore | None = None,
    sandbox: SandboxBackendProtocol | None = None,
) -> CompiledStateGraph:
    """Rakit agent.

    `langgraph dev` dan server LangGraph menyediakan checkpointer dan store sendiri,
    jadi objek `agent` di bawah dibuat tanpa keduanya. Eval dan test yang memanggil
    agent langsung mengisi keduanya, karena izin tulis memory (interrupt) butuh
    checkpointer dan `/memories/` butuh store. Unit test mengganti `model` dengan
    model palsu supaya tidak memanggil API.

    `sandbox` (diisi server, lihat `sandbox/`) memunculkan tool `execute`; tiap
    perintah menunggu persetujuan user. Tanpa sandbox, agent tidak bisa menjalankan
    perintah apa pun.
    """
    return create_deep_agent(
        model=model,
        tools=TOOLS,
        system_prompt=SYSTEM_PROMPT,
        # To-do list (`write_todos`) tidak lagi otomatis ada sejak deepagents 0.7.x terbaru
        # (di 0.7.0 masih bawaan), jadi dipasang manual. Ini inti cara kerja ala Claude Code.
        middleware=[
            TodoListMiddleware(),
            # Tanggal hari ini, supaya "musim ini"/"terbaru" tidak dijawab pakai tahun lama.
            TodayMiddleware(),
            ToolCallLimitMiddleware(tool_name="web_search", run_limit=WEB_SEARCH_LIMIT),
            ToolCallLimitMiddleware(tool_name="task", run_limit=TASK_LIMIT),
            ModelCallLimitMiddleware(run_limit=MODEL_CALL_LIMIT, exit_behavior="end"),
        ],
        context_schema=Context,
        # Workspace per thread, `/memories/` per user di store (lihat memory.py).
        backend=build_backend(sandbox),
        # Dimuat ke system prompt di awal tiap thread; dilewati kalau belum ada.
        memory=[PROFILE_PATH],
        # Skill: daftar nama + deskripsi masuk prompt; isi lengkap dibaca saat cocok.
        skills=[SKILLS_ROUTE],
        # `/skills/**` hanya-baca; tulis/edit `/memories/**` menunggu persetujuan user.
        # Subagent `general-purpose` mewarisi aturan ini.
        # Dengan sandbox, aturan dibatasi ke route (lihat memory.py).
        permissions=SANDBOX_FILE_PERMISSIONS if sandbox else FILE_PERMISSIONS,
        # Menjalankan perintah = efek nyata, jadi selalu minta izin (setuju/tolak).
        interrupt_on={"execute": True} if sandbox else None,
        checkpointer=checkpointer,
        store=store,
        name="my-agent",
    ).with_config({"recursion_limit": RECURSION_LIMIT})


agent = build_agent()
