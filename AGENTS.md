# AGENTS.md

## Project
Asisten serba bisa ala Claude Code, dibangun dengan Deep Agents (`create_deep_agent`), Python 3.11+.
Konteks: `docs/prd.md` · Desain: `docs/architecture.md` · Task: `docs/roadmap.md`

## Commands
- Install:   `uv sync`
- Dev:       `uv run langgraph dev`
- Database:  `make db` (Postgres lokal di port 5442, lewat docker compose)
- Server:    `make server` (FastAPI `server/`, cek `curl localhost:8100/health`)
- UI:        `make ui` (build `ui/dist`, lalu buka http://localhost:8100) · dev: `make ui-dev` (http://localhost:5173, proxy ke 8100)
- Cek UI:    `cd ui && npm run typecheck`
- UI Chainlit (pembanding, M14): `make chainlit` (http://localhost:8200/chat, butuh `make db`) · tes: `make test-chainlit`
- Test:      `uv run pytest -q` (unit saja, tanpa panggil API)
- Integrasi: `uv run pytest -q -m integration` (panggil API asli, pakai token)
- Tes DB:    `make test-db` (butuh `make db`, tanpa LLM)
- Sandbox:   `make sandbox` (build image Docker untuk `execute`) · tes: `make test-sandbox` (Docker asli, tanpa LLM)
- Lint:      `uv run ruff check .` · Format: `uv run ruff format .`
- Dataset eval: `uv run python -m evals.dataset` (upload/sinkron kasus PRD #15 ke LangSmith)
- Eval:      `uv run python -m evals.run_eval [--stage tools] [--repetitions 1] [--cases 1,2]` (panggil API asli, pakai token)

## Struktur
Agent `agent.py` · Prompt `instructions.md` · Skills `skills/`
Subagent `subagents.py` · Tools `tools/` · Memory `memory.py`
Backend `server/` · UI `ui/` · UI pembanding `ui_chainlit/` · Sandbox `sandbox/` · Eval `evals/` · Test `tests/`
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
- Chat: server bicara Agent Streaming Protocol v2 supaya `useStream` (`@langchain/react`) bisa dipakai apa adanya. `server/protocol.py` = `astream_events(version="v3")` → event protokol + hitung token + penampung event per thread (`ThreadSession`). `server/threads.py` = endpoint `/threads/...` (commands, stream/events, state, cancel, files). Sesi + run aktif disimpan di memori proses, jadi uvicorn wajib 1 worker.
- Tes endpoint chat (`tests/integration_tests/test_threads_api.py`) menjalankan uvicorn asli di port acak, karena `httpx.ASGITransport` menahan seluruh respons SSE sampai selesai. Model pakai `DelegatingModel` karena agent server dirakit sekali saat start.
- Cek dengan SDK `useStream` asli (Node, tanpa browser): `cd ui && API_URL=... CHECK_EMAIL=... CHECK_PASSWORD=... npm run check:protocol` (`CHECK_MODE=fake` untuk server tes bermodel palsu).
- UI: `ui/` React + Vite + `useStream`. Alamat thread pakai hash (`#/t/<id>`) supaya tidak bentrok dengan path API. FastAPI menyajikan `ui/dist` di `/` (dipasang paling akhir, route API menang). Markdown via `react-markdown` tanpa HTML mentah.
- Tampilan UI: Tailwind v4 + shadcn/ui (style `radix-nova`). Komponen shadcn disalin ke `ui/src/components/ui/` (tambah lewat `cd ui && npx shadcn@latest add <nama>`), import pakai alias `@/`. Mode gelap = class `.dark` di `<html>`, ikut sistem (`main.tsx`). Style markdown di `ui/src/index.css` (`.markdown`).
- `execute` hanya muncul ke model kalau backend default-nya sandbox. Server memasang `DockerSandbox` (`sandbox/`, container per thread, `/workspace` = `data/sandboxes/<thread_id>/`) kalau Docker + image siap; `langgraph dev`, eval, dan unit test tanpa sandbox (StateBackend). Dengan sandbox, aturan izin file wajib dibatasi ke route (`memory.SANDBOX_FILE_PERMISSIONS`), karena deepagents menolak aturan yang berlaku ke backend yang bisa `execute`.
- UI Chainlit (`ui_chainlit/`) memanggil `build_agent` langsung, tidak lewat `/threads/...`. Logika run (stream, izin, stop, timeout, token, file) ada di `ui_chainlit/runner.py` tanpa import `chainlit`, jadi dites di venv utama; tampilan di `ui_chainlit/app.py`.
- Riwayat Chainlit = data layer sendiri (`ui_chainlit/data_layer.py`): daftar dari tabel `threads`, isi dari checkpoint (`history.py`), id sesi Chainlit = id thread LangGraph. Chainlit tidak menyimpan pesan sendiri. Data layer ini WAJIB terpasang: tanpanya Chainlit memakai env `DATABASE_URL` untuk data layer resminya (butuh `asyncpg`, membuat tabel sendiri).
- `tests/` paket biasa (ada `__init__.py`) karena `literalai` (dependency Chainlit) memasang paket bernama `tests` di venv Chainlit.
- `chainlit` bentrok dengan dependency `dev` (mcp<2 vs langgraph-api butuh mcp>=2.3), jadi dipasang di venv sendiri `.venv-chainlit` (grup `chainlit`, `[tool.uv] conflicts`). Jangan `uv sync --group chainlit` di `.venv` utama. Tes Chainlit ditandai `@pytest.mark.chainlit` dan dilewati venv utama.
- Chainlit TIDAK dijalankan dengan `chainlit run`: CLI itu memasang `nest_asyncio` yang merusak `asyncio.timeout` di Python 3.14. `ui_chainlit/serve.py` = FastAPI + `mount_chainlit` di `/chat`, dijalankan uvicorn. Config Chainlit di `ui_chainlit/.chainlit/config.toml` (`CHAINLIT_APP_ROOT=ui_chainlit`).
- `make server` tidak memantau `data/` (`--reload-exclude data`), supaya file `.py` tulisan agent tidak me-restart server di tengah run.

## Workflow
- Kerjakan SATU task belum-tercentang dari roadmap.md per sesi.
- Sebelum koding fitur baru: JELASKAN DULU, tunggu aku bilang paham.
- Setelah selesai: centang task, jalankan test, lapor apa adanya,
  lalu BERHENTI DAN TUNGGU AKU.
