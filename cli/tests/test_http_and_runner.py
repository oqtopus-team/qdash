from __future__ import annotations

import io
import urllib.request
from http.client import HTTPMessage

import pytest

from qdash_cli.infra import http
from qdash_cli.infra.runner import SubprocessRunner


class _Response(io.BytesIO):
    status = 200


def _serve(monkeypatch, body: bytes, status: int = 200) -> list[urllib.request.Request]:
    seen: list[urllib.request.Request] = []

    class Opener:
        def open(self, request, timeout):
            seen.append(request)
            response = _Response(body)
            response.status = status
            return response

    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: Opener())
    return seen


def test_fetch_json_parses_and_identifies_itself(monkeypatch):
    seen = _serve(monkeypatch, b'{"tag_name": "v1.0.0"}')
    assert http.fetch_json("https://example.test/x") == {"tag_name": "v1.0.0"}
    assert str(seen[0].get_header("User-agent")).startswith("qdash-cli/")


@pytest.mark.parametrize(("body", "status"), [(b"not json", 200), (b"{}", 404)])
def test_fetch_json_returns_none_on_bad_answers(monkeypatch, body, status):
    _serve(monkeypatch, body, status)
    assert http.fetch_json("https://example.test/x") is None


def test_fetch_json_refuses_plain_http(monkeypatch):
    seen = _serve(monkeypatch, b"{}")
    assert http.fetch_json("http://example.test/x") is None
    assert seen == []


def test_fetch_json_returns_none_when_offline(monkeypatch):
    class Offline:
        def open(self, request, timeout):
            raise OSError("network is unreachable")

    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: Offline())
    assert http.fetch_json("https://example.test/x") is None


def test_fetch_text_decodes_utf8_and_identifies_itself(monkeypatch):
    seen = _serve(monkeypatch, "services:\n  api: {} # µ\n".encode())
    assert http.fetch_text("https://example.test/compose.yaml") == "services:\n  api: {} # µ\n"
    assert str(seen[0].get_header("User-agent")).startswith("qdash-cli/")


@pytest.mark.parametrize(
    ("body", "status"),
    [(b"\xff\xfe not utf-8", 200), (b"services: {}", 404), (b"x" * (http._MAX_BYTES + 1), 200)],
)
def test_fetch_text_returns_none_on_bad_answers(monkeypatch, body, status):
    _serve(monkeypatch, body, status)
    assert http.fetch_text("https://example.test/compose.yaml") is None


def test_fetch_text_refuses_plain_http(monkeypatch):
    seen = _serve(monkeypatch, b"services: {}")
    assert http.fetch_text("http://example.test/compose.yaml") is None
    assert seen == []


def test_fetch_text_follows_only_https_redirects(monkeypatch):
    handlers: list[object] = []

    class Redirected:
        def open(self, request, timeout):
            redirect = next(h for h in handlers if isinstance(h, http.HttpsOnlyRedirects))
            headers = HTTPMessage()
            redirect.redirect_request(request, io.BytesIO(), 302, "Found", headers, "http://x/")
            raise AssertionError("a plain HTTP redirect must not be followed")

    def build_opener(*given):
        handlers.extend(given)
        return Redirected()

    monkeypatch.setattr(urllib.request, "build_opener", build_opener)
    assert http.fetch_text("https://example.test/compose.yaml") is None


def test_https_only_redirects_allow_https_targets():
    request = urllib.request.Request("https://example.test/a")
    headers = HTTPMessage()
    redirected = http.HttpsOnlyRedirects().redirect_request(
        request, io.BytesIO(), 302, "Found", headers, "https://example.test/b"
    )
    assert redirected is not None
    assert redirected.full_url == "https://example.test/b"


def test_cache_dir_follows_xdg(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert http.default_cache_dir() == tmp_path / "qdash"
    monkeypatch.setenv("XDG_CACHE_HOME", "relative")
    assert http.default_cache_dir().parts[-2:] == (".cache", "qdash")


def test_runner_can_keep_stdout_for_json(capfd):
    assert SubprocessRunner(stdout_to_stderr=True).run_interactive(["sh", "-c", "echo hi"]) == 0
    captured = capfd.readouterr()
    assert captured.out == ""
    assert captured.err == "hi\n"
