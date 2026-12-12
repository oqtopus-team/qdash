from __future__ import annotations

from qdash_cli.domain.env import update_env_text
from qdash_cli.infra.runner import CommandResult


def test_up_starts_and_waits_for_health(harness, installed):
    urls = []
    harness.runtime.http_ok = lambda url: urls.append(url) or len(urls) >= 3
    assert harness("up", str(installed)) == 0
    assert harness.runner.raw_argvs() == [
        ["docker", "compose", "-p", "site", "up", "-d", "--remove-orphans"],
        ["docker", "compose", "-p", "site", "port", "caddy", "80"],
    ]
    assert harness.runner.calls[0].cwd == installed
    assert urls == ["http://localhost:5714/api/health"] * 3
    assert "QDash is up." in harness.out


def test_up_uses_ui_port_not_client_url(harness, installed):
    env = installed / ".env"
    env.write_text(
        update_env_text(env.read_text(), {"UI_PORT": "8080", "CLIENT_URL": "https://x.example"})
    )
    urls = []
    harness.runtime.http_ok = lambda url: urls.append(url) or True
    assert harness("up", str(installed)) == 0
    assert urls == ["http://localhost:8080/api/health"]


def test_up_no_wait_skips_health(harness, installed):
    harness.runtime.http_ok = lambda _url: False
    assert harness("up", "--no-wait", str(installed)) == 0


def test_up_timeout_reports_logs_and_hints(harness, installed):
    clock = iter(range(0, 1000, 5))
    harness.runtime.monotonic = lambda: float(next(clock))
    harness.runtime.http_ok = lambda _url: False
    harness.runner.results[("docker", "compose", "logs")] = CommandResult(
        0,
        "api-1 | Running migration 0042\napi-1 | Migration 0042 failed\n"
        "api-1 | Traceback (most recent call last):\n",
    )
    assert harness("up", "--timeout", "20", str(installed)) == 1
    assert [
        "docker",
        "compose",
        "logs",
        "--no-color",
        "--tail",
        "50",
        "api",
    ] in harness.runner.argvs()
    assert "Running migration 0042" in harness.err
    assert "database migration did not finish" in harness.err
    assert "raised an exception" in harness.err


def test_up_propagates_compose_failure(harness, installed):
    harness.runner.results[("docker", "compose", "up")] = CommandResult(17)
    assert harness("up", str(installed)) == 17
    assert "exit status 17" in harness.err


def test_up_requires_init(harness, tmp_path):
    assert harness("up", str(tmp_path)) == 1
    assert "qdash init" in harness.err
    assert harness.runner.calls == []


def test_down_status_logs(harness, installed):
    assert harness("down", "--volumes", str(installed)) == 0
    assert harness("status", str(installed)) == 0
    assert harness("logs", "api", "-f", "--tail", "20", "--dir", str(installed)) == 0
    assert harness.runner.argvs() == [
        ["docker", "compose", "down", "--volumes"],
        ["docker", "compose", "ps"],
        ["docker", "compose", "logs", "--follow", "--tail", "20", "api"],
    ]
    assert all(call.kind == "interactive" for call in harness.runner.calls)
