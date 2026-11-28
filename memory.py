"""Memory jangka panjang: file di `/memories/` disimpan per user di LangGraph store.

Sisa file (workspace) tetap di state thread dan hilang bersama thread-nya.
Lihat docs/architecture.md bagian 6.4 dan PRD #8.
"""

from __future__ import annotations

from typing import Any

from deepagents import FilesystemPermission
from deepagents.backends import CompositeBackend, StateBackend, StoreBackend
from langgraph.runtime import Runtime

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
    """Workspace di state thread, `/memories/` ke store per user."""
    return CompositeBackend(
        default=StateBackend(),
        routes={MEMORY_ROUTE: StoreBackend(namespace=memory_namespace)},
    )


# Tulis/edit memory selalu minta izin user dulu (PRD #8), supaya memory
# tidak bisa diracuni diam-diam, misalnya lewat instruksi di dalam file.
MEMORY_PERMISSIONS = [
    FilesystemPermission(
        operations=["write"], paths=[f"{MEMORY_ROUTE}**"], mode="interrupt"
    ),
]
