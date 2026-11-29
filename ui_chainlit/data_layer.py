"""Data layer Chainlit = tabel `threads` + checkpoint LangGraph yang SAMA dengan UI React.

Chainlit butuh data layer untuk sidebar riwayat chat. Data layer resmi Chainlit menyimpan
salinan pesan di tabel-tabelnya sendiri; di sini tidak ada salinan:

- daftar chat  = tabel `threads` (judul, pemilik, waktu dibuat), sama dengan sidebar React
- isi chat     = pesan di checkpoint agent (`history.py`), sama dengan isi chat React
- user         = tabel `users` + `ALLOWED_EMAILS`

Jadi chat yang dimulai di React muncul di Chainlit, dan sebaliknya. Penulisan pesan
(`create_step`, dst.) sengaja tidak melakukan apa-apa: agent sudah menyimpannya sendiri.
"""

from __future__ import annotations

import logging
from typing import Any

from chainlit.data.base import BaseDataLayer
from chainlit.types import (
    Feedback,
    PageInfo,
    PaginatedResponse,
    Pagination,
    ThreadDict,
    ThreadFilter,
)
from chainlit.user import PersistedUser, User
from chainlit.utils import utc_now
from fastapi import HTTPException

from server import auth, db
from server.threads import TITLE_CHARS
from ui_chainlit import services
from ui_chainlit.history import iso, messages_to_steps, thread_messages

logger = logging.getLogger(__name__)

# Nama pengirim pesan agent di riwayat (sama dengan `[UI] name` di config.toml).
ASSISTANT_NAME = "my-agent (Chainlit)"
DELETE_NOT_SUPPORTED = "Hapus chat belum ada (di UI React juga belum)."


def clean_title(name: str) -> str:
    return " ".join(name.split())[:TITLE_CHARS]


class AgentThreadsDataLayer(BaseDataLayer):
    # --- user -------------------------------------------------------------------------

    async def get_user(self, identifier: str) -> PersistedUser | None:
        if not auth.is_allowed(identifier):
            return None
        found = await db.get_user_login(services.get().pool, identifier)
        if found is None:
            return None
        user = found.user
        return PersistedUser(
            id=user.id,
            createdAt=utc_now(),
            identifier=user.email,
            metadata={"user_id": user.id},
        )

    async def create_user(self, user: User) -> PersistedUser | None:
        # Akun hanya dibuat lewat `server.admin set-password`, bukan dari Chainlit.
        return await self.get_user(user.identifier)

    # --- daftar + isi chat ------------------------------------------------------------

    async def list_threads(
        self, pagination: Pagination, filters: ThreadFilter
    ) -> PaginatedResponse[ThreadDict]:
        if not filters.userId:
            return PaginatedResponse(PageInfo(False, None, None), [])
        rows = await db.list_threads_page(
            services.get().pool,
            filters.userId,
            limit=pagination.first + 1,
            after=pagination.cursor,
            search=filters.search,
        )
        page = rows[: pagination.first]
        data: list[ThreadDict] = [
            {
                "id": t.id,
                "createdAt": iso(t.created_at),
                "name": t.title or "Chat baru",
                "userId": filters.userId,
                "userIdentifier": None,
                "tags": [],
                "metadata": {},
                "steps": [],
                "elements": [],
            }
            for t in page
        ]
        return PaginatedResponse(
            PageInfo(
                hasNextPage=len(rows) > pagination.first,
                startCursor=page[0].id if page else None,
                endCursor=page[-1].id if page else None,
            ),
            data,
        )

    async def get_thread(self, thread_id: str) -> ThreadDict | None:
        svc = services.get()
        detail = await db.thread_detail(svc.pool, thread_id)
        if detail is None:
            return None
        messages = await thread_messages(svc.agent, thread_id)
        return {
            "id": detail.id,
            "createdAt": iso(detail.created_at),
            "name": detail.title or "Chat baru",
            "userId": detail.owner.id,
            # Dipakai Chainlit untuk cek pemilik thread (dibandingkan dengan email login).
            "userIdentifier": detail.owner.email,
            "tags": [],
            # Tanpa `is_shared`: fitur bagikan chat Chainlit dimatikan.
            "metadata": {},
            "steps": messages_to_steps(
                messages,
                thread_id=detail.id,
                created_at=detail.created_at,
                user_name=detail.owner.email,
                assistant_name=ASSISTANT_NAME,
            ),
            "elements": [],
        }

    async def get_thread_author(self, thread_id: str) -> str:
        detail = await db.thread_detail(services.get().pool, thread_id)
        return detail.owner.email if detail else ""

    async def update_thread(
        self,
        thread_id: str,
        name: str | None = None,
        user_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        tags: list[str] | None = None,
    ) -> None:
        pool = services.get().pool
        if name is None:
            # Hanya metadata sesi Chainlit (disimpan saat tab ditutup): tidak dipakai.
            return
        if user_id:
            # Pesan pertama chat baru. Judul = awal pesan pertama, sama dengan server.
            await db.ensure_thread(pool, thread_id, user_id, clean_title(name))
            return
        # Ganti nama dari sidebar (Chainlit sudah mengecek pemiliknya).
        detail = await db.thread_detail(pool, thread_id)
        if detail is not None:
            await db.rename_thread(pool, thread_id, detail.owner.id, clean_title(name))

    async def delete_thread(self, thread_id: str) -> None:
        raise HTTPException(status_code=400, detail=DELETE_NOT_SUPPORTED)

    # --- disimpan agent sendiri, jadi tidak dilakukan apa-apa -------------------------

    async def create_step(self, step_dict: Any) -> None:
        return None

    async def update_step(self, step_dict: Any) -> None:
        return None

    async def delete_step(self, step_id: str) -> None:
        return None

    async def create_element(self, element: Any) -> None:
        return None

    async def get_element(self, thread_id: str, element_id: str) -> Any:
        return None

    async def delete_element(
        self, element_id: str, thread_id: str | None = None
    ) -> None:
        return None

    async def upsert_feedback(self, feedback: Feedback) -> str:
        # Tombol 👍/👎 bawaan Chainlit. Belum disimpan (UI React belum punya fitur ini).
        logger.info("Feedback Chainlit (tidak disimpan): %s", feedback.value)
        return feedback.id or ""

    async def delete_feedback(self, feedback_id: str) -> bool:
        return True

    async def get_favorite_steps(self, user_id: str) -> list[Any]:
        return []

    async def build_debug_url(self) -> str:
        return ""

    async def close(self) -> None:
        # Pool Postgres ditutup oleh `services.stop()`.
        return None
