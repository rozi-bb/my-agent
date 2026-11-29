"""UI pembanding Chainlit (docs/roadmap.md Milestone 14).

Jalankan: `make db` lalu `make chainlit` → http://localhost:8200/chat (server: `serve.py`)
(UI utama tetap React di `make server`, http://localhost:8100.)

Memakai agent, database Postgres, akun login, dan sandbox yang sama dengan server,
tapi agent dipanggil langsung dari proses ini (tidak lewat `/threads/...`).
Logika run ada di `ui_chainlit/runner.py`; file ini hanya bagian tampilan Chainlit.

Riwayat chat di sidebar = tabel `threads` + checkpoint yang sama dengan UI React
(`data_layer.py`), jadi chat dari React bisa dilanjutkan di sini dan sebaliknya.
Id sesi chat Chainlit (`cl.context.session.thread_id`) = id thread LangGraph.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import chainlit as cl
from chainlit.utils import utc_now

from server import auth, db
from server.protocol import clip
from server.threads import MESSAGE_CHARS, TITLE_CHARS
from ui_chainlit import services
from ui_chainlit.data_layer import AgentThreadsDataLayer
from ui_chainlit.history import STEP_OUTPUT_CHARS, step_name, thread_todos
from ui_chainlit.runner import (
    CANCELLED,
    INTERRUPTED,
    Approval,
    ToolCall,
    changed_files,
    decision,
    download_name,
    pending_approvals,
    pretty_args,
    read_file,
    resume_command,
    run_turn,
    snapshot_files,
    tool_title,
)

logger = logging.getLogger(__name__)

# Izin yang tidak dijawab selama ini dianggap ditolak.
APPROVAL_TIMEOUT_SECONDS = 3_600

NOT_ALLOWED = "Akun ini tidak punya akses lagi. Logout lalu hubungi admin."


# --- data layer -----------------------------------------------------------------------


@cl.data_layer
def data_layer() -> AgentThreadsDataLayer:
    """Riwayat chat dari tabel `threads` + checkpoint agent (lihat `data_layer.py`).

    Wajib dipasang: tanpa hook ini Chainlit melihat env `DATABASE_URL` (Postgres kita)
    lalu otomatis memasang data layer resminya sendiri, yang butuh `asyncpg` (tidak
    terpasang, login jadi error 500) dan membuat tabel Chainlit di database agent.
    """
    return AgentThreadsDataLayer()


# --- login ----------------------------------------------------------------------------


@cl.password_auth_callback
async def login(username: str, password: str) -> cl.User | None:
    """Akun yang sama dengan UI React (tabel `users` + `ALLOWED_EMAILS`)."""
    user = await auth.authenticate(services.get().pool, username, password)
    if user is None:
        return None
    return cl.User(identifier=user.email, metadata={"user_id": user.id})


def current_user_id() -> str | None:
    """`users.id` user yang login, atau None kalau emailnya sudah dicabut dari allowlist.

    Token login Chainlit berlaku lama, jadi allowlist dicek ulang tiap pesan.
    """
    user = cl.user_session.get("user")
    if user is None or not auth.is_allowed(user.identifier):
        return None
    user_id = (user.metadata or {}).get("user_id")
    return user_id if isinstance(user_id, str) else None


# --- tampilan satu run ----------------------------------------------------------------


def fenced(text: str, lang: str = "") -> str:
    """Blok kode Markdown yang tidak rusak walau isinya mengandung ```."""
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{lang}\n{text}\n{fence}"


class TodoPanel:
    """To-do (`write_todos`) sebagai TaskList Chainlit, satu per sesi chat."""

    def __init__(self) -> None:
        self.task_list: cl.TaskList | None = None

    async def show(self, todos: list[dict[str, str]]) -> None:
        if self.task_list is None:
            self.task_list = cl.TaskList()
        status = {
            "completed": cl.TaskStatus.DONE,
            "in_progress": cl.TaskStatus.RUNNING,
        }
        self.task_list.tasks = [
            cl.Task(
                title=t["content"], status=status.get(t["status"], cl.TaskStatus.READY)
            )
            for t in todos
        ]
        done = sum(t["status"] == "completed" for t in todos)
        self.task_list.status = (
            f"To-do selesai ({done}/{len(todos)})"
            if todos and done == len(todos)
            else f"To-do ({done}/{len(todos)})"
        )
        await self.task_list.send()


class ChainlitView:
    """Token → satu cl.Message yang mengalir; tool → cl.Step; to-do → TodoPanel."""

    def __init__(self, todo_panel: TodoPanel) -> None:
        self.todo_panel = todo_panel
        self.answer: cl.Message | None = None
        self.steps: dict[str, cl.Step] = {}
        self.open_tasks: list[str] = []

    async def _close_answer(self) -> None:
        if self.answer is not None:
            await self.answer.send()
            self.answer = None

    async def token(self, text: str) -> None:
        if self.answer is None:
            self.answer = cl.Message(content="")
        await self.answer.stream_token(text)

    async def tool_start(self, call: ToolCall) -> None:
        await self._close_answer()
        # Chainlit menjalankan `on_message` di dalam step "run"; cl.Message otomatis masuk
        # ke run itu, cl.Step tidak. Tanpa induk yang sama, semua kartu tool tergambar
        # SESUDAH semua teks jawaban.
        run = cl.context.current_step
        parent_id = run.id if run else None
        # Tool di dalam subagent ditaruh di bawah kartu subagent-nya. Kalau ada beberapa
        # subagent paralel, LangGraph tidak memberi tahu yang mana, jadi taruh di luar.
        if call.namespace and len(self.open_tasks) == 1:
            parent_id = self.steps[self.open_tasks[0]].id
        step = cl.Step(
            name=step_name(call.name, call.args), type="tool", parent_id=parent_id
        )
        step.input = pretty_args(call.args)
        step.language = "json"
        self.steps[call.id] = step
        if call.name == "task" and not call.namespace:
            self.open_tasks.append(call.id)
        await step.send()

    async def tool_end(self, call_id: str, output: str, error: bool) -> None:
        step = self.steps.get(call_id)
        if step is None:
            return
        if call_id in self.open_tasks:
            self.open_tasks.remove(call_id)
            step.language = "markdown"
        else:
            step.language = None
        step.output = clip(output, STEP_OUTPUT_CHARS)
        step.is_error = error
        step.end = utc_now()
        await step.update()

    async def todos(self, todos: list[dict[str, str]]) -> None:
        await self.todo_panel.show(todos)

    async def finish(self) -> None:
        """Run selesai/berhenti: tutup jawaban dan kartu yang masih terbuka."""
        await self._close_answer()
        for step in self.steps.values():
            if step.end is None:
                step.end = utc_now()
                await step.update()


async def ask_approval(approval: Approval) -> list[dict[str, str]]:
    """Tombol Setujui / Tolak untuk tiap tool dalam satu interrupt."""
    decisions: list[dict[str, str]] = []
    for action in approval.actions:
        name = str(action.get("name", ""))
        args = action.get("args") if isinstance(action.get("args"), dict) else {}
        allowed = approval.allowed.get(name, ["approve", "reject"])
        buttons = [
            cl.Action(name="izin", payload={"type": kind}, label=label)
            for kind, label in (("approve", "Setujui"), ("reject", "Tolak"))
            if kind in allowed
        ]
        content = (
            f"**Agent minta izin: {tool_title(name, args)}**\n\n"
            f"{fenced(pretty_args(args), 'json')}"
        )
        answer = await cl.AskActionMessage(
            content=content, actions=buttons, timeout=APPROVAL_TIMEOUT_SECONDS
        ).send()
        kind = (answer or {}).get("payload", {}).get("type")
        if kind in allowed:
            decisions.append(decision(kind))
            await cl.Message(
                content="✅ Disetujui" if kind == "approve" else "⛔ Ditolak"
            ).send()
        else:
            decisions.append(decision("reject", "User tidak menjawab izin."))
            await cl.Message(content="⛔ Tidak dijawab, dianggap ditolak").send()
    return decisions


async def run_until_answered(agent_input: Any, thread_id: str, user_id: str) -> str:
    """Satu giliran: run → (izin → run lagi)* sampai selesai. Hasil: status terakhir."""
    svc = services.get()
    todo_panel: TodoPanel = cl.user_session.get("todo_panel")
    while True:
        view = ChainlitView(todo_panel)
        result = await run_turn(
            svc.agent,
            agent_input,
            thread_id=thread_id,
            user_id=user_id,
            view=view,
            pool=svc.pool,
        )
        await view.finish()
        if result.error:
            await cl.ErrorMessage(content=result.error).send()
        if result.status == CANCELLED:
            await cl.Message(content="Dihentikan.").send()
        if result.status != INTERRUPTED:
            return result.status
        answers = {a.interrupt_id: await ask_approval(a) for a in result.approvals}
        agent_input = resume_command(answers)


async def send_changed_files(
    before: dict[str, Any], thread_id: str, heading: str = "File hasil:"
) -> None:
    """File yang baru/berubah sejak `before` (kosong = semua file thread) → download."""
    svc = services.get()
    after = await snapshot_files(svc.agent, thread_id, svc.workspaces_dir)
    elements: list[cl.File] = []
    lines: list[str] = []
    for path in changed_files(before, after):
        content = await read_file(svc.agent, thread_id, svc.workspaces_dir, path)
        if content is None:
            continue
        name = download_name(path)
        lines.append(f"- `{path}`")
        # octet-stream: selalu diunduh, tidak pernah dibuka sebagai halaman.
        elements.append(
            cl.File(
                name=name,
                content=content,
                mime="application/octet-stream",
                display="inline",
            )
        )
    if elements:
        await cl.Message(
            content=heading + "\n" + "\n".join(lines), elements=elements
        ).send()


async def answer_pending(thread_id: str, user_id: str) -> str | None:
    """Izin yang masih menunggu di thread ini dijawab dulu. None kalau tidak ada izin."""
    pending = await pending_approvals(services.get().agent, thread_id)
    if not pending:
        return None
    await cl.Message(content="Masih ada izin yang belum dijawab:").send()
    answers = {a.interrupt_id: await ask_approval(a) for a in pending}
    return await run_until_answered(resume_command(answers), thread_id, user_id)


# --- event chat -----------------------------------------------------------------------


@cl.set_starters
async def starters(
    user: cl.User | None = None, language: str | None = None
) -> list[cl.Starter]:
    return [
        cl.Starter(
            label="Riset singkat",
            message="Cari 3 berita AI terbaru minggu ini, sebutkan sumbernya.",
        ),
        cl.Starter(
            label="Tulis file",
            message="Bikin rencana belajar Python 4 minggu, simpan ke rencana.md.",
        ),
        cl.Starter(
            label="Ingat preferensi",
            message="Tolong ingat: aku lebih suka jawaban pakai bullet point.",
        ),
    ]


@cl.on_chat_start
async def chat_start() -> None:
    # Chat baru: id sesi Chainlit (uuid acak) dipakai sebagai id thread LangGraph,
    # supaya sidebar Chainlit dan tabel `threads` menunjuk thread yang sama.
    cl.user_session.set("thread_id", cl.context.session.thread_id)
    cl.user_session.set("thread_saved", False)
    cl.user_session.set("todo_panel", TodoPanel())


@cl.on_chat_resume
async def chat_resume(thread: dict[str, Any]) -> None:
    """Chat lama dibuka dari sidebar (bisa juga chat yang dimulai di UI React)."""
    thread_id = str(thread["id"])
    cl.user_session.set("thread_id", thread_id)
    cl.user_session.set("thread_saved", True)
    cl.user_session.set("todo_panel", TodoPanel())
    # Chainlit baru menampilkan isi chat SETELAH fungsi ini selesai, jadi to-do, file,
    # dan izin yang tertunda ditampilkan sesudahnya (task terpisah).
    task = asyncio.create_task(after_resume(thread_id))
    cl.context.session.current_task = task  # tombol stop ikut menghentikan ini


async def after_resume(thread_id: str) -> None:
    await asyncio.sleep(0.5)  # tunggu isi chat lama tampil dulu
    svc = services.get()
    todo_panel: TodoPanel = cl.user_session.get("todo_panel")
    if todos := await thread_todos(svc.agent, thread_id):
        await todo_panel.show(todos)
    await send_changed_files({}, thread_id, heading="File di chat ini:")
    if user_id := current_user_id():
        await answer_pending(thread_id, user_id)


@cl.on_message
async def on_message(message: cl.Message) -> None:
    user_id = current_user_id()
    if user_id is None:
        await cl.ErrorMessage(content=NOT_ALLOWED).send()
        return
    text = message.content.strip()
    if not text:
        return
    if len(text) > MESSAGE_CHARS:
        await cl.ErrorMessage(
            content=f"Pesan maksimal {MESSAGE_CHARS} karakter."
        ).send()
        return

    svc = services.get()
    thread_id: str = cl.user_session.get("thread_id")
    if not cl.user_session.get("thread_saved"):
        title = " ".join(text.split())[:TITLE_CHARS]
        if await db.ensure_thread(svc.pool, thread_id, user_id, title) != user_id:
            await cl.ErrorMessage(content="Thread tidak ditemukan.").send()
            return
        cl.user_session.set("thread_saved", True)

    before = await snapshot_files(svc.agent, thread_id, svc.workspaces_dir)
    # Izin yang belum dijawab (misalnya tombol stop ditekan saat menunggu izin) dijawab
    # dulu, baru pesan baru dikirim.
    if await answer_pending(thread_id, user_id) == CANCELLED:
        return
    status = await run_until_answered(
        {"messages": [{"role": "user", "content": text}]}, thread_id, user_id
    )
    if status != CANCELLED:
        await send_changed_files(before, thread_id)


@cl.on_stop
async def on_stop() -> None:
    # Chainlit sudah membatalkan task `on_message`; `run_turn` menangkapnya, mencatat
    # token yang terpakai, lalu menampilkan "Dihentikan.".
    logger.info("Run dihentikan user")
