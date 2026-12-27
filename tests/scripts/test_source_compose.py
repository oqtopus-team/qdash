"""The Compose files the source tasks of the Taskfile run (scripts/source_compose.py)."""

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/source_compose.py"
SOURCE = ["compose.yaml", "deploy/compose.build.yaml"]


def _load(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    # Run as a script, its own directory is on sys.path.
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("source_compose", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ([], SOURCE),
        (["compose.override.yaml"], [*SOURCE, "compose.override.yaml"]),
        (["compose.override.yml"], [*SOURCE, "compose.override.yml"]),
        # Compose loads only the first of its supported names.
        (["compose.override.yaml", "compose.override.yml"], [*SOURCE, "compose.override.yml"]),
    ],
)
def test_the_site_override_comes_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, overrides: list[str], expected: list[str]
) -> None:
    for name in overrides:
        (tmp_path / name).write_text("services: {}\n")
    assert _load(monkeypatch).compose_files(tmp_path, {}) == expected


@pytest.mark.parametrize(
    ("env_text", "shell", "own_files"),
    [
        ("", {"COMPOSE_FILE": "site.yaml"}, True),
        ("COMPOSE_FILE=compose.yaml:site.yaml\n", {}, True),
        ("COMPOSE_FILE=\n", {}, False),
        ("# COMPOSE_FILE=site.yaml\n", {}, False),
        ("", {"COMPOSE_FILE": ""}, False),
    ],
)
def test_an_explicit_compose_file_wins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    env_text: str,
    shell: dict[str, str],
    *,
    own_files: bool,
) -> None:
    (tmp_path / ".env").write_text(env_text)
    (tmp_path / "compose.override.yaml").write_text("services: {}\n")
    command = _load(monkeypatch).compose_command(tmp_path, shell, ["up", "-d"])
    if own_files:
        assert command == ["docker", "compose", "up", "-d"]
    else:
        files = [part for name in [*SOURCE, "compose.override.yaml"] for part in ("-f", name)]
        assert command == ["docker", "compose", *files, "up", "-d"]


# The env files of a project, the shell variables, and whether they choose the Compose files.
ENV_FILE_CASES = {
    "yaml-style": ({".env": "COMPOSE_FILE: site.yaml\n"}, {}, True),
    "yaml-style-export": ({".env": "export COMPOSE_FILE: site.yaml\n"}, {}, True),
    "byte-order-mark": ({".env": "\ufeffCOMPOSE_FILE=site.yaml\n"}, {}, True),
    "named-env-file": (
        {".env": "", "other.env": "COMPOSE_FILE=site.yaml\n"},
        {"COMPOSE_ENV_FILES": "other.env"},
        True,
    ),
    "named-env-file-replaces-dotenv": (
        {".env": "COMPOSE_FILE=site.yaml\n", "other.env": "OTHER=1\n"},
        {"COMPOSE_ENV_FILES": "other.env"},
        False,
    ),
    "later-env-file-reads-the-earlier": (
        {"first.env": "NAME=site\n", "second.env": "COMPOSE_FILE=${NAME}.yaml\n"},
        {"COMPOSE_ENV_FILES": "first.env,second.env"},
        True,
    ),
    "named-in-dotenv-is-ignored": (
        {".env": "COMPOSE_ENV_FILES=other.env\n", "other.env": "COMPOSE_FILE=site.yaml\n"},
        {},
        False,
    ),
    **{
        f"disabled-{value}": (
            {".env": "COMPOSE_FILE=site.yaml\n"},
            {"COMPOSE_DISABLE_ENV_FILE": value},
            False,
        )
        for value in ("true", "1", "t", "T", "TRUE", "True")
    },
    "not-disabled": (
        {".env": "COMPOSE_FILE=site.yaml\n"},
        {"COMPOSE_DISABLE_ENV_FILE": "false"},
        True,
    ),
    "disabled-keeps-named-env-files": (
        {".env": "", "other.env": "COMPOSE_FILE=site.yaml\n"},
        {"COMPOSE_DISABLE_ENV_FILE": "true", "COMPOSE_ENV_FILES": "other.env"},
        True,
    ),
}


