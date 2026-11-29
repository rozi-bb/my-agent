"""Unit test `ui_chainlit/runner.py` (logika UI Chainlit) dengan model palsu.

Tidak meng-import `chainlit`: paket itu hanya ada di venv `.venv-chainlit`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

import agent as agent_module
import memory
from server import db
from tests.unit_tests.fakes import scripted, write_call
from ui_chainlit import runner
from ui_chainlit.runner import (
    CANCELLED,
    DONE,
    ERROR,
    INTERRUPTED,
    TIMEOUT,
    ToolCall,
    changed_files,
    decision,
    download_name,
    pending_approvals,
    read_file,
    resume_command,
    run_turn,
    snapshot_files,
    tool_summary,
    tool_title,
)

pytestmark = pytest.mark.anyio

THREAD = "thread-chainlit-1"
USER = "user-a"


def _usage(i: int, o: int) -> dict[str, int]:
    return {"input_tokens": i, "output_tokens": o, "total_tokens": i + o}


def _call(
    name: str, args: dict[str, Any], call_id: str, usage: dict[str, int] | None = None
) -> AIMessage:
    return AIMessage(
        "",
        tool_calls=[{"name": name, "args": args, "id": call_id}],
        usage_metadata=usage or _usage(1, 1),
    )


def _agent(replies: list[AIMessage]) -> Any:
    return agent_module.build_agent(
        model=scripted(replies), checkpointer=InMemorySaver(), store=InMemoryStore()
    )


class FakeView:
    """Mencatat semua yang akan ditampilkan Chainlit."""

    def __init__(self, block_on_tool: bool = False) -> None:
        self.text = ""
        self.started: list[ToolCall] = []
        self.ended: dict[str, tuple[str, bool]] = {}
        self.todo_updates: list[list[dict[str, str]]] = []
        self.block_on_tool = block_on_tool
        self.tool_seen = asyncio.Event()

    async def token(self, text: str) -> None:
        self.text += text

    async def tool_start(self, call: ToolCall) -> None:
        self.started.append(call)
        self.tool_seen.set()
        if self.block_on_tool:
            await asyncio.sleep(30)

    async def tool_end(self, call_id: str, output: str, error: bool) -> None:
        self.ended[call_id] = (output, error)

    async def todos(self, todos: list[dict[str, str]]) -> None:
        self.todo_updates.append(todos)


async def _turn(agent: Any, agent_input: Any, view: FakeView, **kw: Any) -> Any:
    return await run_turn(
        agent, agent_input, thread_id=THREAD, user_id=USER, view=view, **kw
    )


def _ask(text: str = "Riset X") -> dict[str, Any]:
    return {"messages": [{"role": "user", "content": text}]}


# --- run normal -----------------------------------------------------------------------


async def test_tokens_tools_subagent_todos_and_usage() -> None:
    todos = [{"content": "Cari sumber", "status": "in_progress"}]
    agent = _agent(
        [
            _call("write_todos", {"todos": todos}, "c1", _usage(10, 5)),
            _call(
                "task",
                {"description": "Cari X", "subagent_type": "general-purpose"},
                "c2",
                _usage(20, 5),
            ),
            _call("ls", {"path": "/"}, "c3", _usage(4, 2)),
            AIMessage("hasil subagent", usage_metadata=_usage(7, 3)),
            AIMessage("Jawaban akhir.", usage_metadata=_usage(30, 4)),
        ]
    )
    view = FakeView()
    result = await _turn(agent, _ask(), view)

    assert result.status == DONE and result.error is None and not result.approvals
    # Hanya teks agent utama yang mengalir; teks subagent jadi output tool `task`.
    assert view.text == "Jawaban akhir."
    assert [(c.id, c.name) for c in view.started] == [
        ("c1", "write_todos"),
        ("c2", "task"),
        ("c3", "ls"),
    ]
    # Tool di dalam subagent membawa namespace, tool agent utama tidak.
    by_id = {c.id: c for c in view.started}
    assert by_id["c1"].namespace == () and by_id["c2"].namespace == ()
    assert by_id["c3"].namespace != ()
    assert set(view.ended) == {"c1", "c2", "c3"}
    assert view.ended["c2"] == ("hasil subagent", False)
    assert view.todo_updates == [todos]
    # Token agent utama + subagent ikut terhitung.
    assert [sum(x) for x in zip(*result.usage.values(), strict=True)] == [
        10 + 20 + 4 + 7 + 30,
        5 + 5 + 2 + 3 + 4,
    ]


async def test_usage_is_recorded_with_status(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[dict[str, Any]] = []

    async def fake_record(pool: Any, **kw: Any) -> None:
        recorded.append(kw)

    monkeypatch.setattr(db, "record_usage", fake_record)
    agent = _agent([AIMessage("Halo!", usage_metadata=_usage(3, 2))])
    result = await _turn(agent, _ask(), FakeView(), pool=object())

    [row] = recorded
    assert row["run_id"] == result.run_id
    assert row["status"] == DONE
    assert (row["user_id"], row["thread_id"]) == (USER, THREAD)
    assert [(u.input_tokens, u.output_tokens) for u in row["usage"]] == [(3, 2)]


# --- izin -----------------------------------------------------------------------------


async def test_memory_write_asks_approval_then_approve_resumes() -> None:
    agent = _agent(
        [write_call(memory.PROFILE_PATH, "suka bullet"), AIMessage("Sudah kuingat.")]
    )
    view = FakeView()
    first = await _turn(agent, _ask("ingat ya"), view)

    assert first.status == INTERRUPTED
    [approval] = first.approvals
    [action] = approval.actions
    assert action["name"] == "write_file"
    assert action["args"]["file_path"] == memory.PROFILE_PATH
    assert approval.allowed["write_file"] == ["approve", "reject"]
    # Izin juga bisa dibaca ulang dari state (dipakai saat pesan baru masuk).
    assert [a.interrupt_id for a in await pending_approvals(agent, THREAD)] == [
        approval.interrupt_id
    ]

    command = resume_command({approval.interrupt_id: [decision("approve")]})
    second = await _turn(agent, command, view)
    assert second.status == DONE
    assert await pending_approvals(agent, THREAD) == []
    # Kartu tool tidak dobel walau node izin mengirim ulang pesan AI yang sama.
    assert [c.name for c in view.started] == ["write_file"]
    assert view.ended[view.started[0].id][1] is False
    assert view.text.endswith("Sudah kuingat.")


async def test_reject_sends_message_to_agent() -> None:
    model = scripted(
        [write_call(memory.PROFILE_PATH, "x"), AIMessage("Oke, tidak disimpan.")]
    )
    agent = agent_module.build_agent(
        model=model, checkpointer=InMemorySaver(), store=InMemoryStore()
    )
    first = await _turn(agent, _ask(), FakeView())
    [approval] = first.approvals

    reject = decision("reject", "Jangan disimpan.")
    assert reject == {"type": "reject", "message": "Jangan disimpan."}
    assert decision("approve", "diabaikan") == {"type": "approve"}

    second = await _turn(
        agent, resume_command({approval.interrupt_id: [reject]}), FakeView()
    )
    assert second.status == DONE
    # Alasan penolakan sampai ke model sebagai hasil tool.
    last_prompt = model.seen[-1]
    assert any("Jangan disimpan." in m.text for m in last_prompt)


# --- stop, timeout, error -------------------------------------------------------------


async def test_cancel_returns_cancelled_and_records_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: list[str] = []

    async def fake_record(pool: Any, **kw: Any) -> None:
        recorded.append(kw["status"])

    monkeypatch.setattr(db, "record_usage", fake_record)
    agent = _agent([_call("ls", {"path": "/"}, "c1"), AIMessage("tidak sampai")])
    view = FakeView(block_on_tool=True)
    task = asyncio.create_task(_turn(agent, _ask(), view, pool=object()))
    await asyncio.wait_for(view.tool_seen.wait(), 10)
    task.cancel()  # = tombol stop Chainlit

    result = await task
    assert result.status == CANCELLED
    assert recorded == [CANCELLED]
    assert not task.cancelled()


async def test_timeout() -> None:
    agent = _agent([_call("ls", {"path": "/"}, "c1"), AIMessage("tidak sampai")])
    result = await _turn(agent, _ask(), FakeView(block_on_tool=True), timeout=0.2)
    assert result.status == TIMEOUT
    assert result.error


async def test_error_hides_details(caplog: pytest.LogCaptureFixture) -> None:
    class Broken:
        async def astream(self, *a: Any, **kw: Any) -> Any:
            raise RuntimeError("rahasia-internal")
            yield

    result = await _turn(Broken(), _ask(), FakeView())
    assert result.status == ERROR
    assert "rahasia-internal" not in (result.error or "")


# --- file -----------------------------------------------------------------------------


async def test_changed_files_from_state() -> None:
    agent = _agent(
        [write_call("/rencana.md", "# Rencana"), AIMessage("Sudah ditulis.")]
    )
    before = await snapshot_files(agent, THREAD, None)
    result = await _turn(agent, _ask("tulis file"), FakeView())
    after = await snapshot_files(agent, THREAD, None)

    assert result.status == DONE
    assert before == {}
    assert changed_files(before, after) == ["/rencana.md"]
    assert await read_file(agent, THREAD, None, "/rencana.md") == b"# Rencana"
    assert await read_file(agent, THREAD, None, "/tidak-ada.md") is None
    # Run berikutnya tanpa perubahan file → tidak ada file baru.
    assert changed_files(after, await snapshot_files(agent, THREAD, None)) == []


async def test_changed_files_from_sandbox_folder(tmp_path: Path) -> None:
    agent = _agent([])
    folder = tmp_path / THREAD
    (folder / "sub").mkdir(parents=True)
    (folder / "lama.txt").write_text("lama")
    before = await snapshot_files(agent, THREAD, tmp_path)

    (folder / "sub" / "baru.py").write_text("print(1)")
    (folder / "lama.txt").write_text("lama, diubah")
    after = await snapshot_files(agent, THREAD, tmp_path)

    work = runner.WORKDIR
    assert changed_files(before, after) == [f"{work}/lama.txt", f"{work}/sub/baru.py"]
    assert (
        await read_file(agent, THREAD, tmp_path, f"{work}/sub/baru.py") == b"print(1)"
    )
    # Thread id aneh tidak pernah dipakai sebagai path folder.
    assert await snapshot_files(agent, "../luar", tmp_path) == {}


def test_download_name_is_safe() -> None:
    assert download_name("/workspace/laporan akhir.md") == "laporan akhir.md"
    assert download_name("/workspace/a/../b;rm -rf.sh") == "b_rm -rf.sh"
    assert download_name("/") == "file"


# --- label tool -----------------------------------------------------------------------


def test_tool_title_and_summary() -> None:
    assert tool_title("web_search", {"query": "x"}) == "Cari di web"
    assert tool_title("task", {"subagent_type": "peneliti"}) == "Subagent peneliti"
    assert tool_title("read_file", {"file_path": "/skills/riset-web/SKILL.md"}) == (
        "Pakai skill riset-web"
    )
    assert tool_title("tool_baru", {}) == "tool_baru"

    assert tool_summary("web_search", {"query": "berita   AI\nterbaru"}) == (
        "berita AI terbaru"
    )
    assert tool_summary("execute", {"command": "ls -la\npwd"}) == "ls -la"
    assert tool_summary("write_todos", {"todos": [{}, {}]}) == "2 item"
    assert tool_summary("read_file", {"file_path": "/skills/a/SKILL.md"}) == ""
    assert len(tool_summary("fetch_url", {"url": "https://x.id/" + "a" * 300})) <= 121
