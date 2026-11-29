"""Login Tahap 2: hanya email undangan (allowlist teman) + password.

- Allowlist: env `ALLOWED_EMAILS` (dipisah koma). Email dihapus dari sini → langsung
  tidak bisa login, dan sesi yang masih ada ikut ditolak.
- Password dibuat admin lewat `uv run python -m server.admin set-password EMAIL`, lalu
  dikirim ke temannya. Disimpan sebagai hash scrypt (bawaan Python), bukan teks asli.
- Sesi: token acak di cookie HttpOnly. Database hanya menyimpan hash token-nya, jadi
  logout benar-benar mematikan sesi (beda dengan cookie bertanda tangan yang tetap
  berlaku sampai kedaluwarsa).
- `SameSite=Lax` mencegah situs lain mengirim POST dengan cookie user (CSRF).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import os
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from server import db

SESSION_COOKIE = "my_agent_session"
SESSION_TTL = timedelta(days=30)

# Parameter scrypt: ±50 ms per tebakan di laptop, berat untuk brute force.
SCRYPT_N, SCRYPT_R, SCRYPT_P, SCRYPT_LEN = 2**14, 8, 1, 32

# Pesan sama untuk email tidak diundang dan password salah, supaya orang luar
# tidak bisa menebak email siapa saja yang terdaftar.
LOGIN_FAILED = "Email atau password salah"
NOT_LOGGED_IN = "Belum login"


# --- password -----------------------------------------------------------------------


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode(),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_LEN,
    )
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, digest = stored.split("$")
        if algo != "scrypt":
            return False
        expected = _unb64(digest)
        actual = hashlib.scrypt(
            password.encode(),
            salt=_unb64(salt),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


# Dipakai saat email tidak dikenal, supaya waktu responsnya sama dengan password salah.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def new_password() -> str:
    """Password acak untuk teman (±96 bit, tidak mungkin ditebak)."""
    return secrets.token_urlsafe(12)


# --- allowlist, token, cookie ---------------------------------------------------------


def allowed_emails() -> frozenset[str]:
    raw = os.getenv("ALLOWED_EMAILS", "")
    return frozenset(e for e in (db.normalize_email(x) for x in raw.split(",")) if e)


def is_allowed(email: str) -> bool:
    return db.normalize_email(email) in allowed_emails()


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def cookie_secure() -> bool:
    """Cookie hanya dikirim lewat HTTPS, kecuali `COOKIE_SECURE=false` (laptop, http)."""
    return os.getenv("COOKIE_SECURE", "true").strip().lower() != "false"


# --- dependency + endpoint --------------------------------------------------------------


def require_pool(request: Request) -> db.Pool:
    """Pool database server, atau 503 kalau server jalan tanpa Postgres (unit test)."""
    storage = getattr(request.app.state, "storage", None)
    if storage is None or storage.pool is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Login butuh database")
    return storage.pool


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, detail)


async def current_user(request: Request) -> db.User:
    """Dependency untuk endpoint yang wajib login."""
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise _unauthorized(NOT_LOGGED_IN)
    user = await db.session_user(require_pool(request), token_hash(token))
    if user is None or not is_allowed(user.email):
        raise _unauthorized(NOT_LOGGED_IN)
    return user


CurrentUser = Annotated[db.User, Depends(current_user)]


class LoginRequest(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)


class Me(BaseModel):
    id: str
    email: str


router = APIRouter(prefix="/auth", tags=["auth"])
logger = logging.getLogger(__name__)


async def authenticate(pool: db.Pool, email: str, password: str) -> db.User | None:
    """User kalau email diundang dan password cocok, selain itu None.

    Dipakai endpoint `/auth/login` dan login UI Chainlit (`ui_chainlit/`).
    """
    found = await db.get_user_login(pool, email) if is_allowed(email) else None
    stored = found.password_hash if found and found.password_hash else _DUMMY_HASH
    # scrypt makan CPU ±50 ms; dijalankan di thread supaya request lain tidak tertahan.
    ok = await asyncio.to_thread(verify_password, password, stored)
    if found is None or not found.password_hash or not ok:
        # Alasan hanya di log server (browser tetap dapat pesan yang sama). Email
        # sengaja tidak ditulis ke log.
        if not is_allowed(email):
            reason = (
                "email tidak ada di ALLOWED_EMAILS. Kalau .env baru diubah, "
                "restart server (env dibaca saat start)"
            )
        elif found is None or not found.password_hash:
            reason = "akun belum dibuat (jalankan server.admin set-password)"
        else:
            reason = "password salah"
        logger.warning("Login ditolak: %s", reason)
        return None
    return found.user


@router.post("/login", status_code=status.HTTP_204_NO_CONTENT)
async def login(body: LoginRequest, request: Request, response: Response) -> None:
    pool = require_pool(request)
    user = await authenticate(pool, body.email, body.password)
    if user is None:
        raise _unauthorized(LOGIN_FAILED)

    token = new_session_token()
    expires = datetime.now(UTC) + SESSION_TTL
    await db.create_session(pool, user.id, token_hash(token), expires)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=int(SESSION_TTL.total_seconds()),
        httponly=True,
        secure=cookie_secure(),
        samesite="lax",
        path="/",
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, response: Response) -> None:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        await db.delete_session(require_pool(request), token_hash(token))
    response.delete_cookie(
        SESSION_COOKIE, path="/", httponly=True, secure=cookie_secure(), samesite="lax"
    )


@router.get("/me")
async def me(user: CurrentUser) -> Me:
    return Me(id=user.id, email=user.email)
