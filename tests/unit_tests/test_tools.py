"""Unit test tools buatan sendiri, pakai HTTP palsu (tanpa internet)."""

from __future__ import annotations

import json
import socket
from typing import Any

import httpx
import pytest

from tools import fetch_url as fetch_module
from tools import web_search as search_module

# --- web_search -------------------------------------------------------------------


def _tavily(handler: Any) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def test_search_sends_query_and_key_and_trims_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-palsu")
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "results": [
                    {"title": "A", "url": "https://a.test", "content": "x " * 1000},
                    {"title": "tanpa url", "url": "", "content": "dibuang"},
                ]
            },
        )

    results = search_module.search_tavily("juara UCL", 50, transport=_tavily(handler))
    assert seen["auth"] == "Bearer tvly-palsu"
    assert seen["body"]["query"] == "juara UCL"
    assert seen["body"]["max_results"] == search_module.MAX_RESULTS
    assert [r["url"] for r in results] == ["https://a.test"]
    assert len(results[0]["snippet"]) <= search_module.SNIPPET_CHARS


def test_search_without_key_is_friendly_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    out = search_module.web_search.invoke({"query": "apa saja"})
    assert out.startswith("Pencarian gagal")
    # Detail konfigurasi hanya di log developer, tidak sampai ke model/user.
    assert "TAVILY_API_KEY" not in out
    assert "TAVILY_API_KEY" in caplog.text


def test_search_http_error_does_not_leak_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-rahasia-sekali")
    with pytest.raises(search_module.SearchError) as err:
        search_module.search_tavily(
            "x", transport=_tavily(lambda r: httpx.Response(401, json={}))
        )
    assert "401" in str(err.value)
    assert "tvly-rahasia-sekali" not in str(err.value)


def test_search_result_format_lists_urls_and_marks_data() -> None:
    text = search_module.format_results(
        "q", [{"title": "Judul", "url": "https://a.test", "snippet": "isi"}]
    )
    assert "URL: https://a.test" in text
    assert "DATA" in text
    assert "Tidak ada hasil" in search_module.format_results("q", [])


def test_tool_schema_is_simple() -> None:
    assert search_module.web_search.name == "web_search"
    assert set(search_module.web_search.args) == {"query", "max_results"}
    assert set(fetch_module.fetch_url.args) == {"url"}


# --- fetch_url ---------------------------------------------------------------------


def _resolver(mapping: dict[str, str]) -> Any:
    def resolve(host: str, port: int, **_: Any) -> list[Any]:
        if host not in mapping:
            raise socket.gaierror("tidak ada")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (mapping[host], port))]

    return resolve


PUBLIC = _resolver({"contoh.test": "93.184.216.34", "lain.test": "93.184.216.35"})


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://contoh.test/x",
        "http://contoh.test:2024/",
        "http://tidak-ada.test/",
    ],
)
def test_rejects_non_public_or_odd_urls(url: str) -> None:
    with pytest.raises(fetch_module.FetchError):
        fetch_module.check_public_url(url, PUBLIC)


@pytest.mark.parametrize(
    "ip", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1"]
)
def test_rejects_internal_addresses(ip: str) -> None:
    with pytest.raises(fetch_module.FetchError, match="internal"):
        fetch_module.check_public_url(
            "http://jebakan.test/", _resolver({"jebakan.test": ip})
        )


def test_extracts_text_without_scripts() -> None:
    html = (
        "<html><head><title> Judul  Halaman </title><style>.x{}</style></head>"
        "<body><script>alert(1)</script><h1>Kepala</h1><p>Paragraf &amp; isi.</p></body></html>"
    )
    title, text = fetch_module.html_to_text(html)
    assert title == "Judul Halaman"
    assert text.splitlines() == ["Kepala", "Paragraf & isi."]
    assert "alert" not in text


def test_fetch_follows_redirect_but_rechecks_target() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "contoh.test":
            return httpx.Response(302, headers={"location": "http://jebakan.test/"})
        return httpx.Response(200, text="rahasia")

    resolver = _resolver({"contoh.test": "93.184.216.34", "jebakan.test": "10.0.0.1"})
    with pytest.raises(fetch_module.FetchError, match="internal"):
        fetch_module.fetch_text(
            "http://contoh.test/",
            transport=httpx.MockTransport(handler),
            resolver=resolver,
        )


def test_fetch_caps_size_and_rejects_pdf() -> None:
    big = "a" * (fetch_module.MAX_BYTES + 10)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/pdf":
            return httpx.Response(200, headers={"content-type": "application/pdf"})
        return httpx.Response(200, text=big, headers={"content-type": "text/plain"})

    transport = httpx.MockTransport(handler)
    _, _, text = fetch_module.fetch_text(
        "http://contoh.test/", transport=transport, resolver=PUBLIC
    )
    assert len(text) == fetch_module.MAX_BYTES
    with pytest.raises(fetch_module.FetchError, match="pdf"):
        fetch_module.fetch_text(
            "http://contoh.test/pdf", transport=transport, resolver=PUBLIC
        )


def test_fetch_tool_truncates_and_marks_data(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        fetch_module,
        "fetch_text",
        lambda url: (url, "Judul", "b" * (fetch_module.MAX_CHARS + 5)),
    )
    out = fetch_module.fetch_url.invoke({"url": "https://contoh.test"})
    assert "[... dipotong ...]" in out
    assert "DATA" in out


def test_fetch_tool_reports_errors_as_text() -> None:
    out = fetch_module.fetch_url.invoke({"url": "file:///etc/passwd"})
    assert out.startswith("Gagal membuka")
