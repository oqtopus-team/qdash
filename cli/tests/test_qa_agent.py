"""Regressions for the QA review of agent mode and updates: cache robustness, JSON-only
stderr, and HTTP failure handling."""

from __future__ import annotations

import io
import json
import stat
import urllib.error
import urllib.request
from http.client import HTTPMessage, IncompleteRead

import pytest
from conftest import FIXED_NOW
from rich.console import Console

from qdash_cli.cli.render import Renderer
from qdash_cli.infra import http as qhttp
from qdash_cli.infra.runner import CommandResult
from qdash_cli.infra.update_check import PYPI_URL, CachedCheck, read_cache, write_cache
from qdash_cli.usecases.update_check import check_for_update

LATEST = "https://api.github.com/repos/oqtopus-team/qdash/releases/latest"


def _check():
    return CachedCheck(current_version="0.1.0", latest_version="0.2.0", checked_at=FIXED_NOW)


def test_naive_cached_timestamp_is_a_cache_miss(runtime, web):
    runtime.cache_dir.mkdir(parents=True)
    (runtime.cache_dir / "update-check.json").write_text(
        '{"current_version": "0.1.0", "latest_version": "0.2.0", '
        '"checked_at": "2026-12-09T13:30:05"}'
    )
    assert read_cache(runtime) is None
    web.documents[PYPI_URL] = {"releases": {"0.3.0": [{"yanked": False}]}}
    result = check_for_update(runtime, "0.1.0")
    assert (result.source, result.latest_version) == ("pypi", "0.3.0")


def test_cache_write_replaces_a_symlink_instead_of_writing_through_it(runtime, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    runtime.cache_dir.mkdir(parents=True)
    path = runtime.cache_dir / "update-check.json"
    path.symlink_to(victim)
    write_cache(runtime, _check())
    assert victim.read_text() == "keep me"
    assert not path.is_symlink()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert read_cache(runtime) == _check()
    assert [p.name for p in runtime.cache_dir.iterdir()] == ["update-check.json"]


def test_cache_write_skips_a_symlinked_cache_directory(runtime, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    runtime.cache_dir.parent.mkdir(parents=True, exist_ok=True)
    runtime.cache_dir.symlink_to(elsewhere, target_is_directory=True)
    write_cache(runtime, _check())
    assert list(elsewhere.iterdir()) == []


def test_json_failure_puts_earlier_warnings_into_the_error_document(harness, installed):
    harness.runner.results[("docker", "compose", "ps")] = CommandResult(0, "api\n")
    harness.runner.results[("docker", "compose", "exec")] = CommandResult(1, stderr="boom")
    harness.runner.results[("docker", "compose", "start")] = CommandResult(1, stderr="no")
    assert harness("backup", "--json", str(installed)) == 1
    assert harness.out == ""
    error = json.loads(harness.err)
    assert "mongodump failed: boom" in error["error"]
    assert len(error["warnings"]) == 1
    assert "api did not start again" in error["warnings"][0]


def _renderer():
    out, err = io.StringIO(), io.StringIO()

    def console(file):
        return Console(file=file, markup=False, emoji=False, highlight=False, width=400)

    return Renderer(console(out), console(err), json_mode=True), out, err


def test_json_warnings_after_success_are_one_document():
    render, out, err = _renderer()
    render.warning("first")
    render.warning("second")
    assert err.getvalue() == ""
    render.flush_warnings()
    assert json.loads(err.getvalue()) == {"warnings": ["first", "second"]}
    assert out.getvalue() == ""


def test_json_success_without_warnings_leaves_stderr_empty(harness, tmp_path):
    assert harness("init", "--local", "--json", str(tmp_path / "site")) == 0
    assert harness.err == ""


def _opener(monkeypatch, opener):
    handlers_seen: list[object] = []

    def build(*handlers):
        handlers_seen.extend(handlers)
        return opener

    monkeypatch.setattr(urllib.request, "build_opener", build)
    return handlers_seen


def test_fetch_json_returns_none_on_incomplete_read(monkeypatch):
    class Truncated:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def read(self, *args):
            raise IncompleteRead(b"{", 10)

    class Opener:
        def open(self, request, timeout):
            return Truncated()

    _opener(monkeypatch, Opener())
    assert qhttp.fetch_json("https://example.test/x") is None


def test_redirect_to_plain_http_is_refused():
    handler = qhttp.HttpsOnlyRedirects()
    request = urllib.request.Request("https://example.test/x")
    with pytest.raises(urllib.error.URLError, match="non-HTTPS"):
        handler.redirect_request(
            request, io.BytesIO(), 302, "Found", HTTPMessage(), "http://example.test/y"
        )
    followed = handler.redirect_request(
        request, io.BytesIO(), 302, "Found", HTTPMessage(), "https://example.test/y"
    )
    assert followed is not None
    assert followed.full_url == "https://example.test/y"


def test_fetch_json_returns_none_when_redirected_to_http(monkeypatch):
    class Redirecting:
        def open(self, request, timeout):
            # What urllib does on a 302: ask the redirect handler for the next request.
            redirects = next(h for h in handlers if isinstance(h, qhttp.HttpsOnlyRedirects))
            redirects.redirect_request(
                request, io.BytesIO(), 302, "Found", HTTPMessage(), "http://example.test/y"
            )
            raise AssertionError("the redirect should have been refused")

    # Filled with the handlers fetch_json passes to build_opener, before open runs.
    handlers = _opener(monkeypatch, Redirecting())
    assert qhttp.fetch_json("https://example.test/x") is None
    assert any(isinstance(h, qhttp.HttpsOnlyRedirects) for h in handlers)


def test_release_tag_with_surrounding_whitespace_is_rejected(harness, installed, web):
    web.documents[LATEST] = {"tag_name": " v1.2.3\n"}
    assert harness("upgrade", "--non-interactive", "--json", str(installed)) == 1
    assert "not an image tag" in json.loads(harness.err)["error"]
    assert harness.runner.calls == []
