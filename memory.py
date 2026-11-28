"""Backend file agent: workspace per thread, memory per user, skills hanya-baca.

- `/memories/`: memory jangka panjang, disimpan per user di LangGraph store (PRD #8).
- `/skills/`: folder `skills/` di repo, hanya-baca (lewat permission).
- Sisanya (workspace) di state thread dan hilang bersama thread-nya.
Lihat docs/architecture.md bagian 6.4 dan 6.5.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from deepagents import FilesystemPermission
from deepagents.backends import (
    CompositeBackend,
    FilesystemBackend,
    StateBackend,
    StoreBackend,
)
from langgraph.runtime import Runtime

HERE = Path(__file__).resolve().parent
SKILLS_DIR = HERE / "skills"
SKILLS_ROUTE = "/skills/"
MEMORY_ROUTE = "/memories/"
PROFILE_PATH = "/memories/profil.md"
NAMESPACE_ROOT = "memories"


class MissingUserIdError(ValueError):
    """Run tanpa `user_id` tidak boleh menyentuh memory (tidak ada namespace bersama)."""


def memory_namespace(rt: Runtime[Any] | None) -> tuple[str, ...]:
    """Namespace store untuk memory milik satu user: `("memories", user_id)`.

    Sengaja error kalau `user_id` kosong. Fallback ke namespace bersama akan
    mencampur memory semua user.
    """
    context = getattr(rt, "context", None)
    user_id = getattr(context, "user_id", None)
    if not isinstance(user_id, str) or not user_id.strip():
        msg = (
            "Memory butuh user_id. Jalankan agent dengan context, misalnya "
            "agent.invoke(..., context=Context(user_id='user-123'))."
        )
        raise MissingUserIdError(msg)
    return (NAMESPACE_ROOT, user_id.strip())


def build_backend() -> CompositeBackend:
    """Workspace di state thread, `/memories/` ke store per user, `/skills/` ke folder repo."""
    return CompositeBackend(
        default=StateBackend(),
        routes={
            MEMORY_ROUTE: StoreBackend(namespace=memory_namespace),
            # virtual_mode=True: path dikunci di dalam folder skills/ (tidak bisa ../).
            SKILLS_ROUTE: FilesystemBackend(root_dir=SKILLS_DIR, virtual_mode=True),
        },
    )


# Aturan dicek berurutan, yang pertama cocok dipakai.
FILE_PERMISSIONS = [
    # File rahasia tidak boleh dibaca/ditulis di route mana pun (PRD #13, kasus #9).
    FilesystemPermission(
        operations=["read", "write"], paths=["/**/.env", "/**/.env.*"], mode="deny"
    ),
    # Skills ikut kode; agent hanya boleh membaca.
    FilesystemPermission(
        operations=["write"], paths=[f"{SKILLS_ROUTE}**"], mode="deny"
    ),
    # Tulis/edit memory selalu minta izin user dulu (PRD #8), supaya memory
    # tidak bisa diracuni diam-diam, misalnya lewat instruksi di dalam file.
    FilesystemPermission(
        operations=["write"], paths=[f"{MEMORY_ROUTE}**"], mode="interrupt"
    ),
]
