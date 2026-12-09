"""Regressions for the PR #2268 review: Compose project binding, credentials kept by
``init --force``, shell overrides, consistent backups, and redacted diagnostics."""

from __future__ import annotations

import json
import os

import pytest

from qdash_cli.domain.env import parse_env, update_env_text
from qdash_cli.infra.project import Project
from qdash_cli.infra.runner import CommandResult

PS_RUNNING = ("docker", "compose", "ps")


def _env(path):
    return parse_env((path / ".env").read_text())


def _set(path, **values):
    env = path / ".env"
    env.write_text(update_env_text(env.read_text(), values))


def test_compose_commands_pin_the_project_name_from_env(harness, installed):
    _set(installed, ENV="stage")
    for argv in (("down",), ("status",), ("logs", "--dir"), ("up", "--no-wait")):
        assert harness(*argv, str(installed)) == 0
    assert all(
        raw[:4] == ["docker", "compose", "-p", "stage"] for raw in harness.runner.raw_argvs()
    )


def test_project_compose_without_env_needs_an_explicit_choice(tmp_path):
    assert Project.at(tmp_path).compose("ps", project_name="") == ["docker", "compose", "ps"]
    assert Project.at(tmp_path).compose("ps", project_name="x") == [
        "docker",
        "compose",
        "-p",
        "x",
        "ps",
    ]


def test_doctor_compose_config_uses_env_name(harness, installed):
    _set(installed, ENV="lab-x")
    harness("doctor", str(installed))
    assert ["docker", "compose", "-p", "lab-x", "config", "--quiet"] in harness.runner.raw_argvs()


def test_init_force_keeps_database_settings_when_data_exists(harness, installed):
    before = _env(installed)
    (installed / "mongo_data" / "data" / "db" / "WiredTiger").write_text("data")
    _set(installed, MONGO_VERSION="8.0.4", MONGO_INITDB_ROOT_USERNAME="dbadmin")
    assert harness("init", "--local", "--force", str(installed)) == 0
    after = _env(installed)
    for key in ("MONGO_INITDB_ROOT_PASSWORD", "POSTGRES_PASSWORD", "QDASH_ADMIN_PASSWORD"):
        assert after[key] == before[key]
    assert after["MONGO_VERSION"] == "8.0.4"
    assert after["MONGO_INITDB_ROOT_USERNAME"] == "dbadmin"
    assert f"password: {before['QDASH_ADMIN_PASSWORD']}" in harness.out
    assert "warning: kept MONGO_VERSION, MONGO_INITDB_ROOT_USERNAME" in harness.err


def test_init_force_with_postgres_data_keeps_postgres_password(harness, installed):
    before = _env(installed)
    (installed / "postgres_data" / "PG_VERSION").write_text("14")
    assert harness("init", "--local", "--force", str(installed)) == 0
    assert _env(installed)["POSTGRES_PASSWORD"] == before["POSTGRES_PASSWORD"]


def test_init_force_without_data_regenerates_secrets(harness, installed):
    before = _env(installed)
    assert harness("init", "--local", "--force", str(installed)) == 0
    after = _env(installed)
    assert after["MONGO_INITDB_ROOT_PASSWORD"] != before["MONGO_INITDB_ROOT_PASSWORD"]
    assert "kept" not in harness.err


def test_init_force_does_not_keep_placeholders_or_other_admins(harness, installed):
    before = _env(installed)
    (installed / "mongo_data" / "data" / "db" / "WiredTiger").write_text("data")
    _set(installed, POSTGRES_PASSWORD="change-me")
    assert harness("init", "--local", "--force", "--yes", str(installed)) == 0
    after = _env(installed)
    assert after["POSTGRES_PASSWORD"] not in {"change-me", before["POSTGRES_PASSWORD"]}
    assert after["MONGO_INITDB_ROOT_PASSWORD"] == before["MONGO_INITDB_ROOT_PASSWORD"]


def test_init_force_with_new_admin_username_gets_a_new_password(runtime, tmp_path):
    from qdash_cli.domain.models import InitOptions
    from qdash_cli.usecases.init import run_init

    first = run_init(InitOptions(directory=tmp_path, local=True), runtime)
    (tmp_path / "mongo_data" / "data" / "db" / "x").write_text("data")
    second = run_init(
        InitOptions(directory=tmp_path, local=True, force=True, admin_username="ops"), runtime
    )
    assert "QDASH_ADMIN_PASSWORD" not in second.preserved_keys
    assert "MONGO_INITDB_ROOT_PASSWORD" in second.preserved_keys
    assert second.admin_password.get_secret_value() != first.admin_password.get_secret_value()


def test_upgrade_rejects_conflicting_shell_qdash_version(harness, installed):
    before = (installed / ".env").read_text()
    harness.runtime.environ = {"QDASH_VERSION": "1.0.0"}
    assert harness("upgrade", "--to", "1.2.3", str(installed)) == 1
    assert "unset QDASH_VERSION" in harness.err
    assert (installed / ".env").read_text() == before
    assert harness.runner.calls == []


