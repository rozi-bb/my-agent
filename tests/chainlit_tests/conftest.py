"""Tes UI Chainlit. Hanya jalan di venv `.venv-chainlit`: `make test-chainlit`."""

import importlib.util
import os
from collections.abc import Iterator

import pytest
from langsmith import tracing_context

# Venv utama tidak punya `chainlit` (bentrok dependency), jadi folder ini dilewati.
if importlib.util.find_spec("chainlit") is None:
    collect_ignore_glob = ["test_*.py"]

# Kunci token palsu khusus tes, supaya import `serve.py` tidak membuat file di data/.
os.environ.setdefault("CHAINLIT_AUTH_SECRET", "kunci-palsu-untuk-tes-chainlit")


@pytest.fixture(autouse=True)
def no_tracing() -> Iterator[None]:
    """Tanpa trace ke LangSmith: tracing ikut memanggil model palsu dan menghabiskan naskahnya."""
    with tracing_context(enabled=False):
        yield
