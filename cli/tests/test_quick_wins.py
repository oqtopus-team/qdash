"""Regressions for the CodeRabbit quick wins: shell overrides in upgrade, admin username
normalization, unbound Compose commands, partial archives, and doctor resilience."""

from __future__ import annotations

import json

import pytest

from qdash_cli.domain.env import parse_env, update_env_text
from qdash_cli.domain.errors import CliError
from qdash_cli.domain.events import NullEvents
from qdash_cli.domain.models import BackupOptions, InitOptions
from qdash_cli.infra.project import Project
from qdash_cli.infra.runner import CommandResult
from qdash_cli.usecases.backup import execute_backup, plan_backup
from qdash_cli.usecases.init import run_init

STAMP = "20261209-133005"


def _set(path, **values):
    env = path / ".env"
    env.write_text(update_env_text(env.read_text(), values))


def test_upgrade_rejects_conflicting_shell_mongo_version(harness, installed):
    before = (installed / ".env").read_text()
    harness.runtime.environ = {"MONGO_VERSION": "8.0.4"}
    assert harness("upgrade", "--to", "1.2.3", str(installed)) == 1
    assert "MONGO_VERSION=8.0.4 is exported" in harness.err
    assert "unset MONGO_VERSION" in harness.err
    assert (installed / ".env").read_text() == before
    assert harness.runner.calls == []


def test_upgrade_accepts_matching_shell_mongo_version(harness, installed):
    harness.runtime.environ = {"MONGO_VERSION": "9.0.8"}
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", "--no-wait", str(installed)) == 0


def test_rollback_unsets_shell_qdash_version_before_up(harness, installed):
    harness.runtime.http_ok = lambda _url: False
    clock = iter(range(0, 1000, 10))
    harness.runtime.monotonic = lambda: float(next(clock))
    assert harness("upgrade", "--to", "1.2.3", "--timeout", "15", str(installed)) == 1
    assert f"unset QDASH_VERSION && qdash up {installed}" in harness.err


def test_init_force_keeps_admin_password_when_username_differs_only_in_spaces(runtime, tmp_path):
    run_init(InitOptions(directory=tmp_path, local=True), runtime)
    _set(tmp_path, QDASH_ADMIN_USERNAME=" admin ")
    before = parse_env((tmp_path / ".env").read_text())["QDASH_ADMIN_PASSWORD"]
    (tmp_path / "mongo_data" / "data" / "db" / "WiredTiger").write_text("data")
    result = run_init(InitOptions(directory=tmp_path, local=True, force=True), runtime)
    assert "QDASH_ADMIN_PASSWORD" in result.preserved_keys
    assert result.admin_password.get_secret_value() == before


def test_compose_refuses_to_run_unbound_without_env(tmp_path):
    with pytest.raises(CliError, match="not found"):
        Project.at(tmp_path).compose("ps")


def test_compose_refuses_to_run_unbound_with_unreadable_env(tmp_path):
    (tmp_path / ".env").write_bytes(b"ENV=\xff\n")
    with pytest.raises(CliError, match="cannot read"):
        Project.at(tmp_path).compose("ps")


def _truncating_dump(error):
    def partial(argv, output, *, cwd=None):
        output.write_bytes(b"trunc")
        raise error

    return partial


def test_backup_removes_partial_archive_after_ctrl_c(harness, installed, monkeypatch):
    monkeypatch.setattr(harness.runner, "run_to_file", _truncating_dump(KeyboardInterrupt))
    assert harness("backup", "--no-stop-writers", str(installed)) == 130
    assert not (installed / "backups" / STAMP / "mongo.archive.gz").exists()


def test_backup_removes_partial_archive_after_write_error(runtime, installed, monkeypatch):
    monkeypatch.setattr(runtime.runner, "run_to_file", _truncating_dump(OSError("disk full")))
    plan = plan_backup(BackupOptions(directory=installed, stop_writers=False), runtime)
    with pytest.raises(OSError, match="disk full"):
        execute_backup(plan, Project.at(installed), runtime, NullEvents())
    assert not plan.archive.exists()


def test_doctor_warns_when_compose_project_discovery_fails(harness, installed):
    harness.runner.results[("docker", "compose", "ls")] = CommandResult(1, stderr="boom")
    assert harness("doctor", "--json", str(installed)) == 0
    checks = {c["name"]: c for c in json.loads(harness.out)["checks"]}
    assert checks["compose projects"]["status"] == "warn"
    assert "ENV collisions could not be verified" in checks["compose projects"]["detail"]


def test_doctor_reports_unreadable_config_path(harness, installed):
    _set(installed, DEFAULT_BACKEND="qubex")
    config = installed / "qubex-config"
    config.chmod(0o000)
    try:
        assert harness("doctor", str(installed)) == 1
    finally:
        config.chmod(0o755)
    assert "cannot read" in harness.out
    assert "Traceback" not in harness.out + harness.err


@pytest.mark.parametrize(
    ("log", "matched"),
    [
        ("api-1 | applied 3 migrations", False),
        ("api-1 | migrations complete", False),
        ("api-1 | Migration 0042 failed", True),
        ("api-1 | error while running migration 0042", True),
        ("api-1 | MigrationError: duplicate key", True),
    ],
)
def test_migration_hint_matches_failures_only(harness, installed, log, matched):
    clock = iter(range(0, 1000, 5))
    harness.runtime.monotonic = lambda: float(next(clock))
    harness.runtime.http_ok = lambda _url: False
    harness.runner.results[("docker", "compose", "logs")] = CommandResult(0, log + "\n")
    assert harness("up", "--timeout", "20", str(installed)) == 1
    assert ("database migration did not finish" in harness.err) is matched
