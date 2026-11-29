# AGENTS.md

## Project
Asisten serba bisa ala Claude Code, dibangun dengan Deep Agents (`create_deep_agent`), Python 3.11+.
Konteks: `docs/prd.md` · Desain: `docs/architecture.md` · Task: `docs/roadmap.md`

## Commands
- Install:   `uv sync`
- Dev:       `uv run langgraph dev`
- Database:  `make db` (Postgres lokal di port 5442, lewat docker compose)
- Server:    `make server` (FastAPI `server/`, cek `curl localhost:8100/health`)
- Test:      `uv run pytest -q` (unit saja, tanpa panggil API)
- Integrasi: `uv run pytest -q -m integration` (panggil API asli, pakai token)
- Tes DB:    `make test-db` (butuh `make db`, tanpa LLM)
- Lint:      `uv run ruff check .` · Format: `uv run ruff format .`
- Dataset eval: `uv run python -m evals.dataset` (upload/sinkron kasus PRD #15 ke LangSmith)
- Eval:      `uv run python -m evals.run_eval [--stage tools] [--repetitions 1] [--cases 1,2]` (panggil API asli, pakai token)

## Struktur
Agent `agent.py` · Prompt `instructions.md` · Skills `skills/`
Subagent `subagents.py` · Tools `tools/` · Memory `memory.py`
Backend `server/` · UI `ui/` · Eval `evals/` · Test `tests/`
Folder yang belum ada dibuat saat task-nya muncul di roadmap.

## Rules
- Selalu pakai type hints.
- Tiap tool, subagent, atau middleware baru wajib ada unit test.
- Test yang panggil API asli wajib `@pytest.mark.integration`.
- Assert ke STRUKTUR respons (tool yang dipanggil, isi state, file yang ditulis), bukan string persis.
- Jangan pakai API yang diawali `_` (internal LangChain / deepagents).
- Jangan tambah dependency / ubah langgraph.json tanpa bilang.
- JANGAN PERNAH tulis nilai API key di file mana pun. Key hanya dibaca dari env (`.env`).
- System prompt agent ada di `instructions.md`. File ini khusus untuk AI coding, bukan untuk agent.
- `FilesystemBackend` / `LocalShellBackend` hanya untuk development lokal, selalu `virtual_mode=True`. Jangan pernah dipakai di server.
- Memory jangka panjang wajib namespace per `user_id`. Tanpa `user_id` → error, bukan fallback ke namespace bersama.
- Tool yang punya efek ke luar (menjalankan perintah, mengirim, menghapus) wajib lewat `interrupt_on`.
- Jangan buat `channels/`, `schedules/`, `sandbox/`, `middleware/` sebelum ada task-nya di roadmap.

## Catatan teknis
- deepagents yang dipakai versi 0.7.x terbaru: `write_todos` tidak bawaan lagi, dipasang lewat `TodoListMiddleware` di `agent.py`.
- Default `recursion_limit` dari `create_deep_agent` adalah 9999. Batas per run kita set sendiri (lihat PRD #13).
- Agent dirakit lewat `build_agent(model, checkpointer, store)` di `agent.py`. Memanggil agent langsung (test, eval, skrip) wajib kasih checkpointer + store dan `context=Context(user_id=...)`; `langgraph dev` menyediakan checkpointer + store sendiri.
- Unit test yang menjalankan agent pakai model palsu di `tests/unit_tests/fakes.py`. Tracing dimatikan untuk unit test (`tests/unit_tests/conftest.py`) dan tes DB; tracing yang nyala ikut memanggil model palsu dan menghabiskan naskahnya.
- Server memakai `server/db.py`: satu pool Postgres untuk checkpointer, store, dan tabel `users`/`threads`. Tanpa `DATABASE_URL` server menolak start (tidak ada fallback ke RAM).
- Login: `server/auth.py`. Endpoint baru yang butuh user wajib pakai dependency `auth.CurrentUser`; `user.id` (uuid dari tabel `users`) yang dikirim ke agent sebagai `Context.user_id`. Akun dibuat lewat `uv run python -m server.admin set-password EMAIL`.
- Chat: `server/chat.py` (endpoint + run aktif) dan `server/stream.py` (stream agent → event SSE + hitung token). Run aktif disimpan di memori proses, jadi uvicorn wajib 1 worker. Tes endpoint chat pakai `DelegatingModel` di `tests/integration_tests/test_chat_api.py` karena agent server dirakit sekali saat start.
- `execute` hanya muncul ke model kalau backend-nya sandbox. Backend default (StateBackend) tidak bisa menjalankan perintah.

## Workflow
- Kerjakan SATU task belum-tercentang dari roadmap.md per sesi.
- Sebelum koding fitur baru: JELASKAN DULU, tunggu aku bilang paham.
- Setelah selesai: centang task, jalankan test, lapor apa adanya,
  lalu BERHENTI DAN TUNGGU AKU.
