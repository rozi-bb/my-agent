"""Server FastAPI: memanggil agent langsung, tanpa Agent Server.

Jalankan: `make server` (sama dengan `uv run uvicorn server.app:app --env-file .env --reload`).

Agent dirakit SEKALI saat server start (lifespan), lalu dipakai bersama semua request.
Checkpointer dan store sementara disimpan di memori, jadi hilang saat server restart.
Milestone 10 (Langkah 11) menggantinya dengan Postgres.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore
from langgraph.types import Checkpointer

AgentFactory = Callable[[Checkpointer, BaseStore], CompiledStateGraph]


def default_agent_factory(
    checkpointer: Checkpointer, store: BaseStore
) -> CompiledStateGraph:
    """Agent asli dari `agent.py` (memanggil LLM sungguhan saat dipakai chat)."""
    # Di-import di sini supaya test yang memberi factory sendiri tidak ikut merakit agent asli.
    from agent import build_agent

    return build_agent(checkpointer=checkpointer, store=store)


def create_app(make_agent: AgentFactory = default_agent_factory) -> FastAPI:
    """Rakit aplikasi. Test mengganti `make_agent` supaya tidak butuh LLM."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.agent = make_agent(InMemorySaver(), InMemoryStore())
        yield

    app = FastAPI(title="my-agent", lifespan=lifespan)

    @app.get("/health")
    async def health(request: Request) -> dict[str, str]:
        """Cek server hidup dan agent sudah dirakit. Tidak memanggil LLM."""
        ready = getattr(request.app.state, "agent", None) is not None
        return {"status": "ok", "agent": "ready" if ready else "not_ready"}

    return app


app = create_app()
