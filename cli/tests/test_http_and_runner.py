from __future__ import annotations

import io
import urllib.request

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
