"""Middleware: kasih tahu agent tanggal hari ini.

Tanpa ini model memakai tahun dari data latihannya. Contoh nyata (kasus #7, 29 Nov 2026):
"juara Liga Champions musim ini" dicari sebagai "musim 2024/2025" dan dijawab PSG 2025.

Tanggal ditempel di BELAKANG system prompt, supaya awal prompt tetap sama tiap hari
dan prefix cache provider (yang bikin murah) tetap kena.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import SystemMessage

TIMEZONE = "Asia/Jakarta"
MONTHS = (
    "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
)  # fmt: skip
DAYS = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")


def today_note(now: datetime) -> str:
    date = f"{DAYS[now.weekday()]}, {now.day} {MONTHS[now.month - 1]} {now.year}"
    return (
        f"Tanggal hari ini: {date} (WIB). Pakai tanggal ini untuk kata seperti "
        '"sekarang", "terbaru", "musim ini", atau "tahun ini", dan tulis tahunnya di '
        "kata kunci pencarian. Data latihanmu bisa jadi lebih lama dari tanggal ini."
    )


class TodayMiddleware(AgentMiddleware):
    """Tambahkan tanggal hari ini di akhir system prompt tiap panggilan model."""

    def __init__(
        self, timezone: str = TIMEZONE, now: Callable[[], datetime] | None = None
    ) -> None:
        super().__init__()
        self._tz = ZoneInfo(timezone)
        self._now = now or (lambda: datetime.now(self._tz))

    def _with_date(self, request: ModelRequest) -> ModelRequest:
        note = today_note(self._now())
        content: Any = request.system_message.content if request.system_message else ""
        if isinstance(content, list):
            new_content: Any = [*content, {"type": "text", "text": note}]
        else:
            new_content = f"{content}\n\n{note}" if content else note
        return request.override(system_message=SystemMessage(content=new_content))

    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        return handler(self._with_date(request))

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        return await handler(self._with_date(request))
