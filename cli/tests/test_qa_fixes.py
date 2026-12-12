"""Regressions for the QA pass: custom database paths and literal quoting kept by
``init --force``, and backups that fail loudly when writers cannot be listed or restarted."""

from __future__ import annotations

from qdash_cli.domain.env import env_quotes, parse_env, update_env_text
from qdash_cli.domain.models import (
    DownOptions,
    InitOptions,
    LifecycleResult,
    LogsOptions,
    StatusOptions,
)
from qdash_cli.infra.runner import CommandResult
from qdash_cli.usecases.init import run_init
from qdash_cli.usecases.lifecycle import run_down, run_logs, run_status

PS_RUNNING = ("docker", "compose", "ps")
START = ("docker", "compose", "start")
STAMP = "20261209-133005"


def _env(path):
    return parse_env((path / ".env").read_text())


def _set(path, quotes=None, **values):
    env = path / ".env"
    env.write_text(update_env_text(env.read_text(), values, quotes))


def test_env_quotes_reports_the_effective_assignment():
    text = "A='x'\nB=\"y\"\nC=z\n# D='w'\nA=v\n"
    assert env_quotes(text) == {"A": None, "B": '"', "C": None}


def test_update_env_text_quotes_override_existing_and_appended_lines():
    updated = update_env_text('P="old"\n', {"P": "$X", "Q": "$Y"}, {"P": "'", "Q": "'"})
    assert updated == "P='$X'\nQ='$Y'\n"
    assert parse_env(updated) == {"P": "$X", "Q": "$Y"}


def test_init_force_keeps_custom_database_paths_with_data(harness, installed, tmp_path):
    before = _env(installed)
    mongo = tmp_path / "disks" / "mongo"
    (mongo / "WiredTiger").parent.mkdir(parents=True)
    (mongo / "WiredTiger").write_text("data")
    _set(installed, MONGO_DATA_PATH=str(mongo), POSTGRES_DATA_PATH="./pg")
    assert harness("init", "--local", "--force", str(installed)) == 0
    after = _env(installed)
    assert after["MONGO_DATA_PATH"] == str(mongo)
    assert after["POSTGRES_DATA_PATH"] == "./pg"
    assert after["MONGO_INITDB_ROOT_PASSWORD"] == before["MONGO_INITDB_ROOT_PASSWORD"]
    assert after["POSTGRES_PASSWORD"] == before["POSTGRES_PASSWORD"]
    assert after["MONGO_VERSION"] == before["MONGO_VERSION"]
    assert str(mongo) in harness.err


def test_init_force_resolves_relative_and_expanded_paths_against_the_project(harness, installed):
    before = _env(installed)
    (installed / "store" / "pg").mkdir(parents=True)
    (installed / "store" / "pg" / "PG_VERSION").write_text("17")
    _set(installed, DATA_ROOT="./store", POSTGRES_DATA_PATH="${DATA_ROOT}/pg")
    assert harness("init", "--local", "--force", str(installed)) == 0
    after = _env(installed)
    assert after["POSTGRES_DATA_PATH"] == "${DATA_ROOT}/pg"
    assert after["POSTGRES_PASSWORD"] == before["POSTGRES_PASSWORD"]


def test_init_force_ignores_default_directories_when_custom_paths_are_empty(
    harness, installed, tmp_path
):
    before = _env(installed)
    # Data under the default path does not count once .env points elsewhere.
    (installed / "mongo_data" / "data" / "db" / "WiredTiger").write_text("data")
    _set(installed, MONGO_DATA_PATH=str(tmp_path / "empty-mongo"))
    assert harness("init", "--local", "--force", str(installed)) == 0
    after = _env(installed)
    assert after["MONGO_INITDB_ROOT_PASSWORD"] != before["MONGO_INITDB_ROOT_PASSWORD"]
    assert after.get("MONGO_DATA_PATH") != str(tmp_path / "empty-mongo")


def test_init_force_keeps_single_quoted_literal_credentials(runtime, tmp_path):
    run_init(InitOptions(directory=tmp_path, local=True), runtime)
    (tmp_path / "mongo_data" / "data" / "db" / "WiredTiger").write_text("data")
    _set(tmp_path, {"MONGO_INITDB_ROOT_PASSWORD": "'"}, MONGO_INITDB_ROOT_PASSWORD="$SECRET_VAR")
    assert "MONGO_INITDB_ROOT_PASSWORD='$SECRET_VAR'\n" in (tmp_path / ".env").read_text()
    result = run_init(InitOptions(directory=tmp_path, local=True, force=True), runtime)
    text = (tmp_path / ".env").read_text()
    assert "MONGO_INITDB_ROOT_PASSWORD='$SECRET_VAR'\n" in text
    assert '"$SECRET_VAR"' not in text
    assert parse_env(text)["MONGO_INITDB_ROOT_PASSWORD"] == "$SECRET_VAR"
    assert "MONGO_INITDB_ROOT_PASSWORD" in result.preserved_keys


def test_backup_fails_when_writer_discovery_fails(harness, installed):
    harness.runner.results[PS_RUNNING] = CommandResult(1, stderr="Cannot connect to daemon")
    assert harness("backup", str(installed)) == 1
    assert "cannot list the running services" in harness.err
    assert "Cannot connect to daemon" in harness.err
    assert "--no-stop-writers" in harness.err
    assert [c.kind for c in harness.runner.calls] == ["run"]
    assert not (installed / "backups").exists()


def test_backup_no_stop_writers_skips_discovery(harness, installed):
    harness.runner.results[PS_RUNNING] = CommandResult(1, stderr="Cannot connect")
    assert harness("backup", "--no-stop-writers", str(installed)) == 0
    assert PS_RUNNING not in {tuple(argv[:3]) for argv in harness.runner.argvs()}


def test_backup_fails_when_writers_do_not_restart_after_a_good_dump(harness, installed):
    harness.runner.results[PS_RUNNING] = CommandResult(0, "api\nuser-flow-worker\n")
    harness.runner.results[START] = CommandResult(1, stderr="container exited")
    assert harness("backup", str(installed)) == 1
    target = installed / "backups" / STAMP
    assert (target / "mongo.archive.gz").read_bytes() == b"archive"
    assert f"the backup was saved in {target}" in harness.err
    assert "api, user-flow-worker did not start again (container exited)" in harness.err
    assert "docker compose -p site start api user-flow-worker" in harness.err
    assert "Backup written to" not in harness.out


def test_backup_restart_failure_after_failed_dump_keeps_the_dump_error(harness, installed):
    harness.runner.results[PS_RUNNING] = CommandResult(0, "api\n")
    harness.runner.results[("docker", "compose", "exec")] = CommandResult(1, stderr="boom")
    harness.runner.results[START] = CommandResult(1, stderr="container exited")
    assert harness("backup", str(installed)) == 1
    assert "mongodump failed: boom" in harness.err
    assert "warning: api did not start again" in harness.err
    assert "docker compose -p site start api" in harness.err


def test_down_status_logs_return_lifecycle_results(runtime, installed):
    runtime.runner.results[("docker", "compose", "logs")] = CommandResult(3)
    assert run_down(DownOptions(directory=installed), runtime) == LifecycleResult(exit_code=0)
    assert run_status(StatusOptions(directory=installed), runtime) == LifecycleResult(exit_code=0)
    assert run_logs(LogsOptions(directory=installed), runtime) == LifecycleResult(exit_code=3)


def test_logs_exit_status_reaches_the_shell(harness, installed):
    harness.runner.results[("docker", "compose", "logs")] = CommandResult(3)
    assert harness("logs", "--dir", str(installed)) == 3