def test_upgrade_accepts_matching_shell_qdash_version(harness, installed):
    harness.runtime.environ = {"QDASH_VERSION": "1.2.3"}
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", "--no-wait", str(installed)) == 0


def test_rollback_stops_writers_before_restore(harness, installed):
    harness.runtime.http_ok = lambda _url: False
    clock = iter(range(0, 1000, 10))
    harness.runtime.monotonic = lambda: float(next(clock))
    assert harness("upgrade", "--to", "1.2.3", "--timeout", "15", str(installed)) == 1
    err = harness.err
    stop = err.index("docker compose -p site stop api user-flow-worker")
    restore = err.index("mongorestore")
    assert stop < restore
    assert "2. Stop the services that write to MongoDB" in err


def test_backup_stops_only_running_writers_and_restarts_them(harness, installed):
    harness.runner.results[PS_RUNNING] = CommandResult(0, "mongo\napi\ncaddy\n")
    assert harness("backup", str(installed)) == 0
    sequence = [(c.kind, c.argv[2:]) for c in harness.runner.calls]
    assert sequence == [
        ("run", ["ps", "--status", "running", "--services"]),
        ("run", ["stop", "api"]),
        ("to_file", sequence[2][1]),
        ("run", ["start", "api"]),
    ]
    assert "Stopping api for a consistent dump" in harness.out


def test_backup_restarts_writers_when_dump_fails(harness, installed):
    harness.runner.results[PS_RUNNING] = CommandResult(0, "api\nuser-flow-worker\n")
    harness.runner.results[("docker", "compose", "exec")] = CommandResult(1, stderr="boom")
    assert harness("backup", str(installed)) == 1
    assert harness.runner.argvs()[-1][2:] == ["start", "api", "user-flow-worker"]


def test_backup_restarts_writers_after_ctrl_c(harness, installed, monkeypatch):
    harness.runner.results[PS_RUNNING] = CommandResult(0, "user-flow-worker\n")

    def interrupt(argv, output, *, cwd=None):
        raise KeyboardInterrupt

    monkeypatch.setattr(harness.runner, "run_to_file", interrupt)
    assert harness("backup", str(installed)) == 130
    assert harness.runner.argvs()[-1][2:] == ["start", "user-flow-worker"]


def test_backup_no_stop_writers(harness, installed):
    harness.runner.results[PS_RUNNING] = CommandResult(0, "api\n")
    assert harness("backup", "--no-stop-writers", str(installed)) == 0
    assert [c.kind for c in harness.runner.calls] == ["to_file"]


def test_backup_dry_run_lists_writer_steps(harness, installed):
    assert harness("backup", "--dry-run", str(installed)) == 0
    assert "docker compose -p site stop api user-flow-worker" in harness.out
    assert "docker compose -p site start api user-flow-worker" in harness.out
    assert harness.runner.calls == []


def test_up_polls_the_published_caddy_port(harness, installed):
    urls = []
    harness.runtime.http_ok = lambda url: urls.append(url) or True
    harness.runner.results[("docker", "compose", "port")] = CommandResult(0, "0.0.0.0:6100\n")
    assert harness("up", str(installed)) == 0
    assert urls == ["http://localhost:6100/api/health"]


def test_up_failure_prints_api_diagnostics(harness, installed):
    harness.runner.results[("docker", "compose", "up")] = CommandResult(1)
    harness.runner.results[("docker", "compose", "logs")] = CommandResult(
        0, "api-1 | migration 0007 failed\n"
    )
    assert harness("up", str(installed)) == 1
    assert "docker compose up failed with exit status 1. Last 50 lines" in harness.err
    assert "migration 0007 failed" in harness.err
    assert "database migration did not finish" in harness.err


def test_upgrade_up_failure_prints_api_diagnostics_and_rollback(harness, installed):
    harness.runner.results[("docker", "compose", "up")] = CommandResult(1)
    harness.runner.results[("docker", "compose", "logs")] = CommandResult(0, "Traceback\n")
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", str(installed)) == 1
    assert "docker compose up failed with exit status 1. Last 50 lines" in harness.err
    assert "To roll back:" in harness.err


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads files regardless of their mode")
def test_doctor_reports_unreadable_env_without_traceback(harness, installed):
    (installed / ".env").chmod(0o000)
    try:
        code = harness("doctor", "--json", str(installed))
    finally:
        (installed / ".env").chmod(0o600)
    assert code == 1
    checks = {c["name"]: c for c in json.loads(harness.out)["checks"]}
    assert checks[".env readable"]["status"] == "fail"
    assert "Permission denied" in checks[".env readable"]["detail"]


def test_doctor_reports_undecodable_env(harness, installed):
    (installed / ".env").write_bytes(b"\xff\xfe\x00bad")
    assert harness("doctor", "--json", str(installed)) == 1
    checks = {c["name"]: c for c in json.loads(harness.out)["checks"]}
    assert checks[".env readable"]["status"] == "fail"
