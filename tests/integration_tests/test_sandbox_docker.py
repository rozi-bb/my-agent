"""Sandbox dengan Docker asli (tanpa LLM). Jalankan: `make sandbox` lalu `make test-sandbox`."""

from __future__ import annotations

import os
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from langchain_core.runnables import RunnableLambda

from sandbox import docker_sandbox as sb

pytestmark = pytest.mark.sandbox


@pytest.fixture
def sandbox(tmp_path: Path) -> Iterator[sb.DockerSandbox]:
    found = subprocess.run(
        ["docker", "image", "inspect", sb.IMAGE], capture_output=True, check=False
    )
    if found.returncode != 0:
        pytest.skip("image sandbox belum ada, jalankan `make sandbox`")
    box = sb.DockerSandbox(workspaces_dir=tmp_path)
    yield box
    box.remove_all()


@pytest.fixture
def thread_id() -> str:
    return f"test-{uuid.uuid4().hex[:12]}"


def _in(thread_id: str, fn: Any) -> Any:
    return RunnableLambda(lambda _: fn()).invoke(
        None, config={"configurable": {"thread_id": thread_id}}
    )


def test_runs_python_and_shares_files_with_file_tools(
    sandbox: sb.DockerSandbox, thread_id: str, tmp_path: Path
) -> None:
    write = _in(
        thread_id, lambda: sandbox.write("/workspace/hitung.py", "print(6 * 7)\n")
    )
    assert write.error is None
    result = _in(
        thread_id,
        lambda: sandbox.execute("python3 hitung.py > hasil.txt && cat hasil.txt"),
    )
    assert (result.output.strip(), result.exit_code) == ("42", 0)

    read = _in(thread_id, lambda: sandbox.read("/workspace/hasil.txt"))
    assert "42" in str(read.file_data)
    # Isi /workspace = folder di laptop, jadi tetap ada walaupun container dihapus.
    assert (tmp_path / thread_id / "hasil.txt").read_text().strip() == "42"
    sandbox.remove_all()
    again = _in(thread_id, lambda: sandbox.execute("cat hasil.txt"))
    assert again.output.strip() == "42"


def test_isolation(sandbox: sb.DockerSandbox, thread_id: str) -> None:
    def run(command: str) -> Any:
        return _in(thread_id, lambda: sandbox.execute(command))

    assert run("id -u").output.strip() == "1000"
    # Tanpa jaringan sama sekali (internet maupun laptop).
    net = run(
        "python3 -c \"import socket; socket.create_connection(('1.1.1.1', 53), 3)\""
    )
    assert net.exit_code != 0
    # Hanya /workspace dan /tmp yang bisa ditulis.
    assert run("touch /etc/x").exit_code != 0
    assert run("touch /tmp/x && touch /workspace/x").exit_code == 0
    # Env server (key, DATABASE_URL) tidak ikut masuk.
    env_names = {line.split("=", 1)[0] for line in run("env").output.splitlines()}
    for name in os.environ:
        if any(
            word in name for word in ("KEY", "TOKEN", "SECRET", "PASSWORD", "DATABASE")
        ):
            assert name not in env_names, name


def test_threads_do_not_see_each_other(sandbox: sb.DockerSandbox) -> None:
    a, b = f"test-a-{uuid.uuid4().hex[:8]}", f"test-b-{uuid.uuid4().hex[:8]}"
    _in(a, lambda: sandbox.execute("echo rahasia-a > punya-a.txt"))
    seen = _in(b, lambda: sandbox.execute("ls /workspace; cat /workspace/punya-a.txt"))
    assert "rahasia-a" not in seen.output
    assert seen.exit_code != 0


def test_timeout_kills_command(sandbox: sb.DockerSandbox, thread_id: str) -> None:
    result = _in(thread_id, lambda: sandbox.execute("sleep 30", timeout=2))
    assert result.exit_code == 137
    assert "dihentikan" in result.output
