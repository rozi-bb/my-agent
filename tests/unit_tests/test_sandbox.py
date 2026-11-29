"""Sandbox Docker (`sandbox/`) dengan CLI docker palsu: tanpa Docker, tanpa LLM.

Tes dengan Docker asli: `tests/integration_tests/test_sandbox_docker.py` (`make test-sandbox`).
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
from deepagents.backends.protocol import ExecuteResponse
from deepagents.backends.sandbox import BaseSandbox
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

import agent as agent_module
from sandbox import docker_sandbox as sb
from tests.unit_tests.fakes import scripted, write_call

THREAD = "thread-1"


class FakeDocker:
    """Runner palsu: mencatat argumen dan membalas sesuai `replies` (berurutan per jenis)."""

    def __init__(self, exists: bool = False) -> None:
        self.calls: list[list[str]] = []
        self.stdin: list[bytes | None] = []
        self.exists = exists
        self.created: set[str] = set()
        self.exec_replies: list[subprocess.CompletedProcess[bytes]] = []

    def __call__(
        self, args: list[str], stdin: bytes | None, timeout: float
    ) -> subprocess.CompletedProcess[bytes]:
        self.calls.append(args)
        self.stdin.append(stdin)
        verb = args[1]
        if verb == "inspect":
            code = 0 if self.exists or args[-1] in self.created else 1
            return subprocess.CompletedProcess(args, code, b"true\n", b"")
        if verb == "exec" and self.exec_replies:
            return self.exec_replies.pop(0)
        if verb == "run":
            self.created.add(args[args.index("--name") + 1])
        return subprocess.CompletedProcess(args, 0, b"halo\n", b"")

    def verbs(self) -> list[str]:
        return [a[1] for a in self.calls]


def _in_run(fn: Any, thread_id: str | None = THREAD) -> Any:
    """Jalankan `fn` di dalam run LangGraph (supaya `get_config()` berisi thread)."""
    configurable = {} if thread_id is None else {"thread_id": thread_id}
    return RunnableLambda(lambda _: fn()).invoke(
        None, config={"configurable": configurable}
    )


@pytest.fixture
def docker() -> FakeDocker:
    return FakeDocker()


@pytest.fixture
def sandbox(docker: FakeDocker, tmp_path: Path) -> sb.DockerSandbox:
    return sb.DockerSandbox(workspaces_dir=tmp_path, runner=docker)


# --- container -------------------------------------------------------------------


def test_container_is_locked_down(sandbox: sb.DockerSandbox, tmp_path: Path) -> None:
    args = sandbox.run_args(THREAD, tmp_path / THREAD)
    joined = " ".join(args)
    for flag in [
        "--network none",
        "--read-only",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
        "--user 1000:1000",
        "--memory 512m",
        "--pids-limit 256",
    ]:
        assert flag in joined, flag
    # Satu-satunya env: HOME. Tidak ada key yang ikut.
    envs = [args[i + 1] for i, a in enumerate(args) if a in {"--env", "-e"}]
    assert envs == ["HOME=/tmp"]
    assert "--env-file" not in args
    assert f"{tmp_path / THREAD}:/workspace" in args
    assert args[args.index("--name") + 1] == "my-agent-sb-thread-1"


def test_execute_creates_container_once_then_runs_in_it(
    sandbox: sb.DockerSandbox, docker: FakeDocker, tmp_path: Path
) -> None:
    first = _in_run(lambda: sandbox.execute("echo halo"))
    second = _in_run(lambda: sandbox.execute("ls"))
    assert docker.verbs() == ["inspect", "run", "exec", "exec"]
    assert (tmp_path / THREAD).is_dir()
    assert isinstance(first, ExecuteResponse)
    assert (first.output, first.exit_code) == ("halo\n", 0)
    assert second.exit_code == 0

    exec_args = docker.calls[2]
    assert exec_args[:6] == [
        "docker",
        "exec",
        "-i",
        "-w",
        "/workspace",
        "my-agent-sb-thread-1",
    ]
    # Batas waktu dipasang DI DALAM container, perintah dijalankan `sh` di sana.
    assert exec_args[6:11] == ["timeout", "-s", "KILL", "60", "sh"]
    assert exec_args[-1].endswith("echo halo")
    assert docker.stdin[2] is None


def test_existing_stopped_container_is_started(tmp_path: Path) -> None:
    docker = FakeDocker(exists=True)
    docker_reply = subprocess.CompletedProcess([], 0, b"false\n", b"")
    sandbox = sb.DockerSandbox(workspaces_dir=tmp_path, runner=docker)
    original = docker.__call__

    def runner(args: list[str], stdin: bytes | None, timeout: float) -> Any:
        if args[1] == "inspect":
            docker.calls.append(args)
            return docker_reply
        return original(args, stdin, timeout)

    sandbox._run = runner  # type: ignore[assignment]
    _in_run(lambda: sandbox.execute("true"))
    assert docker.verbs() == ["inspect", "start", "exec"]


def test_threads_get_their_own_container(
    sandbox: sb.DockerSandbox, docker: FakeDocker
) -> None:
    _in_run(lambda: sandbox.execute("true"), "thread-a")
    _in_run(lambda: sandbox.execute("true"), "thread-b")
    names = {a[a.index("--name") + 1] for a in docker.calls if a[1] == "run"}
    assert names == {"my-agent-sb-thread-a", "my-agent-sb-thread-b"}


@pytest.mark.parametrize("thread_id", [None, "../etc", "a b", "x" * 65])
def test_bad_or_missing_thread_is_error_without_docker(
    sandbox: sb.DockerSandbox, docker: FakeDocker, thread_id: str | None
) -> None:
    result = _in_run(lambda: sandbox.execute("true"), thread_id)
    assert result.exit_code is None
    assert result.output.startswith("Error:")
    assert docker.calls == []


def test_outside_run_is_error(sandbox: sb.DockerSandbox, docker: FakeDocker) -> None:
    result = sandbox.execute("true")
    assert result.exit_code is None
    assert docker.calls == []


def test_timeout_is_capped(sandbox: sb.DockerSandbox, docker: FakeDocker) -> None:
    _in_run(lambda: sandbox.execute("sleep 9999", timeout=9999))
    exec_args = docker.calls[-1]
    assert exec_args[exec_args.index("KILL") + 1] == str(sb.MAX_TIMEOUT)


def test_killed_command_says_why(sandbox: sb.DockerSandbox, docker: FakeDocker) -> None:
    docker.exec_replies = [subprocess.CompletedProcess([], 137, b"", b"")]
    result = _in_run(lambda: sandbox.execute("sleep 100"))
    assert result.exit_code == 137
    assert "dihentikan" in result.output


def test_long_output_is_truncated(
    sandbox: sb.DockerSandbox, docker: FakeDocker
) -> None:
    docker.exec_replies = [
        subprocess.CompletedProcess([], 0, b"x" * (sb.MAX_OUTPUT_CHARS + 500), b"")
    ]
    result = _in_run(lambda: sandbox.execute("yes x"))
    assert result.truncated is True
    assert len(result.output) < sb.MAX_OUTPUT_CHARS + 200


def test_container_recreated_once_when_gone(
    sandbox: sb.DockerSandbox, docker: FakeDocker
) -> None:
    _in_run(lambda: sandbox.execute("true"))
    docker.created.clear()
    docker.exec_replies = [
        subprocess.CompletedProcess([], 1, b"", b"Error: No such container: x")
    ]
    result = _in_run(lambda: sandbox.execute("echo lagi"))
    assert docker.verbs() == [
        "inspect",
        "run",
        "exec",
        "exec",
        "inspect",
        "run",
        "exec",
    ]
    assert result.exit_code == 0


def test_upload_and_download_go_through_container(
    sandbox: sb.DockerSandbox, docker: FakeDocker
) -> None:
    [up] = _in_run(lambda: sandbox.upload_files([("/workspace/a.txt", b"isi")]))
    assert up.error is None
    assert docker.stdin[-1] == b"isi"
    assert docker.calls[-1][-1] == "/workspace/a.txt"

    docker.exec_replies = [subprocess.CompletedProcess([], 0, b"isi", b"")]
    [down] = _in_run(lambda: sandbox.download_files(["/workspace/a.txt"]))
    assert (down.content, down.error) == (b"isi", None)

    docker.exec_replies = [
        subprocess.CompletedProcess([], 1, b"", b"head: cannot open: No such file")
    ]
    [missing] = _in_run(lambda: sandbox.download_files(["/workspace/b.txt"]))
    assert (missing.content, missing.error) == (None, "file_not_found")

    [relative] = _in_run(lambda: sandbox.upload_files([("a.txt", b"x")]))
    assert relative.error == "invalid_path"


def test_remove_all_only_touches_sandbox_containers(
    sandbox: sb.DockerSandbox, docker: FakeDocker
) -> None:
    def runner(args: list[str], stdin: bytes | None, timeout: float) -> Any:
        docker.calls.append(args)
        out = b"abc\ndef\n" if args[1] == "ps" else b""
        return subprocess.CompletedProcess(args, 0, out, b"")

    sandbox._run = runner  # type: ignore[assignment]
    assert sandbox.remove_all() == 2
    assert "label=my-agent.sandbox=1" in docker.calls[0]
    assert docker.calls[1] == ["docker", "rm", "-f", "abc", "def"]


def test_sandbox_from_env(monkeypatch: pytest.MonkeyPatch, docker: FakeDocker) -> None:
    monkeypatch.setenv("SANDBOX", "off")
    assert sb.sandbox_from_env(docker) is None
    assert docker.calls == []

    monkeypatch.setenv("SANDBOX", "docker")
    monkeypatch.setattr(sb.shutil, "which", lambda _: "/usr/bin/docker")

    def no_image(args: list[str], stdin: bytes | None, timeout: float) -> Any:
        return subprocess.CompletedProcess(args, 1, b"", b"No such image")

    assert sb.sandbox_from_env(no_image) is None
    assert isinstance(sb.sandbox_from_env(docker), sb.DockerSandbox)


# --- file workspace dari sisi server ----------------------------------------------


def test_workspace_listing_and_reading_skip_symlinks(tmp_path: Path) -> None:
    root = tmp_path / THREAD
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "a.txt").write_text("aman")
    (root / "__pycache__").mkdir()
    (root / "__pycache__" / "x.pyc").write_bytes(b"\0")
    secret = tmp_path / "rahasia.txt"
    secret.write_text("jangan")
    (root / "link.txt").symlink_to(secret)
    (root / "linkdir").symlink_to(tmp_path)

    paths = [p for p, _ in sb.list_workspace_files(root)]
    assert paths == ["/workspace/sub/a.txt"]

    assert sb.read_workspace_file(root, "/workspace/sub/a.txt") == b"aman"
    for bad in [
        "/workspace/link.txt",
        "/workspace/linkdir/rahasia.txt",
        "/workspace/../rahasia.txt",
        "/workspace/sub",
        "/etc/passwd",
        "/workspace/",
    ]:
        assert sb.read_workspace_file(root, bad) is None, bad
    assert sb.list_workspace_files(tmp_path / "tidak-ada") == []


# --- agent ---------------------------------------------------------------------------


class RecordingSandbox(BaseSandbox):
    """Sandbox palsu untuk agent: mencatat perintah, tidak menjalankan apa pun."""

    def __init__(self) -> None:
        self.commands: list[str] = []

    @property
    def id(self) -> str:
        return "fake"

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        self.commands.append(command)
        return ExecuteResponse(output="42\n", exit_code=0)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[Any]:
        raise NotImplementedError

    def download_files(self, paths: list[str]) -> list[Any]:
        raise NotImplementedError


def _execute_call(command: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {"name": "execute", "args": {"command": command}, "id": "call-exec"}
        ],
    )


def _sandbox_agent(sandbox: RecordingSandbox) -> Any:
    model = scripted(
        [_execute_call("python3 -c 'print(6*7)'"), AIMessage("Hasilnya 42.")]
    )
    return agent_module.build_agent(
        model=model,
        checkpointer=InMemorySaver(),
        store=InMemoryStore(),
        sandbox=sandbox,
    )


RUN = {
    "config": {"configurable": {"thread_id": THREAD}},
    "context": agent_module.Context(user_id="user-a"),
}
ASK = {"messages": [{"role": "user", "content": "Hitung 6*7 pakai Python"}]}


def test_execute_waits_for_approval_then_runs() -> None:
    sandbox = RecordingSandbox()
    agent = _sandbox_agent(sandbox)
    first = agent.invoke(ASK, **RUN)
    [interrupt] = first["__interrupt__"]
    [request] = interrupt.value["action_requests"]
    assert request["name"] == "execute"
    assert sandbox.commands == [], "belum disetujui, belum boleh jalan"

    done = agent.invoke(Command(resume={"decisions": [{"type": "approve"}]}), **RUN)
    assert sandbox.commands == ["python3 -c 'print(6*7)'"]
    tool_results = [m for m in done["messages"] if m.type == "tool"]
    assert "42" in str(tool_results[-1].content)


def test_rejected_execute_never_runs() -> None:
    sandbox = RecordingSandbox()
    agent = _sandbox_agent(sandbox)
    agent.invoke(ASK, **RUN)
    agent.invoke(Command(resume={"decisions": [{"type": "reject"}]}), **RUN)
    assert sandbox.commands == []


def test_execute_offered_only_with_sandbox() -> None:
    plain = scripted([AIMessage("Halo.")])
    agent_module.build_agent(
        model=plain, checkpointer=InMemorySaver(), store=InMemoryStore()
    ).invoke({"messages": [{"role": "user", "content": "hai"}]}, **RUN)
    assert "write_file" in plain.bound_tools
    assert "execute" not in plain.bound_tools

    with_sandbox = scripted([AIMessage("Halo.")])
    agent_module.build_agent(
        model=with_sandbox,
        checkpointer=InMemorySaver(),
        store=InMemoryStore(),
        sandbox=RecordingSandbox(),
    ).invoke({"messages": [{"role": "user", "content": "hai"}]}, **RUN)
    assert "execute" in with_sandbox.bound_tools


def test_memory_and_skills_rules_still_apply_with_sandbox() -> None:
    store = InMemoryStore()
    model = scripted(
        [
            write_call("/skills/x/SKILL.md", "isi"),
            write_call("/memories/.env", "KEY=x"),
            write_call("/memories/profil.md", "- suka bullet"),
            AIMessage("Oke."),
        ]
    )
    agent = agent_module.build_agent(
        model=model,
        checkpointer=InMemorySaver(),
        store=store,
        sandbox=RecordingSandbox(),
    )
    first = agent.invoke(ASK, **RUN)
    tool_results = [m for m in first["messages"] if m.type == "tool"]
    # /skills/ dan .env ditolak tanpa ditanya; tulis memory tetap minta izin.
    assert len(tool_results) == 2
    assert all(
        m.status == "error" or "denied" in str(m.content).lower() for m in tool_results
    )
    [interrupt] = first["__interrupt__"]
    assert (
        interrupt.value["action_requests"][0]["args"]["file_path"]
        == "/memories/profil.md"
    )
    assert store.search(("memories", "user-a")) == []