def _write_project(project: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (project / name).write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    ("files", "shell", "chosen"), ENV_FILE_CASES.values(), ids=ENV_FILE_CASES.keys()
)
def test_compose_file_is_read_from_the_env_files_compose_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, str],
    shell: dict[str, str],
    *,
    chosen: bool,
) -> None:
    _write_project(tmp_path, files)
    assert _load(monkeypatch).compose_files(tmp_path, shell) == ([] if chosen else SOURCE)


@pytest.mark.parametrize(
    ("files", "shell", "chosen"), ENV_FILE_CASES.values(), ids=ENV_FILE_CASES.keys()
)
def test_docker_compose_reads_the_same_env_files(
    tmp_path: Path, files: dict[str, str], shell: dict[str, str], *, chosen: bool
) -> None:
    """The expectations above are what the installed Docker Compose does."""
    if shutil.which("docker") is None:
        pytest.skip("Docker Compose CLI is not installed")
    _write_project(tmp_path, files)
    for name in ("compose", "site"):
        (tmp_path / f"{name}.yaml").write_text(f"services: {{{name}: {{image: x}}}}\n")
    environ = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "HOME"} or key.startswith("DOCKER_")
    }
    result = subprocess.run(
        ["docker", "compose", "config", "--services"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env={**environ, **shell},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["site" if chosen else "compose"]


@pytest.mark.parametrize(
    ("env_text", "shell", "warns"),
    [
        ("", {"COMPOSE_FILE": "compose.yaml"}, True),
        ("COMPOSE_FILE=compose.yaml:compose.override.yaml\n", {}, True),
        ("COMPOSE_PATH_SEPARATOR=,\nCOMPOSE_FILE=./compose.yaml,site.yaml\n", {}, True),
        ("", {"COMPOSE_FILE": "compose.yaml:deploy/compose.build.yaml"}, False),
        ("", {"COMPOSE_FILE": "site.yaml"}, False),
        ("", {"COMPOSE_FILE": ""}, False),
        ("", {}, False),
    ],
)
def test_a_compose_file_without_the_build_overlay_gets_a_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    env_text: str,
    shell: dict[str, str],
    *,
    warns: bool,
) -> None:
    (tmp_path / ".env").write_text(env_text)
    warning = _load(monkeypatch).bypass_warning(tmp_path, shell)
    assert (warning is not None) is warns
    if warning is not None:
        assert "without deploy/compose.build.yaml" in warning


@pytest.mark.parametrize(("compose_file", "warns"), [("site.yaml", False), ("compose.yaml", True)])
def test_the_script_runs_docker_compose_from_the_repository_root(
    tmp_path: Path, compose_file: str, *, warns: bool
) -> None:
    """The operator's COMPOSE_FILE is kept, with a warning on stderr when it skips the build."""
    stub = tmp_path / "docker"
    stub.write_text('#!/bin/sh\npwd\necho "$@"\nexit 3\n')
    stub.chmod(0o755)
    result = subprocess.run(  # noqa: S603 - the script under test with a stub docker
        [sys.executable, str(SCRIPT), "up", "-d"],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env={"PATH": f"{tmp_path}{os.pathsep}/usr/bin:/bin", "COMPOSE_FILE": compose_file},
    )
    assert result.returncode == 3, result.stderr
    assert result.stdout.splitlines() == [str(ROOT), "compose up -d"]
    assert ("warning: COMPOSE_FILE=compose.yaml" in result.stderr) is warns


SOURCE_TASKS = (
    "restart-api",
    "build-api",
    "build-workflow",
    "deploy-local",
    "deploy-local-emulator",
    "deploy-local-emulator-down",
    "deploy",
)


def test_the_source_tasks_run_the_source_stack() -> None:
    """A bare `docker compose` would run compose.yaml alone and pull the published images."""
    tasks = yaml.safe_load((ROOT / "Taskfile.yaml").read_text())["tasks"]
    for name in SOURCE_TASKS:
        commands = [command for command in tasks[name]["cmds"] if isinstance(command, str)]
        assert not any("docker compose" in command for command in commands), name
        assert any("scripts/source_compose.py" in command for command in commands), name
    assert (
        "docker compose --project-directory . -f deploy/compose.yaml up -d"
        in (tasks["deploy-image"]["cmds"])
    )


PROFILES_COMPOSE = """\
services:
  core: {image: x}
  agent: {image: x, profiles: [agent]}
  tunnel: {image: x, profiles: [tunnel]}
"""


@pytest.mark.parametrize(
    ("files", "shell", "expected"),
    [
        ({}, {}, "tunnel"),
        ({}, {"COMPOSE_PROFILES": "agent"}, "agent,tunnel"),
        ({".env": "COMPOSE_PROFILES=agent\n"}, {}, "agent,tunnel"),
        ({".env": "COMPOSE_PROFILES=agent\n"}, {"COMPOSE_PROFILES": ""}, "tunnel"),
        (
            {".env": "", "other.env": "COMPOSE_PROFILES=agent\n"},
            {"COMPOSE_ENV_FILES": "other.env"},
            "agent,tunnel",
        ),
        (
            {".env": "COMPOSE_PROFILES=agent\n"},
            {"COMPOSE_DISABLE_ENV_FILE": "true"},
            "tunnel",
        ),
    ],
)
def test_an_added_profile_keeps_the_selected_ones(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, str],
    shell: dict[str, str],
    expected: str,
) -> None:
    _write_project(tmp_path, files)
    environ = _load(monkeypatch).with_profile(tmp_path, shell, "tunnel")
    assert environ == {**shell, "COMPOSE_PROFILES": expected}
    if shutil.which("docker") is None:
        return
    (tmp_path / "compose.yaml").write_text(PROFILES_COMPOSE)
    docker = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "HOME"} or key.startswith("DOCKER_")
    }
    result = subprocess.run(
        ["docker", "compose", "config", "--services"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env={**docker, **environ},
    )
    assert result.returncode == 0, result.stderr
    assert set(result.stdout.split()) == {"core", *expected.split(",")}


DOCKER_STUB = """\
#!/bin/sh
echo "docker $*"
echo "profiles=$COMPOSE_PROFILES backend=$DEFAULT_BACKEND"
"""


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """The Taskfile and its deploy scripts in a directory of their own, with a stub docker."""
    project = tmp_path / "checkout"
    (project / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "Taskfile.yaml", project)
    for name in (
        "check_deploy_config.py",
        "knowledge-pull.sh",
        "run_with_compose_env.py",
        "source_compose.py",
    ):
        shutil.copy(ROOT / "scripts" / name, project / "scripts")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(DOCKER_STUB)
    (bin_dir / "docker").chmod(0o755)
    (bin_dir / "python3").symlink_to(Path(sys.executable).resolve())
    return project


def _task(checkout: Path, name: str, shell: dict[str, str]) -> subprocess.CompletedProcess[str]:
    task = shutil.which("task")
    if task is None:
        pytest.skip("Go Task is not installed")
    return subprocess.run(  # noqa: S603 - the repository Taskfile with a stub docker
        [task, name],
        capture_output=True,
        text=True,
        check=False,
        cwd=checkout,
        env={
            "PATH": f"{checkout.parent / 'bin'}{os.pathsep}/usr/bin:/bin",
            "HOME": str(checkout.parent),
            **shell,
        },
    )


UP = "docker compose -f compose.yaml -f deploy/compose.build.yaml up -d --build --remove-orphans"


@pytest.mark.parametrize(("name", "profiles"), [("deploy", "agent,tunnel"), ("deploy-local", "")])
def test_the_deploy_tasks_accept_a_byte_order_mark(
    checkout: Path, name: str, profiles: str
) -> None:
    (checkout / ".env").write_text(
        "\ufeffDEFAULT_BACKEND=qubex\nCOMPOSE_PROFILES=agent\n", encoding="utf-8"
    )
    result = _task(checkout, name, {})
    assert result.returncode == 0, result.stderr
    assert "KNOWLEDGE_REPO_URL not set" in result.stdout
    # Compose reads .env itself; the task puts nothing else of it into the shell.
    assert result.stdout.splitlines()[-2:] == [UP, f"profiles={profiles} backend="]


@pytest.mark.parametrize(
    ("dotenv", "other", "shell", "ok"),
    [
        ("qubex", "fake", {"COMPOSE_ENV_FILES": "other.env"}, False),
        ("fake", "qubex", {"COMPOSE_ENV_FILES": "other.env"}, True),
        ("fake", "fake", {"COMPOSE_DISABLE_ENV_FILE": "true"}, True),
    ],
)
@pytest.mark.parametrize("name", ["deploy", "deploy-local"])
def test_the_deploy_tasks_check_the_env_files_compose_reads(
    checkout: Path, name: str, dotenv: str, other: str, shell: dict[str, str], *, ok: bool
) -> None:
    (checkout / ".env").write_text(f"DEFAULT_BACKEND={dotenv}\nCOMPOSE_FILE=site.yaml\n")
    (checkout / "other.env").write_text(f"DEFAULT_BACKEND={other}\n")
    result = _task(checkout, name, shell)
    assert (result.returncode == 0) is ok, result.stderr
    assert ("DEFAULT_BACKEND=fake is no longer supported" in result.stderr) is not ok
    # COMPOSE_FILE of the unread .env does not choose the files either.
    assert (UP in result.stdout) is ok


def test_knowledge_pull_reads_only_its_settings_from_the_env_files(checkout: Path) -> None:
    git = checkout.parent / "bin/git"
    git.write_text('#!/bin/sh\necho "git $*"\necho "backend=$DEFAULT_BACKEND"\n')
    git.chmod(0o755)
    (checkout / ".env").write_text(
        "\ufeffKNOWLEDGE_REPO_URL=https://example.com/knowledge.git\nDEFAULT_BACKEND=qubex\n",
        encoding="utf-8",
    )
    result = _task(checkout, "knowledge-pull", {})
    assert result.returncode == 0, result.stderr
    clone = "git clone --depth 1 https://example.com/knowledge.git config/task-knowledge"
    assert result.stdout.splitlines()[-2:] == [clone, "backend="]


MISSING_ENV_FILE = "COMPOSE_ENV_FILES names 'missing.env', which is not a file"


@pytest.mark.parametrize(
    "name", ["deploy", "deploy-local", "deploy-local-emulator", "deploy-image"]
)
def test_a_missing_named_env_file_fails_before_git_or_docker(checkout: Path, name: str) -> None:
    """The knowledge pull resets a checkout, so nothing may run before the refusal."""
    called = checkout.parent / "called"
    for command in ("git", "docker"):
        stub = checkout.parent / "bin" / command
        stub.write_text(f'#!/bin/sh\necho "{command} $*" >> "{called}"\n')
        stub.chmod(0o755)
    (checkout / "base.env").write_text(
        "DEFAULT_BACKEND=qubex\nKNOWLEDGE_REPO_URL=https://example.com/knowledge.git\n"
    )
    result = _task(checkout, name, {"COMPOSE_ENV_FILES": "base.env,missing.env"})
    assert result.returncode != 0
    assert MISSING_ENV_FILE in result.stderr
    assert not called.exists()

    # With the file in place, the same task reaches docker.
    (checkout / "missing.env").write_text("")
    assert _task(checkout, name, {"COMPOSE_ENV_FILES": "base.env,missing.env"}).returncode == 0
    assert "docker compose" in called.read_text()


@pytest.mark.parametrize(
    "arguments",
    [
        ["source_compose.py", "down"],
        ["source_compose.py", "--add-profile", "tunnel", "up"],
        ["run_with_compose_env.py", "NAME", "--", "docker", "version"],
    ],
)
def test_the_scripts_refuse_a_missing_named_env_file(checkout: Path, arguments: list[str]) -> None:
    script, *rest = arguments
    result = subprocess.run(  # noqa: S603 - the scripts under test with a stub docker
        [sys.executable, str(checkout / "scripts" / script), *rest],
        capture_output=True,
        text=True,
        check=False,
        cwd=checkout,
        env={
            "PATH": f"{checkout.parent / 'bin'}{os.pathsep}/usr/bin:/bin",
            "COMPOSE_ENV_FILES": "missing.env",
        },
    )
    assert result.returncode == 1
    assert MISSING_ENV_FILE in result.stderr
    assert "Traceback" not in result.stderr
    assert result.stdout == ""
