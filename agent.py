"""Agent utama: asisten serba bisa ala Claude Code, dibangun dengan Deep Agents.

`langgraph dev` memuat objek `agent` dari file ini (lihat langgraph.json).
Fitur ditambah bertahap sesuai docs/roadmap.md: memory, tools, skills,
subagent, guardrails, lalu human-in-the-loop.
"""

from __future__ import annotations

import os
from pathlib import Path

from deepagents import create_deep_agent
from langchain.agents.middleware import TodoListMiddleware

HERE = Path(__file__).resolve().parent

# Model bisa diganti lewat .env tanpa mengubah kode (format "provider:nama-model").
MODEL = os.getenv("AGENT_MODEL", "deepseek:deepseek-v4-pro")

# System prompt ada di instructions.md supaya gampang diedit (PRD #6, #10, #11).
# Deep Agents menambahkan prompt bawaannya (to-do, file, subagent) di belakang teks ini.
SYSTEM_PROMPT = (HERE / "instructions.md").read_text(encoding="utf-8")

agent = create_deep_agent(
    model=MODEL,
    system_prompt=SYSTEM_PROMPT,
    # To-do list (`write_todos`) tidak lagi otomatis ada sejak deepagents 0.7.x terbaru
    # (di 0.7.0 masih bawaan), jadi dipasang manual. Ini inti cara kerja ala Claude Code.
    middleware=[TodoListMiddleware()],
    name="my-agent",
)
