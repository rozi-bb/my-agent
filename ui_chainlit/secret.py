"""Kunci penanda tangan token login Chainlit (JWT, env `CHAINLIT_AUTH_SECRET`)."""

from __future__ import annotations

import os
import secrets
from pathlib import Path

# Dibuat acak sekali, disimpan di data/ (tidak di-commit, hanya bisa dibaca pemilik).
SECRET_FILE = (
    Path(__file__).resolve().parent.parent / "data" / "chainlit" / "auth-secret"
)


def ensure_auth_secret(path: Path = SECRET_FILE) -> None:
    """Isi `CHAINLIT_AUTH_SECRET` dari file (dibuat kalau belum ada), kecuali sudah diisi env."""
    if os.environ.get("CHAINLIT_AUTH_SECRET"):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, secrets.token_urlsafe(48).encode())
        finally:
            os.close(fd)
    os.environ["CHAINLIT_AUTH_SECRET"] = path.read_text().strip()
