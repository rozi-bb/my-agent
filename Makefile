.PHONY: help install dev serve server test integration-tests lint format

help:
	@echo 'Targets:'
	@echo '  install             Install dependency runtime saja (uv)'
	@echo '  dev                 Install dependency + dev tools (uv)'
	@echo '  serve               Jalankan langgraph dev (server lokal + Studio)'
	@echo '  server              Jalankan server FastAPI (server/) di http://127.0.0.1:8000'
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

server:
	uv run uvicorn server.app:app --env-file .env --reload

test:
	uv run pytest -q

integration-tests:
	uv run pytest -q -m integration

lint:
	uv run ruff check .

format:
	uv run ruff format .
