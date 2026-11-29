"""Sandbox Docker: satu container per thread, tempat tool `execute` dijalankan.

Cara kerja:
- Backend ini jadi backend default agent (lihat `memory.build_backend`), jadi file
  tools (`write_file`, `read_file`, `ls`, …) dan `execute` melihat isi yang sama:
  filesystem container. Folder kerja `/workspace` di container = folder
  `data/sandboxes/<thread_id>/` di laptop, jadi file tetap ada walaupun container
  dihapus atau server restart.
- Container dibuat saat pertama dipakai, diberi nama `my-agent-sb-<thread_id>`.
  Thread diambil dari config run (`configurable.thread_id`), jadi satu objek
  sandbox dipakai bersama semua thread dan subagent ikut memakai container thread-nya.
- Pengaman: tanpa jaringan, tanpa env/secret, bukan root, root filesystem hanya-baca,
  semua capability dibuang, RAM/CPU/jumlah proses dibatasi, tiap perintah ada batas
  waktu, output dipotong. Persetujuan user per perintah diatur di `agent.py`
  (`interrupt_on`).

Semua perintah ke Docker lewat CLI `docker` (tanpa dependency Python baru), dengan
argumen list (tidak lewat shell laptop). Perintah dari agent hanya dijalankan
oleh `sh` di DALAM container.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import stat
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

from deepagents.backends.protocol import (
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
)
from deepagents.backends.sandbox import BaseSandbox
from langgraph.config import get_config

log = logging.getLogger(__name__)

HERE = Path(__file__).resolve().parent
IMAGE = "my-agent-sandbox:1"
WORKDIR = "/workspace"
WORKSPACES_DIR = Path(
    os.getenv("SANDBOX_DIR") or HERE.parent / "data" / "sandboxes"
).resolve()
CONTAINER_PREFIX = "my-agent-sb-"
LABEL = "my-agent.sandbox"

DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 300
MAX_OUTPUT_CHARS = 30_000
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_LISTED_FILES = 500
# Jeda ekstra untuk CLI docker di luar batas `timeout` di dalam container.
DOCKER_GRACE = 15

LIMITS = {"memory": "512m", "cpus": "1", "pids": "256", "tmp": "64m"}

_THREAD_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_GONE = (b"No such container", b"is not running")

Runner = Callable[[list[str], bytes | None, float], subprocess.CompletedProcess[bytes]]


class SandboxError(RuntimeError):
    """Sandbox tidak bisa dipakai (Docker mati, thread tidak dikenal, …)."""


def run_docker(
    args: list[str], stdin: bytes | None, timeout: float
) -> subprocess.CompletedProcess[bytes]:
    """Jalankan CLI docker. Diganti runner palsu di unit test."""
    if stdin is None:
        # Jangan pernah menyambung stdin server ke `docker exec -i`.
        return subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    return subprocess.run(
        args, input=stdin, capture_output=True, timeout=timeout, check=False
    )


def container_name(thread_id: str) -> str:
    return CONTAINER_PREFIX + thread_id


def check_thread_id(thread_id: object) -> str:
    """Thread id dipakai di nama container dan nama folder, jadi formatnya dikunci."""
    if not isinstance(thread_id, str) or not _THREAD_ID.fullmatch(thread_id):
        msg = "Sandbox butuh thread_id (huruf, angka, '-' atau '_', maks 64)."
        raise SandboxError(msg)
    return thread_id


def current_thread_id() -> str:
    """Thread run yang sedang jalan, dari config LangGraph."""
    try:
        config = get_config()
    except RuntimeError as e:
        msg = "Sandbox hanya bisa dipakai di dalam run agent."
        raise SandboxError(msg) from e
    return check_thread_id((config.get("configurable") or {}).get("thread_id"))


class DockerSandbox(BaseSandbox):
    """Backend sandbox deepagents di atas container Docker per thread."""

    def __init__(
        self,
        workspaces_dir: Path = WORKSPACES_DIR,
        image: str = IMAGE,
        runner: Runner = run_docker,
        docker: str = "docker",
    ) -> None:
        self.workspaces_dir = workspaces_dir
        self.image = image
        self._run = runner
        self._docker = docker
        self._ready: set[str] = set()
        self._lock = threading.Lock()

    @property
    def id(self) -> str:
        return "docker"

    # --- container ---------------------------------------------------------------

    def _ensure(self, thread_id: str) -> str:
        """Pastikan container thread ini jalan. Dibuat kalau belum ada."""
        name = container_name(thread_id)
        with self._lock:
            if thread_id in self._ready:
                return name
            host_dir = self.workspaces_dir / thread_id
            host_dir.mkdir(parents=True, exist_ok=True)
            found = self._run(
                [self._docker, "inspect", "-f", "{{.State.Running}}", name], None, 30
            )
            if found.returncode == 0:
                if found.stdout.strip() != b"true":
                    self._checked([self._docker, "start", name])
            else:
                self._checked(self.run_args(thread_id, host_dir))
                log.info("sandbox dibuat untuk thread %s", thread_id)
            self._ready.add(thread_id)
        return name

    def run_args(self, thread_id: str, host_dir: Path) -> list[str]:
        """Argumen `docker run` untuk container baru (dipisah supaya bisa dites)."""
        return [
            self._docker, "run", "--detach", "--init",
            "--name", container_name(thread_id),
            "--label", f"{LABEL}=1",
            "--label", f"{LABEL}.thread={thread_id}",
            # Tanpa internet dan tanpa akses ke jaringan laptop (Postgres, server, …).
            "--network", "none",
            # Bukan root, tanpa capability, tidak bisa naik hak akses.
            "--user", "1000:1000",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            # Hanya /workspace dan /tmp yang bisa ditulis.
            "--read-only",
            "--tmpfs", f"/tmp:rw,nosuid,nodev,size={LIMITS['tmp']}",
            "--memory", LIMITS["memory"],
            "--memory-swap", LIMITS["memory"],
            "--cpus", LIMITS["cpus"],
            "--pids-limit", LIMITS["pids"],
            # Env sengaja kosong selain HOME: tidak ada key yang ikut masuk.
            "--env", "HOME=/tmp",
            "--volume", f"{host_dir}:{WORKDIR}",
            "--workdir", WORKDIR,
            self.image, "sleep", "infinity",
        ]  # fmt: skip

    def _checked(self, args: list[str]) -> None:
        result = self._run(args, None, 60)
        if result.returncode != 0:
            log.warning(
                "docker gagal: %s", result.stderr.decode(errors="replace")[:500]
            )
            msg = "Sandbox tidak bisa dinyalakan. Cek Docker jalan dan `make sandbox`."
            raise SandboxError(msg)

    def _exec(
        self, args: list[str], stdin: bytes | None, timeout: float
    ) -> subprocess.CompletedProcess[bytes]:
        """`docker exec` di container thread ini; dibuat ulang sekali kalau hilang."""
        thread_id = current_thread_id()
        for attempt in range(2):
            name = self._ensure(thread_id)
            result = self._run(
                [self._docker, "exec", "-i", "-w", WORKDIR, name, *args], stdin, timeout
            )
            if attempt == 0 and any(g in result.stderr for g in _GONE):
                with self._lock:
                    self._ready.discard(thread_id)
                continue
            return result
        return result

    def remove_all(self) -> int:
        """Hapus semua container sandbox (file di `data/sandboxes/` tetap ada)."""
        found = self._run(
            [self._docker, "ps", "-aq", "--filter", f"label={LABEL}=1"], None, 30
        )
        ids = found.stdout.decode().split()
        if ids:
            self._run([self._docker, "rm", "-f", *ids], None, 60)
        with self._lock:
            self._ready.clear()
        return len(ids)

    # --- protokol sandbox deepagents ----------------------------------------------

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        limit = max(1, min(timeout or DEFAULT_TIMEOUT, MAX_TIMEOUT))
        # `timeout` di dalam container membunuh perintahnya juga (bukan cuma CLI docker).
        # `exec 2>&1`: stdout + stderr digabung sesuai urutan keluarnya.
        args = [
            "timeout",
            "-s",
            "KILL",
            str(limit),
            "sh",
            "-c",
            "exec 2>&1\n" + command,
        ]
        try:
            result = self._exec(args, None, limit + DOCKER_GRACE)
        except subprocess.TimeoutExpired:
            return ExecuteResponse(
                output=f"Perintah dihentikan: lebih dari {limit} detik.", exit_code=124
            )
        except SandboxError as e:
            return ExecuteResponse(output=f"Error: {e}", exit_code=None)
        output = result.stdout.decode(errors="replace")
        if result.returncode == 137:
            output += (
                f"\n[dihentikan: lebih dari {limit} detik atau melebihi RAM "
                f"{LIMITS['memory']}]"
            )
        truncated = len(output) > MAX_OUTPUT_CHARS
        if truncated:
            output = (
                output[:MAX_OUTPUT_CHARS]
                + f"\n[output dipotong, total {len(output):,} karakter]"
            )
        return ExecuteResponse(
            output=output, exit_code=result.returncode, truncated=truncated
        )

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        script = 'mkdir -p "$(dirname "$1")" && cat > "$1"'
        responses = []
        for path, content in files:
            if not path.startswith("/"):
                responses.append(FileUploadResponse(path=path, error="invalid_path"))
                continue
            if len(content) > MAX_FILE_BYTES:
                responses.append(
                    FileUploadResponse(
                        path=path, error="file terlalu besar (maks 10 MB)"
                    )
                )
                continue
            try:
                result = self._exec(["sh", "-c", script, "sh", path], content, 60)
            except (SandboxError, subprocess.TimeoutExpired) as e:
                responses.append(FileUploadResponse(path=path, error=str(e)))
                continue
            responses.append(FileUploadResponse(path=path, error=_file_error(result)))
        return responses

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        # Exit 3 = folder. `head -c` membatasi ukuran supaya file raksasa tidak dibaca utuh.
        script = f'[ -d "$1" ] && exit 3; head -c {MAX_FILE_BYTES + 1} -- "$1"'
        responses = []
        for path in paths:
            if not path.startswith("/"):
                responses.append(FileDownloadResponse(path=path, error="invalid_path"))
                continue
            try:
                result = self._exec(["sh", "-c", script, "sh", path], None, 60)
            except (SandboxError, subprocess.TimeoutExpired) as e:
                responses.append(FileDownloadResponse(path=path, error=str(e)))
                continue
            if result.returncode == 3:
                error: str | None = "is_directory"
            elif len(result.stdout) > MAX_FILE_BYTES:
                error = "file terlalu besar (maks 10 MB)"
            else:
                error = _file_error(result)
            responses.append(
                FileDownloadResponse(
                    path=path, content=None if error else result.stdout, error=error
                )
            )
        return responses


def _file_error(result: subprocess.CompletedProcess[bytes]) -> str | None:
    if result.returncode == 0:
        return None
    stderr = result.stderr
    if b"No such file" in stderr:
        return "file_not_found"
    if b"Is a directory" in stderr:
        return "is_directory"
    if b"Permission denied" in stderr or b"Read-only" in stderr:
        return "permission_denied"
    return stderr.decode(errors="replace").strip()[:300] or "gagal"


def sandbox_from_env(
    runner: Runner = run_docker, *, cleanup: bool = True
) -> DockerSandbox | None:
    """Sandbox untuk server. `None` (agent tanpa `execute`) kalau dimatikan/tidak siap.

    `cleanup=False` dipakai UI Chainlit (`ui_chainlit/`): proses itu jalan berdampingan
    dengan `make server`, jadi tidak boleh menghapus container milik server.

    `SANDBOX=off` mematikan. Docker mati atau image belum di-build → peringatan di
    log, server tetap jalan tanpa `execute`.
    """
    if os.getenv("SANDBOX", "docker").lower() in {"off", "0", "false", "no"}:
        log.info("sandbox dimatikan (SANDBOX=off)")
        return None
    if shutil.which("docker") is None:
        log.warning("sandbox mati: perintah docker tidak ditemukan")
        return None
    try:
        found = runner(["docker", "image", "inspect", IMAGE], None, 30)
    except (OSError, subprocess.TimeoutExpired):
        found = None
    if found is None or found.returncode != 0:
        log.warning(
            "sandbox mati: Docker tidak jalan atau image belum ada (`make sandbox`)"
        )
        return None
    sandbox = DockerSandbox(runner=runner)
    # Sisa container dari server sebelumnya (misalnya mati mendadak).
    if cleanup:
        sandbox.remove_all()
    return sandbox


# --- akses file workspace dari sisi server (download di UI) ---------------------------
# Folder ini ditulis oleh kode di dalam container, jadi isinya tidak dipercaya:
# symlink tidak pernah diikuti (bisa menunjuk ke file mana pun di laptop).


def list_workspace_files(root: Path) -> list[tuple[str, os.stat_result]]:
    """File biasa di `root` (folder /workspace satu thread), path versi container."""
    if not root.is_dir() or root.is_symlink():
        return []
    found: list[tuple[str, os.stat_result]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames if d != "__pycache__" and not (here / d).is_symlink()
        )
        for name in sorted(filenames):
            info = (here / name).lstat()
            if stat.S_ISREG(info.st_mode):
                rel = (here / name).relative_to(root).as_posix()
                found.append((f"{WORKDIR}/{rel}", info))
                if len(found) >= MAX_LISTED_FILES:
                    return found
    return found


def read_workspace_file(root: Path, path: str) -> bytes | None:
    """Isi satu file workspace, atau `None` kalau tidak ada / bukan file biasa / symlink."""
    prefix = WORKDIR + "/"
    if not path.startswith(prefix):
        return None
    parts = path[len(prefix) :].split("/")
    if (
        any(p in {"", ".", ".."} for p in parts)
        or not root.is_dir()
        or root.is_symlink()
    ):
        return None
    nofollow = os.O_RDONLY | os.O_NOFOLLOW
    try:
        fd = os.open(root, nofollow | os.O_DIRECTORY)
    except OSError:
        return None
    try:
        # Buka per bagian path dengan O_NOFOLLOW: symlink di tengah jalan pun ditolak.
        for part in parts[:-1]:
            next_fd = os.open(part, nofollow | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        file_fd = os.open(parts[-1], nofollow, dir_fd=fd)
    except OSError:
        os.close(fd)
        return None
    os.close(fd)
    info = os.fstat(file_fd)
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
        os.close(file_fd)
        return None
    with os.fdopen(file_fd, "rb") as fh:
        return fh.read()
