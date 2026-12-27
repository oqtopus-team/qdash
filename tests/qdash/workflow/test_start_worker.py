"""The worker entrypoint runs its setup scripts, then becomes the Prefect worker."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import pytest

from qdash.workflow import start_worker

_PREFECT_LOG_FILE = "PREFECT_LOGGING_HANDLERS_FILE_FILENAME"


@pytest.fixture(autouse=True)
def _restore_exported_dirs(monkeypatch: pytest.MonkeyPatch) -> None:
    """main() rewrites these variables in place; record them so each test restores them."""
    for name in (
        "QDASH_CONFIG_DIR",
        "QDASH_CONFIG_OVERRIDE_DIR",
        "CALIB_DATA_PATH",
        *start_worker.RESOURCE_DEFAULTS,
    ):
        if name in os.environ:
            monkeypatch.setenv(name, os.environ[name])
        else:
            monkeypatch.setenv(name, "")
            monkeypatch.delenv(name)


def test_the_entrypoint_replaces_itself_with_the_prefect_worker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    calls: list[tuple[str, object]] = []
    # main() sets this with setdefault; monkeypatch restores it afterwards.
    monkeypatch.setenv("PREFECT_LOGGING_SETTINGS_PATH", "/unused")
    # main() prepends the interpreter's bin directory; monkeypatch restores PATH afterwards.
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    for name in ("QDASH_WORK_POOL", "QDASH_WORKER_ROLE", "QDASH_LOG_DIR", _PREFECT_LOG_FILE):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(start_worker, "setup_logging", lambda service_name: None)
    monkeypatch.setattr(start_worker, "Path", lambda value: tmp_path / str(value).lstrip("/"))
    monkeypatch.setattr(
        start_worker.subprocess, "run", lambda argv, **_: calls.append(("run", argv[-1]))
    )
    monkeypatch.setattr(
        start_worker.os, "execvp", lambda file, argv: calls.append(("exec", (file, argv)))
    )

    start_worker.main([])

    assert calls == [
        ("run", "setup_work_pool.py"),
        ("run", "register_system_flows.py"),
        ("run", "relocate_user_flow_deployments.py"),
        ("run", "setup_automations.py"),
        ("exec", ("prefect", ["prefect", "worker", "start", "--pool", "user-flows-pool"])),
    ]


class _Recorder:
    """Records the setup scripts run (with their pool) and the exec'd worker command."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.runs: list[tuple[list[str], str | None]] = []
        self.exec: list[str] | None = None
        monkeypatch.setattr(start_worker, "setup_logging", lambda service_name: None)
        monkeypatch.setattr(start_worker.subprocess, "run", self._run)
        monkeypatch.setattr(start_worker.os, "execvp", self._exec)

    def _run(self, argv: list[str], **kwargs: Any) -> None:
        assert kwargs["cwd"] == start_worker._SCRIPT_DIR
        self.runs.append((argv[1:], kwargs["env"].get("QDASH_WORK_POOL")))

    def _exec(self, file: str, argv: list[str]) -> None:
        self.exec = argv


@pytest.fixture
def worker_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """A host without /app: logs go to a temporary QDASH_LOG_DIR."""
    for name in ("QDASH_WORK_POOL", "QDASH_WORKER_ROLE", _PREFECT_LOG_FILE):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PREFECT_LOGGING_SETTINGS_PATH", "/unused")
    monkeypatch.setenv("QDASH_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))


@pytest.mark.usefixtures("worker_env")
@pytest.mark.parametrize(
    ("argv", "env"),
    [
        (["--backend-only", "--pool", "lab-pool"], {}),
        (["--role", "backend"], {"QDASH_WORK_POOL": "lab-pool"}),
        ([], {"QDASH_WORKER_ROLE": "Backend", "QDASH_WORK_POOL": "lab-pool"}),
    ],
)
def test_a_backend_worker_registers_only_its_pools_system_flows(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], env: dict[str, str]
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    recorder = _Recorder(monkeypatch)

    start_worker.main(argv)

    assert recorder.runs == [(["register_system_flows.py", "--backend-only"], "lab-pool")]
    assert recorder.exec == ["prefect", "worker", "start", "--pool", "lab-pool"]


@pytest.mark.usefixtures("worker_env")
@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--backend-only"], "backend's own work_pool"),
        (["--pool", "Lab Pool"], "Invalid work pool name"),
        # The default role registers the agent candidate apply flow, which the API reaches
        # on the default pool only.
        (["--pool", "lab-pool"], "The default worker serves user-flows-pool"),
        (["--role", "default", "--pool", "lab-pool"], "QDASH_WORKER_ROLE=backend"),
    ],
)
def test_startup_refuses_a_misconfigured_worker(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], message: str
) -> None:
    recorder = _Recorder(monkeypatch)

    with pytest.raises(SystemExit, match=message):
        start_worker.main(argv)

    assert recorder.runs == []
    assert recorder.exec is None


