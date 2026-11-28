"""Setup bersama untuk semua test."""

import os
from pathlib import Path

import pytest
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]

# Key asli (kalau ada) dibaca dari .env untuk integration test. Env yang sudah ada tidak ditimpa.
load_dotenv(ROOT / ".env")

# Dicatat SEBELUM diisi nilai palsu, supaya integration test tahu ada key asli atau tidak.
HAS_LLM_KEY = bool(os.getenv("DEEPSEEK_API_KEY"))

# Unit test tidak memanggil API, tapi ChatDeepSeek menolak dibuat tanpa key.
# Nilai palsu ini hanya supaya agent.py bisa di-import; bukan key sungguhan.
# Tidak pakai setdefault: baris `DEEPSEEK_API_KEY=` kosong di .env tetap dianggap "ada".
if not HAS_LLM_KEY:
    os.environ["DEEPSEEK_API_KEY"] = "dummy-untuk-unit-test"


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    if HAS_LLM_KEY:
        return
    skip = pytest.mark.skip(reason="DEEPSEEK_API_KEY belum diisi di .env")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"
