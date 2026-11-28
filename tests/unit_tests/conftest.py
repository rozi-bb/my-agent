"""Setup khusus unit test."""

from collections.abc import Iterator

import pytest
from langsmith import tracing_context


@pytest.fixture(autouse=True)
def no_tracing() -> Iterator[None]:
    """Unit test tidak boleh mengirim trace ke LangSmith, walaupun `.env` menyalakannya."""
    with tracing_context(enabled=False):
        yield
