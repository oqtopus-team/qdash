"""Use cases called directly with typed options, without the Typer layer."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import pytest
from conftest import compose_ls

from qdash_cli.domain.enums import Backend, CheckStatus, Profile
from qdash_cli.domain.errors import CliError
from qdash_cli.domain.events import NullEvents
from qdash_cli.domain.models import (
    BackupOptions,
    DoctorOptions,
    EnvConfig,
    InitOptions,
    LsOptions,
    UpgradeOptions,
    UpOptions,
)
from qdash_cli.infra.runner import CommandResult
from qdash_cli.usecases.backup import run_backup
from qdash_cli.usecases.doctor import run_doctor
from qdash_cli.usecases.init import run_init
from qdash_cli.usecases.lifecycle import run_up
from qdash_cli.usecases.ls import run_ls
from qdash_cli.usecases.upgrade import run_upgrade


@dataclass
class RecordingEvents:
    infos: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def info(self, message: str) -> None:
        self.infos.append(message)

    def warning(self, message: str) -> None:
        self.warnings.append(message)


@pytest.fixture
def site(runtime, tmp_path):
    result = run_init(InitOptions(directory=tmp_path / "site", local=True), runtime)
    runtime.runner.calls.clear()
    return result


def test_run_init_returns_typed_result_without_leaking_the_password(runtime, tmp_path):
    result = run_init(
        InitOptions(
            directory=tmp_path / "lab",
            name="lab-1",
            backend=Backend.QUBEX,
            port=8080,
            profiles=(Profile.TUNNEL, Profile.AGENT, Profile.TUNNEL),
        ),
        runtime,
    )
    assert result.env_name == "lab-1"
    assert result.backend is Backend.QUBEX
    assert result.ui_port == 8080
    assert result.profiles == (Profile.AGENT, Profile.TUNNEL)
    password = result.admin_password.get_secret_value()
    assert len(password) >= 32
    assert password not in result.model_dump_json()
    assert password not in repr(result)
    assert EnvConfig.from_text(result.env_path.read_text()).raw["QDASH_ADMIN_PASSWORD"] == password


def test_env_config_hides_values_and_applies_compose_defaults():
    config = EnvConfig.from_text(
        "ENV=\nUI_PORT=\nDEFAULT_BACKEND=\nPOSTGRES_PASSWORD=s3cret-value\n"
        "COMPOSE_PROFILES=agent\nANTHROPIC_API_KEY=sk-live\nMONGO_VERSION=9.0.8\n"
    )
    assert config.env_name == "qdash"
    assert config.ui_port == 5714
    assert config.backend == "qubex"
    assert config.profiles == ("agent",)
    assert config.ai_configured
    assert not config.tunnel_token_set
    for text in (repr(config), config.model_dump_json()):
        assert "s3cret-value" not in text
        assert "sk-live" not in text
    assert "raw" not in json.loads(config.model_dump_json())


def test_env_config_expands_and_reports_invalid_port():
    config = EnvConfig.from_text("PORT_BASE=6000\nUI_PORT=${PORT_BASE}\nENV=${NAME:-lab}\n")
    assert config.ui_port == 6000
    assert config.env_name == "lab"
    bad = EnvConfig.from_text("UI_PORT=http\n")
    assert bad.ui_port is None
    assert bad.raw_ui_port == "http"


def test_run_doctor_report_serializes_with_dir_alias(runtime, site):
    report = run_doctor(DoctorOptions(directory=site.directory), runtime)
    assert report.ok
    assert {check.status for check in report.checks} == {CheckStatus.OK}
    payload = json.loads(report.model_dump_json(by_alias=True))
    assert payload["dir"] == str(site.directory)
    assert payload["checks"][0] == {"name": "docker", "status": "ok", "detail": "/usr/bin/docker"}


def test_run_doctor_strict_turns_warnings_into_failure(runtime, site):
    site.env_path.chmod(0o644)
    assert run_doctor(DoctorOptions(directory=site.directory), runtime).ok
    assert not run_doctor(DoctorOptions(directory=site.directory, strict=True), runtime).ok


def test_run_ls_returns_instance_summaries(runtime, site, tmp_path):
    runtime.runner.results[("docker", "compose", "ls")] = compose_ls(
        ("site", "running(9)", site.compose_path),
        ("app", "running(1)", tmp_path / "app" / "compose.yaml"),
    )
    [summary] = run_ls(LsOptions(), runtime)
    assert summary.model_dump() == {
        "name": "site",
        "status": "running(9)",
        "version": "latest",
        "backend": "qubex_emulator",
        "port": "5714",
        "directory": str(site.directory),
    }


def test_run_ls_raises_on_malformed_output(runtime):
    runtime.runner.results[("docker", "compose", "ls")] = CommandResult(0, "oops")
    with pytest.raises(CliError, match="cannot query Docker Compose"):
        run_ls(LsOptions(), runtime)


def test_run_backup_dry_run_plan_has_no_password(runtime, site):
    result = run_backup(
        BackupOptions(directory=site.directory, dry_run=True), runtime, NullEvents()
    )
    assert not result.executed
    assert not result.plan.target.exists()
    assert result.plan.dump_command[:7] == (
        "docker",
        "compose",
        "-p",
        "site",
        "exec",
        "-T",
        "mongo",
    )
    password = EnvConfig.from_text(site.env_path.read_text()).raw["MONGO_INITDB_ROOT_PASSWORD"]
    assert password not in result.model_dump_json()
    assert runtime.runner.calls == []


def test_run_backup_reports_progress(runtime, site):
    events = RecordingEvents()
    result = run_backup(BackupOptions(directory=site.directory), runtime, events)
    assert result.executed
    assert result.plan.archive.read_bytes() == b"archive"
    assert events.infos == [
        f"Dumping MongoDB to {result.plan.archive}",
        f"Backup written to {result.plan.target}",
    ]


def test_run_up_result_on_timeout(runtime, site):
    clock = iter(range(0, 100, 10))
    runtime.monotonic = lambda: float(next(clock))
    runtime.http_ok = lambda _url: False
    runtime.runner.results[("docker", "compose", "logs")] = CommandResult(0, "migration 7 failed")
    result = run_up(UpOptions(directory=site.directory, timeout=15), runtime, NullEvents())
    assert result.exit_code == 1
    assert result.healthy is False
    assert result.health_url == "http://localhost:5714/api/health"
    assert result.failure is not None
    assert result.failure.logs == "migration 7 failed"
    assert any("migration" in hint for hint in result.failure.hints)


def test_run_upgrade_dry_run_plan(runtime, site):
    before = site.env_path.read_text()
    result = run_upgrade(
        UpgradeOptions(directory=site.directory, to="1.2.3", dry_run=True), runtime, NullEvents()
    )
    assert result.exit_code == 0
    assert result.plan.previous_version == "latest"
    assert result.plan.target_version == "1.2.3"
    assert result.plan.mongo_version == "9.0.8"
    assert result.plan.backup is not None
    assert site.env_path.read_text() == before
    assert runtime.runner.calls == []


def test_run_upgrade_result_and_events(runtime, site):
    events = RecordingEvents()
    result = run_upgrade(
        UpgradeOptions(directory=site.directory, to="1.2.3", wait=False), runtime, events
    )
    assert result.exit_code == 0
    assert result.backup is not None
    assert result.backup.executed
    assert result.rollback == ()
    config = EnvConfig.from_text(site.env_path.read_text())
    assert (config.qdash_version, config.mongo_version) == ("1.2.3", "9.0.8")
    assert f"Set QDASH_VERSION=1.2.3 in {site.env_path}" in events.infos


def test_run_upgrade_compose_up_failure_has_rollback(runtime, site):
    runtime.runner.results[("docker", "compose", "up")] = CommandResult(3)
    result = run_upgrade(
        UpgradeOptions(directory=site.directory, to="1.2.3", skip_backup=True),
        runtime,
        NullEvents(),
    )
    assert result.exit_code == 3
    assert result.error is None
    assert result.failure is not None
    assert result.failure.reason == "docker compose up failed with exit status 3."
    assert result.rollback[0] == f"Set QDASH_VERSION=latest in {site.env_path}"
    assert "No backup was taken" in result.rollback[1]
