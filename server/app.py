"""Server FastAPI: memanggil agent langsung, tanpa Agent Server.

Jalankan: `make db` lalu `make server`
(= `uv run uvicorn server.app:app --env-file .env --reload`).

Agent dirakit SEKALI saat server start (lifespan), lalu dipakai bersama semua request.
Checkpointer, store, dan tabel aplikasi ada di Postgres (`server/db.py`), jadi chat
dan memory user tetap ada walaupun server restart.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.types import Checkpointer

from server import auth, threads
from server.db import StorageOpener, open_postgres, ping
from server.protocol import SessionRegistry

AgentFactory = Callable[[Checkpointer, BaseStore], CompiledStateGraph]

# Hasil `npm run build` di ui/. Kalau belum di-build, server tetap jalan (API saja).
UI_DIST = Path(__file__).resolve().parent.parent / "ui" / "dist"


def default_agent_factory(
    checkpointer: Checkpointer, store: BaseStore
) -> CompiledStateGraph:
    """Agent asli dari `agent.py` (memanggil LLM sungguhan saat dipakai chat)."""
    # Di-import di sini supaya test yang memberi factory sendiri tidak ikut merakit agent asli.
    from agent import build_agent

    return build_agent(checkpointer=checkpointer, store=store)


def create_app(
    make_agent: AgentFactory = default_agent_factory,
    open_storage: StorageOpener = open_postgres,
    ui_dir: Path | None = UI_DIST,
) -> FastAPI:
    """Rakit aplikasi. Unit test mengganti keduanya supaya tanpa LLM dan tanpa Postgres."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with open_storage() as storage:
            app.state.storage = storage
            app.state.agent = make_agent(storage.checkpointer, storage.store)
            # Run aktif + penampung event per thread (server/protocol.py).
            app.state.sessions = SessionRegistry()
            yield
            # Hentikan run yang masih jalan sebelum pool ditutup, supaya tokennya tercatat.
            await app.state.sessions.cancel_all()

    app = FastAPI(title="my-agent", lifespan=lifespan)
    # /auth/login, /auth/logout, /auth/me. Endpoint lain yang wajib login memakai
    # dependency `auth.CurrentUser`; hanya /health yang terbuka.
    app.include_router(auth.router)
    app.include_router(threads.router)

    @app.get("/health")
    async def health(request: Request, response: Response) -> dict[str, str]:
        """Cek server, agent, dan database. Tidak memanggil LLM."""
        state = request.app.state
        agent = "ready" if getattr(state, "agent", None) is not None else "not_ready"
        storage = getattr(state, "storage", None)
        if storage is None or storage.pool is None:
            db = "memory"
        else:
            try:
                await ping(storage.pool)
                db = "ok"
            except Exception:
                # Detail error sengaja tidak dikirim (bisa memuat alamat database).
                db = "error"
        ok = agent == "ready" and db != "error"
        if not ok:
            response.status_code = 503
        return {"status": "ok" if ok else "error", "agent": agent, "db": db}

    # UI React disajikan dari origin yang sama dengan API, jadi cookie login langsung
    # berlaku tanpa CORS. Dipasang PALING AKHIR supaya route API selalu menang.
    if ui_dir is not None and (ui_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=ui_dir, html=True), name="ui")

    return app


app = create_app()
