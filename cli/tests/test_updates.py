"""The cached update check, its end-of-command notice, and ``qdash self-update``."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from conftest import FIXED_NOW

from qdash_cli.domain.versions import newest_release
from qdash_cli.infra.runner import CommandResult
from qdash_cli.infra.update_check import PYPI_URL, CachedCheck, read_cache, write_cache
from qdash_cli.usecases.update_check import check_for_update, update_check_disabled

NOTICE = "Update available: qdash-cli 0.1.0 -> 0.2.0. Run 'qdash self-update' to upgrade."


def _pypi(*versions, yanked=()):
    return {
        "releases": {
            version: [{"filename": f"qdash_cli-{version}.whl", "yanked": version in yanked}]
            for version in versions
        }
    }


@pytest.mark.parametrize(
    ("current", "releases", "expected"),
    [
        ("0.1.0", {"0.1.0": False, "0.2.0": False, "0.3.0b1": False}, "0.2.0"),
        ("0.1.0", {"0.1.0": False, "0.2.0b1": False}, None),
        ("0.1.0b1", {"0.1.0b1": False, "0.1.0b2": False}, "0.1.0b2"),
        ("0.1.0b1", {"0.1.0b2": False, "0.1.0": False}, "0.1.0"),
        ("0.1.0", {"0.2.0": True, "0.1.1": False}, "0.1.1"),
        ("0.1.0", {"0.2.0.dev1": False, "not-a-version": False}, None),
        ("0.2.0", {"0.1.0": False}, None),
        ("unknown", {"0.2.0": False}, None),
    ],
)
def test_newest_release(current, releases, expected):
    assert newest_release(current, releases) == expected


def test_check_queries_pypi_then_reuses_the_cache_for_a_day(runtime, web):
    web.documents[PYPI_URL] = _pypi("0.1.0", "0.2.0", yanked=())
    first = check_for_update(runtime, "0.1.0")
    assert (first.source, first.latest_version, first.update_available) == ("pypi", "0.2.0", True)
    second = check_for_update(runtime, "0.1.0")
    assert second.source == "cache"
    assert second.update_available is True
    assert web.requests == [PYPI_URL]


def test_expired_cache_queries_pypi_again(runtime, web):
    write_cache(
        runtime,
        CachedCheck(
            current_version="0.1.0",
            latest_version=None,
            checked_at=FIXED_NOW - timedelta(hours=25),
        ),
    )
    web.documents[PYPI_URL] = _pypi("0.2.0")
    assert check_for_update(runtime, "0.1.0").source == "pypi"
    assert web.requests == [PYPI_URL]


def test_cache_for_another_installed_version_is_ignored(runtime, web):
    write_cache(
        runtime,
        CachedCheck(current_version="0.0.9", latest_version="0.1.0", checked_at=FIXED_NOW),
    )
    assert check_for_update(runtime, "0.1.0").source == "unavailable"


def test_yanked_releases_are_skipped(runtime, web):
    web.documents[PYPI_URL] = _pypi("0.1.0", "0.2.0", yanked=("0.2.0",))
    assert check_for_update(runtime, "0.1.0").update_available is False


def test_offline_check_is_cached_and_reports_nothing(runtime, web):
    result = check_for_update(runtime, "0.1.0")
    assert (result.source, result.update_available) == ("unavailable", False)
    assert check_for_update(runtime, "0.1.0").source == "cache"
    assert web.requests == [PYPI_URL]


def test_unreadable_or_unwritable_cache_is_ignored(runtime, web, tmp_path):
    runtime.cache_dir = tmp_path / "file"
    runtime.cache_dir.write_text("not a directory")
    web.documents[PYPI_URL] = _pypi("0.2.0")
    assert check_for_update(runtime, "0.1.0").update_available is True
    assert read_cache(runtime) is None
    corrupt = tmp_path / "cache2"
    corrupt.mkdir()
    (corrupt / "update-check.json").write_text("{not json")
    runtime.cache_dir = corrupt
    assert check_for_update(runtime, "0.1.0").source == "pypi"


@pytest.mark.parametrize(
    ("environ", "disabled"),
    [
        ({}, False),
        ({"QDASH_NO_UPDATE_CHECK": "1"}, True),
        ({"QDASH_NO_UPDATE_CHECK": "TRUE"}, True),
        ({"QDASH_NO_UPDATE_CHECK": "yes"}, True),
        ({"QDASH_NO_UPDATE_CHECK": "0"}, False),
        ({"CI": "true"}, True),
        ({"CI": ""}, False),
    ],
)
def test_update_check_disabled(environ, disabled):
    assert update_check_disabled(environ) is disabled


@pytest.fixture
def released(harness, web):
    """A terminal session of qdash-cli 0.1.0 while PyPI has 0.2.0."""
    harness.is_tty = True
    harness.version = "0.1.0"
    web.documents[PYPI_URL] = _pypi("0.1.0", "0.2.0")
    return harness


def test_notice_after_a_command_on_a_terminal(released, installed):
    released.reset()
    assert released("doctor", str(installed)) == 0
    assert NOTICE in released.err
    assert NOTICE not in released.out


@pytest.mark.parametrize(
    "environ", [{"QDASH_NO_UPDATE_CHECK": "1"}, {"CI": "true"}], ids=["opt-out", "ci"]
)
def test_notice_respects_opt_outs(released, installed, web, environ):
    released.runtime.environ = environ
    released.reset()
    web.requests.clear()
    assert released("doctor", str(installed)) == 0
    assert "Update available" not in released.err
    assert web.requests == []


def test_no_notice_with_json_without_a_terminal_or_for_a_source_checkout(released, installed, web):
    web.requests.clear()
    released.reset()
    assert released("doctor", "--json", str(installed)) == 0
    released.is_tty = False
    assert released("doctor", str(installed)) == 0
    released.is_tty = True
    released.version = "0.0.0"
    assert released("doctor", str(installed)) == 0
    assert "Update available" not in released.err
    assert web.requests == []


def test_no_notice_when_current(released, installed):
    released.version = "0.2.0"
    released.reset()
    assert released("doctor", str(installed)) == 0
    assert "Update available" not in released.err


def test_self_update_check(released, web):
    released.reset()
    assert released("self-update", "--check") == 0
    assert "Update available: qdash-cli 0.1.0 -> 0.2.0" in released.out
    # self-update never adds the automatic notice on top of its own answer.
    assert "Update available" not in released.err
    assert released.runner.calls == []


def test_self_update_check_json_bypasses_the_cache(released, runtime, web):
    write_cache(
        runtime,
        CachedCheck(current_version="0.1.0", latest_version=None, checked_at=FIXED_NOW),
    )
    released.reset()
    assert released("self-update", "--check", "--json") == 0
    document = json.loads(released.out)
    assert document["update_available"] is True
    assert document["latest_version"] == "0.2.0"
    assert document["updated"] is False
    assert web.requests == [PYPI_URL]


def test_self_update_dry_run_json(released):
    released.runner.programs.add("uv")
    assert released("self-update", "--dry-run", "--json") == 0
    plan = json.loads(released.out)["plan"]
    assert plan["command"] == ["uv", "tool", "upgrade", "qdash-cli"]
    assert released.runner.calls == []


def test_self_update_runs_uv_and_refreshes_the_cache(released, runtime):
    released.runner.programs.add("uv")
    assert released("self-update") == 0
    assert released.runner.argvs() == [["uv", "tool", "upgrade", "qdash-cli"]]
    assert released.runner.calls[0].kind == "interactive"
    assert "Updated qdash-cli from 0.1.0 to 0.2.0." in released.out
    cached = read_cache(runtime)
    assert cached is not None
    assert cached.current_version == "0.2.0"


def test_self_update_pins_a_version(released, web):
    released.runner.programs.add("uv")
    web.requests.clear()
    assert released("self-update", "--version", "0.1.5", "--json") == 0
    assert released.runner.argvs() == [["uv", "tool", "install", "--upgrade", "qdash-cli==0.1.5"]]
    assert json.loads(released.out)["updated"] is True
    assert web.requests == []


def test_self_update_rejects_an_invalid_version(released):
    released.runner.programs.add("uv")
    assert released("self-update", "--version", "latest!") == 1
    assert "PEP 440" in released.err


def test_self_update_without_uv_explains_the_manual_steps(released):
    assert released("self-update", "--json") == 1
    error = json.loads(released.err)["error"]
    assert "uv is not on PATH" in error
    assert "pip install --upgrade qdash-cli" in error


def test_self_update_reports_a_failed_uv(released):
    released.runner.programs.add("uv")
    released.runner.results[("uv",)] = CommandResult(2)
    assert released("self-update") == 1
    assert "`uv tool upgrade qdash-cli` failed with exit status 2" in released.err


def test_self_update_when_current_does_nothing(released, web):
    released.runner.programs.add("uv")
    web.documents[PYPI_URL] = _pypi("0.1.0")
    assert released("self-update") == 0
    assert "qdash-cli 0.1.0 is up to date." in released.out
    assert released.runner.calls == []


def test_self_update_offline_fails_clearly(released, web):
    web.documents.clear()
    assert released("self-update", "--check") == 1
    assert "cannot reach PyPI" in released.err
