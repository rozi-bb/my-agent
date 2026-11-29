"""Penyimpanan server: checkpointer, store, dan tabel aplikasi di satu Postgres.

Satu connection pool dipakai bersama oleh:
- `AsyncPostgresSaver`: state per thread (isi chat, to-do, file workspace, izin yang menunggu).
- `AsyncPostgresStore`: memory jangka panjang per user (`/memories/`).
- tabel aplikasi kita: `users` dan `threads` (docs/architecture.md bagian 7.2).

`open_memory()` hanya untuk unit test: semuanya di RAM, hilang saat server berhenti.
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime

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
    # Milestone 11 (login). Hash scrypt, bukan password asli (lihat server/auth.py).
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS password_hash text",
    # Sesi login. Yang disimpan hash token-nya; token asli hanya ada di cookie user,
    # jadi isi tabel ini bocor pun tidak bisa dipakai untuk login.
    """
    CREATE TABLE IF NOT EXISTS sessions (
        token_hash text PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        created_at timestamptz NOT NULL DEFAULT now(),
        expires_at timestamptz NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS sessions_user_id ON sessions (user_id)",
    # Milestone 12 (chat). Satu baris per model per run; token subagent ikut dihitung.
    # Biaya (rupiah/dolar) dihitung belakangan dari token + harga model (Langkah 14/25).
    """
    CREATE TABLE IF NOT EXISTS usage_events (
        id bigserial PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        thread_id uuid NOT NULL REFERENCES threads (id) ON DELETE CASCADE,
        run_id uuid NOT NULL,
        model text NOT NULL,
        status text NOT NULL,
        input_tokens integer NOT NULL,
        output_tokens integer NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS usage_events_user_id_created_at
        ON usage_events (user_id, created_at)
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
    email = normalize_email(email)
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


async def ensure_thread(
    pool: Pool, thread_id: str, user_id: str, title: str = ""
) -> str | None:
    """Buat thread dengan id dari browser kalau belum ada. Hasil: `user_id` pemiliknya.

    `useStream` membuat id thread sendiri (uuid acak) sebelum pesan pertama dikirim.
    Kalau id itu sudah dipakai user lain, pemilik lama tetap (tidak ditimpa); pemanggil
    wajib membandingkan hasilnya dengan user yang login. None kalau id bukan uuid.
    """
    try:
        uuid.UUID(thread_id)
    except ValueError:
        return None
    async with pool.connection() as conn:
        await conn.execute(
            """
            INSERT INTO threads (id, user_id, title) VALUES (%s, %s, %s)
            ON CONFLICT (id) DO NOTHING
            """,
            (thread_id, user_id, title),
        )
    return await thread_owner(pool, thread_id)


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


@dataclass(frozen=True)
class User:
    id: str
    email: str


@dataclass(frozen=True)
class UserLogin:
    user: User
    password_hash: str | None


def normalize_email(email: str) -> str:
    return email.strip().lower()


async def set_password_hash(pool: Pool, email: str, password_hash: str) -> User:
    """Simpan hash password (user dibuat kalau belum ada)."""
    email = normalize_email(email)
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            INSERT INTO users (email, password_hash) VALUES (%s, %s)
            ON CONFLICT (email) DO UPDATE SET password_hash = EXCLUDED.password_hash
            RETURNING id, email
            """,
            (email, password_hash),
        )
        row = await cur.fetchone()
    assert row is not None
    return User(id=str(row["id"]), email=row["email"])


async def get_user_login(pool: Pool, email: str) -> UserLogin | None:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT id, email, password_hash FROM users WHERE email = %s",
            (normalize_email(email),),
        )
        row = await cur.fetchone()
    if row is None:
        return None
    user = User(id=str(row["id"]), email=row["email"])
    return UserLogin(user=user, password_hash=row["password_hash"])


async def create_session(
    pool: Pool, user_id: str, token_hash: str, expires_at: datetime
) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (%s, %s, %s)",
            (token_hash, user_id, expires_at),
        )


async def session_user(pool: Pool, token_hash: str) -> User | None:
    """User pemilik sesi yang masih berlaku, atau None."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            SELECT u.id, u.email FROM sessions s JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = %s AND s.expires_at > now()
            """,
            (token_hash,),
        )
        row = await cur.fetchone()
    return None if row is None else User(id=str(row["id"]), email=row["email"])


async def delete_session(pool: Pool, token_hash: str) -> None:
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM sessions WHERE token_hash = %s", (token_hash,))


