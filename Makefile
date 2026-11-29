.PHONY: help install dev serve server db sandbox sandbox-clean test-sandbox ui ui-dev test test-db integration-tests lint format

help:
	@echo 'Targets:'
	@echo '  install             Install dependency runtime saja (uv)'
	@echo '  dev                 Install dependency + dev tools (uv)'
	@echo '  serve               Jalankan langgraph dev (server lokal + Studio)'
	@echo '  server              Jalankan server FastAPI (server/) di http://127.0.0.1:8100'
	@echo '  db                  Nyalakan Postgres lokal (docker compose)'
	@echo '  sandbox             Build image sandbox untuk tool execute (Docker)'
	@echo '  sandbox-clean       Hapus semua container sandbox (file di data/sandboxes tetap)'
	@echo '  test-sandbox        Tes sandbox dengan Docker asli (tanpa LLM)'
	@echo '  ui                  Build UI React (ui/dist), lalu disajikan oleh `make server`'
	@echo '  ui-dev              UI mode dev di http://localhost:5173 (butuh `make server`)'
	@echo '  test-db             Tes yang butuh Postgres lokal (tanpa LLM)'
	@echo '  test                Unit test (tanpa panggil API)'
	@echo '  integration-tests   Test yang panggil API asli (butuh key, pakai token)'
	@echo '  lint                Cek kode dengan Ruff'
	@echo '  format              Format kode dengan Ruff'

install:
	uv sync --no-dev

dev:
	uv sync

serve:
	uv run langgraph dev

# `data/` (isi /workspace sandbox) tidak dipantau: file .py tulisan agent jangan
# sampai me-restart server di tengah run.
server:
	mkdir -p data/sandboxes
	uv run uvicorn server.app:app --env-file .env --reload --reload-exclude data --port 8100

db:
	docker compose up -d --wait

sandbox:
	docker build -t my-agent-sandbox:1 sandbox/

sandbox-clean:
	docker ps -aq --filter label=my-agent.sandbox=1 | xargs -r docker rm -f

test-sandbox:
	uv run pytest -q -m sandbox

ui:
	cd ui && npm ci && npm run build

ui-dev:
	cd ui && npm run dev

test:
	uv run pytest -q

test-db:
	uv run pytest -q -m db

integration-tests:
	uv run pytest -q -m integration

lint:
	uv run ruff check .

format:
	uv run ruff format .
