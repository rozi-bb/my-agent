"""Server FastAPI: memanggil agent langsung, tanpa Agent Server.

Jalankan: `make db` lalu `make server`
(= `uv run uvicorn server.app:app --env-file .env --reload`).

Agent dirakit SEKALI saat server start (lifespan), lalu dipakai bersama semua request.
Checkpointer, store, dan tabel aplikasi ada di Postgres (`server/db.py`), jadi chat
dan memory user tetap ada walaupun server restart.

Kalau Docker jalan dan image sandbox sudah di-build (`make sandbox`), agent dapat tool
`execute` (container per thread, `sandbox/`). Kalau tidak, server tetap jalan tanpa itu.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.types import Checkpointer

from sandbox import WORKSPACES_DIR, DockerSandbox, sandbox_from_env
from server import auth, threads
from server.db import StorageOpener, open_postgres, ping
from server.protocol import SessionRegistry

AgentFactory = Callable[[Checkpointer, BaseStore], CompiledStateGraph]
SandboxOpener = Callable[[], DockerSandbox | None]

# Hasil `npm run build` di ui/. Kalau belum di-build, server tetap jalan (API saja).
UI_DIST = Path(__file__).resolve().parent.parent / "ui" / "dist"


def default_agent_factory(
    checkpointer: Checkpointer,
    store: BaseStore,
    sandbox: DockerSandbox | None = None,
) -> CompiledStateGraph:
    """Agent asli dari `agent.py` (memanggil LLM sungguhan saat dipakai chat)."""
    # Di-import di sini supaya test yang memberi factory sendiri tidak ikut merakit agent asli.
    from agent import build_agent

    return build_agent(checkpointer=checkpointer, store=store, sandbox=sandbox)


def create_app(
    make_agent: AgentFactory | None = None,
    open_storage: StorageOpener = open_postgres,
    ui_dir: Path | None = UI_DIST,
    open_sandbox: SandboxOpener = sandbox_from_env,
    workspaces_dir: Path = WORKSPACES_DIR,
) -> FastAPI:
    """Rakit aplikasi. Unit test mengganti keduanya supaya tanpa LLM dan tanpa Postgres.

    Tanpa `make_agent`, agent asli dirakit, dengan sandbox kalau `open_sandbox` siap.
    Test yang memberi `make_agent` sendiri tidak pernah menyalakan sandbox.
    `workspaces_dir`: folder `/workspace` per thread, untuk daftar + download file.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with open_storage() as storage:
            app.state.storage = storage
            app.state.workspaces_dir = workspaces_dir
            sandbox = None
            if make_agent is None:
                sandbox = await asyncio.to_thread(open_sandbox)
                app.state.agent = default_agent_factory(
                    storage.checkpointer, storage.store, sandbox
                )
            else:
                app.state.agent = make_agent(storage.checkpointer, storage.store)
            app.state.sandbox = sandbox
            # Run aktif + penampung event per thread (server/protocol.py).
            app.state.sessions = SessionRegistry()
            yield
            # Hentikan run yang masih jalan sebelum pool ditutup, supaya tokennya tercatat.
            await app.state.sessions.cancel_all()
            # Container dihapus; isi /workspace tetap di data/sandboxes/.
            if sandbox is not None:
                await asyncio.to_thread(sandbox.remove_all)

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