async def delete_user_sessions(pool: Pool, user_id: str) -> None:
    """Keluarkan user dari semua perangkat (misal setelah password diganti)."""
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,))


@dataclass(frozen=True)
class ThreadInfo:
    id: str
    title: str
    created_at: datetime


async def list_threads(pool: Pool, user_id: str, limit: int = 50) -> list[ThreadInfo]:
    """Thread milik user ini saja, terbaru dulu."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            SELECT id, title, created_at FROM threads
            WHERE user_id = %s ORDER BY created_at DESC LIMIT %s
            """,
            (user_id, limit),
        )
        rows = await cur.fetchall()
    return [ThreadInfo(str(r["id"]), r["title"], r["created_at"]) for r in rows]


async def list_threads_page(
    pool: Pool,
    user_id: str,
    limit: int,
    after: str | None = None,
    search: str | None = None,
) -> list[ThreadInfo]:
    """Seperti `list_threads`, plus halaman berikutnya + cari judul (sidebar Chainlit).

    `after` = id thread terakhir di halaman sebelumnya. Urutan tetap walau ada beberapa
    thread dengan waktu dibuat yang sama (diurutkan juga per id).
    """
    where = ["user_id = %s"]
    params: list[object] = [user_id]
    if after:
        try:
            uuid.UUID(after)
        except ValueError:
            return []
        where.append(
            "(created_at, id) < (SELECT created_at, id FROM threads WHERE id = %s)"
        )
        params.append(after)
    if search and search.strip():
        # Karakter khusus LIKE di-escape supaya "%" atau "_" dicari apa adanya.
        pattern = re.sub(r"([\\%_])", r"\\\1", search.strip())
        where.append("title ILIKE %s")
        params.append(f"%{pattern}%")
    params.append(limit)
    # Yang disambung ke SQL hanya potongan tetap di atas; semua nilai lewat parameter.
    async with pool.connection() as conn:
        cur = await conn.execute(
            f"""
            SELECT id, title, created_at FROM threads
            WHERE {" AND ".join(where)}
            ORDER BY created_at DESC, id DESC LIMIT %s
            """,
            params,
        )
        rows = await cur.fetchall()
    return [ThreadInfo(str(r["id"]), r["title"], r["created_at"]) for r in rows]


@dataclass(frozen=True)
class ThreadDetail:
    id: str
    title: str
    created_at: datetime
    owner: User


async def thread_detail(pool: Pool, thread_id: str) -> ThreadDetail | None:
    """Thread + pemiliknya (id dan email), atau None kalau tidak ada."""
    try:
        uuid.UUID(thread_id)
    except ValueError:
        return None
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            SELECT t.id, t.title, t.created_at, u.id AS user_id, u.email
            FROM threads t JOIN users u ON u.id = t.user_id
            WHERE t.id = %s
            """,
            (thread_id,),
        )
        row = await cur.fetchone()
    if row is None:
        return None
    owner = User(id=str(row["user_id"]), email=row["email"])
    return ThreadDetail(str(row["id"]), row["title"], row["created_at"], owner)


async def rename_thread(pool: Pool, thread_id: str, user_id: str, title: str) -> bool:
    """Ganti judul thread milik user ini. False kalau thread tidak ada / milik orang lain."""
    try:
        uuid.UUID(thread_id)
    except ValueError:
        return False
    async with pool.connection() as conn:
        cur = await conn.execute(
            "UPDATE threads SET title = %s WHERE id = %s AND user_id = %s",
            (title, thread_id, user_id),
        )
    return cur.rowcount == 1


@dataclass(frozen=True)
class Usage:
    model: str
    input_tokens: int
    output_tokens: int


async def record_usage(
    pool: Pool,
    *,
    user_id: str,
    thread_id: str,
    run_id: str,
    status: str,
    usage: list[Usage],
) -> None:
    if not usage:
        return
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.executemany(
            """
            INSERT INTO usage_events
                (user_id, thread_id, run_id, model, status, input_tokens, output_tokens)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (
                    user_id,
                    thread_id,
                    run_id,
                    u.model,
                    status,
                    u.input_tokens,
                    u.output_tokens,
                )
                for u in usage
            ],
        )


async def usage_for_run(pool: Pool, run_id: str) -> list[dict[str, object]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            SELECT model, status, input_tokens, output_tokens FROM usage_events
            WHERE run_id = %s ORDER BY model
            """,
            (run_id,),
        )
        return [dict(r) for r in await cur.fetchall()]
