from __future__ import annotations

import stat

from qdash_cli.infra.runner import CommandResult

STAMP = "20261209-133005"


def test_backup_dry_run_changes_nothing(harness, installed):
    assert harness("backup", "--dry-run", str(installed)) == 0
    assert not (installed / "backups").exists()
    assert harness.runner.calls == []
    assert f"backups/{STAMP}" in harness.out
    assert "sh -c 'exec mongodump" in harness.out
    password = next(
        line.split("=", 1)[1]
        for line in (installed / ".env").read_text().splitlines()
        if line.startswith("MONGO_INITDB_ROOT_PASSWORD=")
    )
    assert password not in harness.out


def test_backup_copies_settings_and_dumps_mongo(harness, installed):
    assert harness("backup", str(installed)) == 0
    target = installed / "backups" / STAMP
    assert (target / ".env").read_text() == (installed / ".env").read_text()
    assert (target / "compose.yaml").is_file()
    assert (target / "mongo.archive.gz").read_bytes() == b"archive"
    assert stat.S_IMODE(target.stat().st_mode) == 0o700
    assert stat.S_IMODE((target / ".env").stat().st_mode) == 0o600
    [call] = [c for c in harness.runner.calls if c.kind == "to_file"]
    assert call.argv[:7] == ["docker", "compose", "exec", "-T", "mongo", "sh", "-c"]
    assert "--archive --gzip" in call.argv[7]
    assert "$MONGO_INITDB_ROOT_PASSWORD" in call.argv[7]


def test_backup_out_option(harness, installed, tmp_path):
    out = tmp_path / "elsewhere"
    assert harness("backup", "--out", str(out), str(installed)) == 0
    assert (out / STAMP / "mongo.archive.gz").is_file()


def test_backup_failure_removes_partial_archive(harness, installed):
    harness.runner.results[("docker", "compose", "exec")] = CommandResult(
        1, stderr="no such service: mongo"
    )
    assert harness("backup", str(installed)) == 1
    assert "mongodump failed: no such service: mongo" in harness.err
    assert not (installed / "backups" / STAMP / "mongo.archive.gz").exists()


def test_backup_refuses_existing_target(harness, installed):
    (installed / "backups" / STAMP).mkdir(parents=True)
    assert harness("backup", str(installed)) == 1
    assert "already exists" in harness.err
