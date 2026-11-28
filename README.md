# my-agent

Asisten AI serba bisa ala Claude Code, dibangun dengan [Deep Agents](https://docs.langchain.com/oss/python/deepagents/overview) (`create_deep_agent`).

Dibuat dari template `deep-agent-python` (`langgraph new`), lalu dirapikan ke struktur ala Managed Agents: `agent.py` dan `instructions.md` ada di root.

## Mulai

```bash
uv sync
cp .env.example .env   # lalu isi DEEPSEEK_API_KEY dan LANGSMITH_API_KEY
uv run langgraph dev   # server lokal + Studio di browser
```

## Perintah

| Perintah | Fungsi |
|---|---|
| `make serve` | `langgraph dev` |
| `make test` | unit test, tanpa panggil API |
| `make integration-tests` | test ke LLM asli (pakai token) |
| `make lint` / `make format` | Ruff |

## Dokumen

| File | Isi |
|---|---|
| `AGENTS.md` | aturan kerja untuk AI coding |
| `docs/prd.md` | apa dan kenapa |
| `docs/architecture.md` | bagaimana |
| `docs/roadmap.md` | urutan task dan progres |
