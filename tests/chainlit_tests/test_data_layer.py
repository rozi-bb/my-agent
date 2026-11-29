"""Tes `ui_chainlit/data_layer.py` tanpa Postgres: fungsi `db` diganti versi di memori."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from chainlit.types import Pagination, ThreadFilter
from chainlit.user import User
from fastapi import HTTPException
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

import agent as agent_module
from server import auth, db
from tests.unit_tests.fakes import scripted
from ui_chainlit import services
from ui_chainlit.data_layer import AgentThreadsDataLayer
from ui_chainlit.runner import thread_config

pytestmark = [pytest.mark.chainlit, pytest.mark.anyio]

OWNER = db.User(id=str(uuid.uuid4()), email="a@contoh.id")
STRANGER = db.User(id=str(uuid.uuid4()), email="b@contoh.id")
T0 = datetime(2026, 11, 29, 9, 0, tzinfo=UTC)


class FakeDb:
    """Tabel `users` + `threads` di memori."""

    def __init__(self) -> None:
        self.users = {u.email: u for u in (OWNER, STRANGER)}
        self.threads: dict[str, dict[str, Any]] = {}

    def add(self, user: db.User, title: str, minutes: int) -> str:
        thread_id = str(uuid.uuid4())
        self.threads[thread_id] = {
            "title": title,
            "owner": user,
            "created_at": T0 + timedelta(minutes=minutes),
        }
        return thread_id

    async def get_user_login(self, pool: Any, email: str) -> db.UserLogin | None:
        user = self.users.get(email)
        return db.UserLogin(user, "hash") if user else None

    async def list_threads_page(
        self,
        pool: Any,
        user_id: str,
        limit: int,
        after: str | None = None,
        search: str | None = None,
    ) -> list[db.ThreadInfo]:
        rows = sorted(
            (
                db.ThreadInfo(i, t["title"], t["created_at"])
                for i, t in self.threads.items()
                if t["owner"].id == user_id
                and (not search or search.lower() in t["title"].lower())
            ),
            key=lambda t: t.created_at,
            reverse=True,
        )
        if after:
            rows = rows[[t.id for t in rows].index(after) + 1 :]
        return rows[:limit]

    async def thread_detail(self, pool: Any, thread_id: str) -> db.ThreadDetail | None:
        t = self.threads.get(thread_id)
        if t is None:
            return None
        return db.ThreadDetail(thread_id, t["title"], t["created_at"], t["owner"])

    async def ensure_thread(
        self, pool: Any, thread_id: str, user_id: str, title: str = ""
    ) -> str:
        owner = next(u for u in self.users.values() if u.id == user_id)
        self.threads.setdefault(
            thread_id, {"title": title, "owner": owner, "created_at": T0}
        )
        return self.threads[thread_id]["owner"].id

    async def rename_thread(
        self, pool: Any, thread_id: str, user_id: str, title: str
    ) -> bool:
        t = self.threads.get(thread_id)
        if t is None or t["owner"].id != user_id:
            return False
        t["title"] = title
        return True


@pytest.fixture
def fake_db(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeDb]:
    fake = FakeDb()
    for name in (
        "get_user_login",
        "list_threads_page",
        "thread_detail",
        "ensure_thread",
        "rename_thread",
    ):
        monkeypatch.setattr(db, name, getattr(fake, name))
    monkeypatch.setattr(auth, "is_allowed", lambda email: email in fake.users)
    agent = agent_module.build_agent(
        model=scripted([AIMessage("Halo dari React!")]),
        checkpointer=InMemorySaver(),
        store=InMemoryStore(),
    )
    services.use(
        services.Services(agent=agent, pool=None, sandbox=None, workspaces_dir=None)  # type: ignore[arg-type]
    )
    yield fake
    services.use(None)


async def test_user_comes_from_users_table(fake_db: FakeDb) -> None:
    layer = AgentThreadsDataLayer()
    user = await layer.get_user("a@contoh.id")
    assert user is not None
    assert (user.id, user.identifier) == (OWNER.id, OWNER.email)
    assert user.metadata == {"user_id": OWNER.id}
    # Chainlit tidak boleh membuat akun baru; email di luar allowlist ditolak.
    assert await layer.create_user(User(identifier="baru@contoh.id")) is None
    del fake_db.users["b@contoh.id"]
    assert await layer.get_user("b@contoh.id") is None


async def test_sidebar_lists_only_own_threads_with_pages_and_search(
    fake_db: FakeDb,
) -> None:
    ids = [fake_db.add(OWNER, f"Chat {i}", minutes=i) for i in range(3)]
    fake_db.add(STRANGER, "Rahasia orang lain", minutes=10)
    layer = AgentThreadsDataLayer()

    page = await layer.list_threads(Pagination(first=2), ThreadFilter(userId=OWNER.id))
    assert [t["id"] for t in page.data] == [ids[2], ids[1]]
    assert page.pageInfo.hasNextPage and page.pageInfo.endCursor == ids[1]
    rest = await layer.list_threads(
        Pagination(first=2, cursor=ids[1]), ThreadFilter(userId=OWNER.id)
    )
    assert [t["id"] for t in rest.data] == [ids[0]] and not rest.pageInfo.hasNextPage

    found = await layer.list_threads(
        Pagination(first=10), ThreadFilter(userId=OWNER.id, search="chat 1")
    )
    assert [t["name"] for t in found.data] == ["Chat 1"]
    assert (await layer.list_threads(Pagination(first=5), ThreadFilter())).data == []


async def test_thread_started_in_react_opens_with_same_messages(
    fake_db: FakeDb,
) -> None:
    thread_id = fake_db.add(OWNER, "Dari React", minutes=0)
    agent = services.get().agent
    # Seolah chat ini dijalankan lewat server React: checkpoint yang sama.
    await agent.ainvoke(
        {"messages": [{"role": "user", "content": "Halo"}]},
        config=thread_config(thread_id),
        context=agent_module.Context(user_id=OWNER.id),
    )
    layer = AgentThreadsDataLayer()

    thread = await layer.get_thread(thread_id)
    assert thread is not None
    assert thread["name"] == "Dari React"
    assert thread["userIdentifier"] == OWNER.email  # dipakai Chainlit cek pemilik
    assert [(s["type"], s["output"]) for s in thread["steps"]] == [
        ("user_message", "Halo"),
        ("assistant_message", "Halo dari React!"),
    ]
    # Fitur bagikan chat Chainlit tidak boleh terbuka.
    assert not (thread["metadata"] or {}).get("is_shared")
    assert await layer.get_thread_author(thread_id) == OWNER.email
    assert await layer.get_thread(str(uuid.uuid4())) is None
    assert await layer.get_thread_author(str(uuid.uuid4())) == ""


async def test_first_message_creates_thread_and_rename_updates_title(
    fake_db: FakeDb,
) -> None:
    layer = AgentThreadsDataLayer()
    thread_id = str(uuid.uuid4())
    long_name = "Bikin   rencana\nbelajar " + "x" * 200

    await layer.update_thread(thread_id, name=long_name, user_id=OWNER.id)
    saved = fake_db.threads[thread_id]
    assert saved["owner"] == OWNER
    assert saved["title"].startswith("Bikin rencana belajar x")
    assert len(saved["title"]) <= 80

    # Metadata sesi Chainlit saja: judul tidak berubah.
    await layer.update_thread(thread_id, metadata={"chat_settings": {}})
    assert fake_db.threads[thread_id]["title"] == saved["title"]

    await layer.update_thread(thread_id, name="Judul baru")
    assert fake_db.threads[thread_id]["title"] == "Judul baru"


async def test_delete_is_refused_and_writes_are_ignored(fake_db: FakeDb) -> None:
    thread_id = fake_db.add(OWNER, "Jangan dihapus", minutes=0)
    layer = AgentThreadsDataLayer()
    with pytest.raises(HTTPException) as refused:
        await layer.delete_thread(thread_id)
    assert refused.value.status_code == 400
    assert thread_id in fake_db.threads

    # Pesan disimpan agent sendiri di checkpoint, bukan oleh Chainlit.
    assert await layer.create_step({"id": "s1"}) is None
    assert await layer.update_step({"id": "s1"}) is None
    assert await layer.get_element(thread_id, "e1") is None
    assert await layer.get_favorite_steps(OWNER.id) == []
