"""Agent + database UI Chainlit, dibuat sekali saat server Chainlit start (`serve.py`).

Modul terpisah dari `app.py`: Chainlit memuat `app.py` lewat path file (tanpa nama modul
di `sys.modules`), jadi state bersama ditaruh di sini supaya `serve.py` dan `app.py`
melihat objek yang sama.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path

from langgraph.graph.state import CompiledStateGraph

from sandbox import WORKSPACES_DIR, DockerSandbox, sandbox_from_env
from server import db
from server.db import open_postgres

logger = logging.getLogger(__name__)


@dataclass
class Services:
    agent: CompiledStateGraph
    pool: db.Pool
    sandbox: DockerSandbox | None
    workspaces_dir: Path


_current: Services | None = None
_stack: AsyncExitStack | None = None


def get() -> Services:
    if _current is None:
        raise RuntimeError("Server Chainlit belum selesai start")
    return _current


async def start() -> Services:
    """Buka Postgres, siapkan sandbox (kalau ada), rakit agent."""
    global _current, _stack
    from agent import build_agent  # merakit agent asli; test memakai `use()`

    stack = AsyncExitStack()
    storage = await stack.enter_async_context(open_postgres())
    assert storage.pool is not None
    # Tanpa membersihkan container: `make server` mungkin sedang memakainya.
    sandbox = await asyncio.to_thread(sandbox_from_env, cleanup=False)
    agent = build_agent(
        checkpointer=storage.checkpointer, store=storage.store, sandbox=sandbox
    )
    _stack = stack
    _current = Services(agent, storage.pool, sandbox, WORKSPACES_DIR)
    logger.info("Chainlit siap (sandbox: %s)", "nyala" if sandbox else "mati")
    return _current


async def stop() -> None:
    global _current, _stack
    if _stack is not None:
        await _stack.aclose()
    _current = _stack = None


def use(services: Services | None) -> None:
    """Pasang services buatan sendiri (unit test)."""
    global _current
    _current = services
