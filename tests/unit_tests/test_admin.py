"""Unit test perintah admin (tanpa Postgres)."""

from __future__ import annotations

import pytest

from server import admin, db


@pytest.mark.parametrize(
    "email", ["EMAILMU", "nama@", "@gmail.com", "nama gmail.com", "a@b"]
)
def test_set_password_rejects_non_email_without_touching_db(
    email: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_db() -> None:
        raise AssertionError("database tidak boleh disentuh")

    monkeypatch.setattr(db, "open_postgres", no_db)
    assert admin.main(["set-password", email]) == 2
    assert "bukan alamat email" in capsys.readouterr().err


@pytest.mark.parametrize("email", ["nama@gmail.com", " Nama.Belakang+x@Contoh.co.id "])
def test_real_emails_pass_format_check(email: str) -> None:
    assert admin.looks_like_email(email)
