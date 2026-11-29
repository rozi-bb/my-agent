"""Penyimpanan server: checkpointer, store, dan tabel aplikasi di satu Postgres.

Satu connection pool dipakai bersama oleh:
- `AsyncPostgresSaver`: state per thread (isi chat, to-do, file workspace, izin yang menunggu).
- `AsyncPostgresStore`: memory jangka panjang per user (`/memories/`).
- tabel aplikasi kita: `users` dan `threads` (docs/architecture.md bagian 7.2).

`open_memory()` hanya untuk unit test: semuanya di RAM, hilang saat server berhenti.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore
from langgraph.store.postgres.aio import AsyncPostgresStore
from langgraph.types import Checkpointer
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

Pool = AsyncConnectionPool[AsyncConnection[DictRow]]

# Cukup untuk beberapa teman yang chat bersamaan. Naikkan kalau request mulai antre.
POOL_MAX_SIZE = 10

# Tabel milik kita. Tabel checkpoint dan store dibuat oleh `setup()` masing-masing.
# Satu perintah per string: psycopg menolak beberapa perintah dalam satu execute.
APP_TABLES_SQL = (
    """
    CREATE TABLE IF NOT EXISTS users (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        email text NOT NULL UNIQUE,
        created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS threads (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        title text NOT NULL DEFAULT '',
        created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS threads_user_id_created_at
        ON threads (user_id, created_at DESC)
    """,
)


class MissingDatabaseUrlError(RuntimeError):
    """Server tidak boleh diam-diam jalan tanpa database (data user bisa hilang)."""


@dataclass(frozen=True)
class Storage:
    checkpointer: Checkpointer
    store: BaseStore
    # None berarti penyimpanan di RAM (unit test): tidak ada tabel aplikasi.
    pool: Pool | None = None


StorageOpener = Callable[[], AbstractAsyncContextManager[Storage]]


@asynccontextmanager
async def open_postgres(url: str | None = None) -> AsyncIterator[Storage]:
    """Buka pool ke Postgres, siapkan semua tabel, tutup lagi saat server berhenti."""
    url = url or os.getenv("DATABASE_URL")
    if not url:
        msg = "DATABASE_URL belum diisi. Lihat .env.example, lalu nyalakan Postgres: make db"
        raise MissingDatabaseUrlError(msg)
    async with AsyncConnectionPool(
        url,
        min_size=1,
        max_size=POOL_MAX_SIZE,
        # Setelan yang diwajibkan checkpointer + store Postgres dari LangGraph.
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        # Cek koneksi tiap kali diambil, supaya koneksi yang putus (misal Postgres
        # restart) diganti baru, bukan dipakai lalu gagal.
        check=AsyncConnectionPool.check_connection,
        open=False,
    ) as pool:
        checkpointer = AsyncPostgresSaver(pool)
        store = AsyncPostgresStore(pool)
        # Aman dipanggil tiap start: hanya membuat/menaikkan versi tabel yang perlu.
        await checkpointer.setup()
        await store.setup()
        await setup_app_tables(pool)
        yield Storage(checkpointer=checkpointer, store=store, pool=pool)


@asynccontextmanager
async def open_memory() -> AsyncIterator[Storage]:
    """Penyimpanan di RAM, khusus unit test."""
    yield Storage(checkpointer=InMemorySaver(), store=InMemoryStore())


async def setup_app_tables(pool: Pool) -> None:
    async with pool.connection() as conn, conn.transaction():
        for statement in APP_TABLES_SQL:
            await conn.execute(statement)


async def ping(pool: Pool) -> None:
    """Lempar error kalau database tidak bisa dihubungi."""
    async with pool.connection() as conn:
        await conn.execute("SELECT 1")


# --- tabel aplikasi -----------------------------------------------------------------


async def get_or_create_user(pool: Pool, email: str) -> str:
    """`id` user untuk email ini (dibuat kalau belum ada). Email tidak peka huruf besar."""
    email = email.strip().lower()
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            INSERT INTO users (email) VALUES (%s)
            ON CONFLICT (email) DO UPDATE SET email = EXCLUDED.email
            RETURNING id
            """,
            (email,),
        )
        row = await cur.fetchone()
    assert row is not None
    return str(row["id"])


async def create_thread(pool: Pool, user_id: str, title: str = "") -> str:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO threads (user_id, title) VALUES (%s, %s) RETURNING id",
            (user_id, title),
        )
        row = await cur.fetchone()
    assert row is not None
    return str(row["id"])


async def thread_owner(pool: Pool, thread_id: str) -> str | None:
    """`user_id` pemilik thread, atau None kalau thread tidak ada."""
    try:
        uuid.UUID(thread_id)
    except ValueError:
        return None
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT user_id FROM threads WHERE id = %s", (thread_id,)
        )
        row = await cur.fetchone()
    return None if row is None else str(row["user_id"])
