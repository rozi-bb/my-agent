"""Server UI Chainlit: `make chainlit` → http://localhost:8200

Sengaja TIDAK lewat `chainlit run`: perintah itu memasang `nest_asyncio`, yang di
Python 3.14 merusak `asyncio.timeout` (dipakai pool Postgres dan batas 5 menit run).
Di sini Chainlit dipasang ke FastAPI dengan `mount_chainlit` (cara resmi Chainlit),
dan uvicorn menjalankannya seperti biasa.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from chainlit.utils import mount_chainlit
from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from ui_chainlit import services
from ui_chainlit.secret import ensure_auth_secret

HERE = Path(__file__).resolve().parent
PATH = "/chat"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Lifespan Chainlit tidak jalan kalau di-mount, jadi agent + database dibuka di sini.
    await services.start()
    try:
        yield
    finally:
        await services.stop()


app = FastAPI(title="my-agent (Chainlit)", lifespan=lifespan)


@app.get("/", include_in_schema=False)
async def root() -> RedirectResponse:
    return RedirectResponse(PATH)


# Chainlit menolak start kalau login aktif tanpa kunci token.
ensure_auth_secret()
mount_chainlit(app=app, target=str(HERE / "app.py"), path=PATH)