@pytest.mark.usefixtures("worker_env")
def test_an_unknown_role_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QDASH_WORKER_ROLE", "scheduler")
    _Recorder(monkeypatch)

    with pytest.raises(SystemExit, match="Invalid QDASH_WORKER_ROLE"):
        start_worker.main([])


@pytest.mark.usefixtures("worker_env")
def test_logs_go_to_qdash_log_dir_outside_the_container(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """Prefect's file handler follows QDASH_LOG_DIR instead of /app/logs/prefect.log."""
    _Recorder(monkeypatch)

    start_worker.main(["--pool", "lab-pool", "--backend-only"])

    assert (tmp_path / "logs").is_dir()
    assert start_worker.os.environ[_PREFECT_LOG_FILE] == str(tmp_path / "logs" / "prefect.log")


def test_log_dir_falls_back_to_the_state_dir_without_app(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("")
    monkeypatch.delenv("QDASH_LOG_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(start_worker, "_CONTAINER_LOG_DIR", str(blocked / "logs"))

    assert start_worker._prepare_log_dir() == tmp_path / "state" / "qdash" / "logs"


def test_a_configured_log_dir_that_cannot_be_created_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("")
    monkeypatch.setenv("QDASH_LOG_DIR", str(blocked / "logs"))

    with pytest.raises(NotADirectoryError):
        start_worker._prepare_log_dir()


def test_prefect_logging_falls_back_to_the_repository_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """Without /app/config, a source checkout's prefect.yaml is used."""
    monkeypatch.delenv("PREFECT_LOGGING_SETTINGS_PATH", raising=False)
    monkeypatch.delenv(_PREFECT_LOG_FILE, raising=False)
    monkeypatch.setattr(start_worker, "_prefect_logging_yaml_path", lambda: tmp_path / "missing")

    start_worker._configure_prefect_logging(tmp_path / "logs")

    configured = start_worker.os.environ["PREFECT_LOGGING_SETTINGS_PATH"]
    assert configured == str(start_worker._local_prefect_logging_yaml_path())
    assert configured.endswith("config/app/logging/prefect.yaml")


@pytest.mark.usefixtures("worker_env")
def test_the_default_worker_refuses_a_backend_pool_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QDASH_WORK_POOL", "lab-pool")
    recorder = _Recorder(monkeypatch)

    with pytest.raises(SystemExit, match="The default worker serves user-flows-pool"):
        start_worker.main([])

    assert recorder.runs == []


@pytest.mark.usefixtures("worker_env")
def test_a_relative_log_dir_reaches_the_setup_scripts_as_an_absolute_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """The setup scripts run from the workflow directory, so they get the absolute path."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("QDASH_LOG_DIR", "relative/logs")
    log_dirs: list[str] = []
    recorder = _Recorder(monkeypatch)
    record_run = recorder._run

    def run(argv: list[str], **kwargs: Any) -> None:
        log_dirs.append(kwargs["env"]["QDASH_LOG_DIR"])
        record_run(argv, **kwargs)

    monkeypatch.setattr(start_worker.subprocess, "run", run)

    start_worker.main(["--backend-only", "--pool", "lab-pool"])

    expected = str((tmp_path / "relative" / "logs").resolve())
    assert log_dirs == [expected]
    assert (tmp_path / "relative" / "logs").is_dir()
    assert start_worker.os.environ[_PREFECT_LOG_FILE] == f"{expected}/prefect.log"


@pytest.mark.usefixtures("worker_env")
def test_the_worker_runs_the_prefect_next_to_its_python(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """An unactivated virtual environment still starts its own prefect, not another one."""
    venv_bin = tmp_path / ".venv-my-lab" / "bin"
    monkeypatch.setattr(start_worker.sys, "executable", str(venv_bin / "python"))
    monkeypatch.setenv("PATH", os.pathsep.join(["/other/venv/bin", "/usr/bin"]))
    path_at_exec: list[str] = []
    recorder = _Recorder(monkeypatch)
    monkeypatch.setattr(
        start_worker.os,
        "execvp",
        lambda file, argv: path_at_exec.append(start_worker.os.environ["PATH"]),
    )

    start_worker.main(["--backend-only", "--pool", "lab-pool"])

    assert path_at_exec == [os.pathsep.join([str(venv_bin), "/other/venv/bin", "/usr/bin"])]
    assert recorder.runs[0][0] == ["register_system_flows.py", "--backend-only"]


def test_an_activated_environment_keeps_its_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(start_worker.sys, "executable", "/venv/bin/python")
    monkeypatch.setenv("PATH", os.pathsep.join(["/venv/bin", "/usr/bin"]))

    start_worker._prefer_own_environment()

    assert start_worker.os.environ["PATH"] == os.pathsep.join(["/venv/bin", "/usr/bin"])


def _unset_prefect_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unset the variables the worker sets, recording them so the test restores them."""
    for name in ("PREFECT_LOGGING_SETTINGS_PATH", _PREFECT_LOG_FILE):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


def test_prefect_logging_prefers_the_qdash_config_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """A host worker reads prefect.yaml from QDASH_CONFIG_DIR before /app/config."""
    configured = tmp_path / "lab" / "app" / "logging" / "prefect.yaml"
    configured.parent.mkdir(parents=True)
    configured.write_text("version: 1\n")
    container = tmp_path / "container.yaml"
    container.write_text("version: 1\n")
    monkeypatch.setenv("QDASH_CONFIG_DIR", str(tmp_path / "lab"))
    _unset_prefect_logging(monkeypatch)
    monkeypatch.setattr(start_worker, "_prefect_logging_yaml_path", lambda: container)

    start_worker._configure_prefect_logging(tmp_path / "logs")

    assert start_worker.os.environ["PREFECT_LOGGING_SETTINGS_PATH"] == str(configured.resolve())


def test_prefect_logging_skips_a_qdash_config_dir_without_prefect_yaml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    container = tmp_path / "container.yaml"
    container.write_text("version: 1\n")
    monkeypatch.setenv("QDASH_CONFIG_DIR", str(tmp_path / "lab"))
    _unset_prefect_logging(monkeypatch)
    monkeypatch.setattr(start_worker, "_prefect_logging_yaml_path", lambda: container)

    start_worker._configure_prefect_logging(tmp_path / "logs")

    assert start_worker.os.environ["PREFECT_LOGGING_SETTINGS_PATH"] == str(container)


def test_an_explicit_prefect_logging_path_wins_over_qdash_config_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    configured = tmp_path / "lab" / "app" / "logging" / "prefect.yaml"
    configured.parent.mkdir(parents=True)
    configured.write_text("version: 1\n")
    monkeypatch.setenv("QDASH_CONFIG_DIR", str(tmp_path / "lab"))
    _unset_prefect_logging(monkeypatch)
    monkeypatch.setenv("PREFECT_LOGGING_SETTINGS_PATH", "/explicit/prefect.yaml")

    start_worker._configure_prefect_logging(tmp_path / "logs")

    assert start_worker.os.environ["PREFECT_LOGGING_SETTINGS_PATH"] == "/explicit/prefect.yaml"


@pytest.mark.usefixtures("worker_env")
def test_relative_config_and_calib_data_dirs_reach_the_setup_scripts_as_absolute_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """The setup scripts run from the workflow directory, so they get absolute paths."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("QDASH_CONFIG_DIR", "./config")
    monkeypatch.setenv("CALIB_DATA_PATH", " ./calib_data ")
    seen: list[tuple[str, str]] = []
    recorder = _Recorder(monkeypatch)
    record_run = recorder._run

    def run(argv: list[str], **kwargs: Any) -> None:
        seen.append((kwargs["env"]["QDASH_CONFIG_DIR"], kwargs["env"]["CALIB_DATA_PATH"]))
        record_run(argv, **kwargs)

    monkeypatch.setattr(start_worker.subprocess, "run", run)

    start_worker.main(["--backend-only", "--pool", "lab-pool"])

    expected = (str((tmp_path / "config").resolve()), str((tmp_path / "calib_data").resolve()))
    assert seen == [expected]
    assert (os.environ["QDASH_CONFIG_DIR"], os.environ["CALIB_DATA_PATH"]) == expected


@pytest.mark.usefixtures("worker_env")
def test_unset_or_blank_config_and_calib_data_dirs_stay_as_they_are(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("QDASH_CONFIG_DIR", raising=False)
    monkeypatch.setenv("CALIB_DATA_PATH", "  ")
    _Recorder(monkeypatch)

    start_worker.main(["--backend-only", "--pool", "lab-pool"])

    assert "QDASH_CONFIG_DIR" not in os.environ
    assert os.environ["CALIB_DATA_PATH"] == "  "


def test_prefect_logging_prefers_the_override_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """A site prefect.yaml in the override layer replaces the base one."""
    override = tmp_path / "site" / "app" / "logging" / "prefect.yaml"
    configured = tmp_path / "lab" / "app" / "logging" / "prefect.yaml"
    for path in (override, configured):
        path.parent.mkdir(parents=True)
        path.write_text("version: 1\n")
    monkeypatch.setenv("QDASH_CONFIG_OVERRIDE_DIR", str(tmp_path / "site"))
    monkeypatch.setenv("QDASH_CONFIG_DIR", str(tmp_path / "lab"))
    _unset_prefect_logging(monkeypatch)

    start_worker._configure_prefect_logging(tmp_path / "logs")

    assert start_worker.os.environ["PREFECT_LOGGING_SETTINGS_PATH"] == str(override.resolve())


def test_prefect_logging_skips_an_override_dir_without_prefect_yaml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    configured = tmp_path / "lab" / "app" / "logging" / "prefect.yaml"
    configured.parent.mkdir(parents=True)
    configured.write_text("version: 1\n")
    monkeypatch.setenv("QDASH_CONFIG_OVERRIDE_DIR", str(tmp_path / "site"))
    monkeypatch.setenv("QDASH_CONFIG_DIR", str(tmp_path / "lab"))
    _unset_prefect_logging(monkeypatch)

    start_worker._configure_prefect_logging(tmp_path / "logs")

    assert start_worker.os.environ["PREFECT_LOGGING_SETTINGS_PATH"] == str(configured.resolve())


@pytest.mark.usefixtures("worker_env")
def test_the_worker_applies_the_compose_resource_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OMP_NUM_THREADS", "4")
    monkeypatch.setenv("MKL_NUM_THREADS", " ")
    for name in ("OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS", "QDASH_MONGO_MAX_POOL_SIZE"):
        monkeypatch.delenv(name, raising=False)
    seen: list[dict[str, str]] = []
    recorder = _Recorder(monkeypatch)
    record_run = recorder._run

    def run(argv: list[str], **kwargs: Any) -> None:
        seen.append({name: kwargs["env"][name] for name in start_worker.RESOURCE_DEFAULTS})
        record_run(argv, **kwargs)

    monkeypatch.setattr(start_worker.subprocess, "run", run)

    start_worker.main(["--backend-only", "--pool", "lab-pool"])

    expected = {
        "OMP_NUM_THREADS": "4",
        "OPENBLAS_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
        "QDASH_MONGO_MAX_POOL_SIZE": "10",
    }
    assert seen == [expected]
    assert {name: os.environ[name] for name in expected} == expected


@pytest.mark.parametrize("compose_file", ["compose.yaml", "deploy/compose.yaml"])
def test_resource_defaults_match_the_compose_worker(compose_file: str) -> None:
    text = (Path(__file__).resolve().parents[3] / compose_file).read_text()
    for name, value in start_worker.RESOURCE_DEFAULTS.items():
        match = re.search(rf"^\s+{name}: \$\{{{name}:-([^}}]*)\}}$", text, re.MULTILINE)
        assert match is not None, f"{compose_file} sets no default for {name}"
        assert match.group(1) == value, name
