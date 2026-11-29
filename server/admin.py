"""Perintah admin. Dijalankan di terminal server, bukan lewat web.

    uv run python -m server.admin set-password teman@contoh.com

Membuat akun kalau belum ada, mengisi password acak baru, mengeluarkan akun itu dari
semua perangkat, lalu menampilkan password SEKALI di terminal. Kirim ke temannya lewat
jalur pribadi. Password tidak disimpan di file mana pun, hanya hash-nya di database.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys

from dotenv import load_dotenv

from server import auth, db


async def set_password(pool: db.Pool, email: str) -> tuple[db.User, str]:
    """Isi password acak baru untuk `email`. Mengembalikan user dan password-nya."""
    password = auth.new_password()
    user = await db.set_password_hash(pool, email, auth.hash_password(password))
    await db.delete_user_sessions(pool, user.id)
    return user, password


# Cukup untuk menangkap salah ketik / contoh yang tersalin (mis. "EMAILMU"), bukan validasi RFC.
EMAIL_PATTERN = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def looks_like_email(email: str) -> bool:
    return EMAIL_PATTERN.fullmatch(db.normalize_email(email)) is not None


async def _set_password_cli(email: str) -> int:
    if not looks_like_email(email):
        print(
            f"Gagal: {email!r} bukan alamat email. Contoh: "
            "uv run python -m server.admin set-password nama@gmail.com",
            file=sys.stderr,
        )
        return 2
    if not auth.is_allowed(email):
        print(
            f"Peringatan: {db.normalize_email(email)} belum ada di ALLOWED_EMAILS, "
            "jadi belum bisa login sampai ditambahkan.",
            file=sys.stderr,
        )
    async with db.open_postgres() as storage:
        assert storage.pool is not None
        user, password = await set_password(storage.pool, email)
    print(f"Akun : {user.email}")
    print(f"Password baru (hanya ditampilkan sekali): {password}")
    print(
        "Catatan: server membaca ALLOWED_EMAILS saat start. Kalau .env baru diubah, "
        "restart `make server` dulu (Ctrl+C lalu jalankan lagi)."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(prog="python -m server.admin")
    commands = parser.add_subparsers(dest="command", required=True)
    set_pw = commands.add_parser("set-password", help="buat akun / reset password")
    set_pw.add_argument("email")
    args = parser.parse_args(argv)
    if args.command == "set-password":
        return asyncio.run(_set_password_cli(args.email))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
