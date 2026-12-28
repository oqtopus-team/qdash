"""The Compose files the source tasks of the Taskfile run (scripts/source_compose.py)."""

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tomllib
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
    "restart-worker",
    "build-api",
    "build-workflow",
    "deploy-local-emulator",
    "deploy-local-emulator-down",
)


def test_the_source_tasks_run_the_source_stack() -> None:
    """A bare `docker compose` would run compose.yaml alone and pull the published images."""
    tasks = yaml.safe_load((ROOT / "Taskfile.yaml").read_text())["tasks"]
    for name in SOURCE_TASKS:
        commands = [command for command in tasks[name]["cmds"] if isinstance(command, str)]
        assert not any("docker compose" in command for command in commands), name
        assert any("scripts/source_compose.py" in command for command in commands), name
    assert tasks["deploy"]["cmds"] == ['"{{.ROOT_DIR}}/scripts/deploy.sh" --tunnel']
    assert tasks["deploy-local"]["cmds"] == ['"{{.ROOT_DIR}}/scripts/deploy.sh"']
    assert (
        "docker compose --project-directory . -f deploy/compose.yaml up -d"
        in (tasks["deploy-image"]["cmds"])
    )


def test_only_deploy_image_calls_docker_compose_directly() -> None:
    tasks = yaml.safe_load((ROOT / "Taskfile.yaml").read_text())["tasks"]
    direct = {name for name, task in tasks.items() if "docker compose" in yaml.safe_dump(task)}
    assert direct == {"deploy-image"}


def test_the_mise_tasks_reach_the_source_stack_without_recursion() -> None:
    mise = tomllib.loads((ROOT / "mise.toml").read_text())["tasks"]
    recreate = "./scripts/compose.sh up -d --build --force-recreate"
    assert mise["compose"]["run"] == "./scripts/compose.sh"
    assert mise["build"]["run"] == "./scripts/compose.sh build"
    assert mise["restart-api"]["run"] == f"{recreate} api"
    assert mise["restart-worker"]["run"] == f"{recreate} user-flow-worker"
    assert mise["deploy"]["run"] == "./scripts/deploy.sh --tunnel"
    assert mise["deploy-local"]["run"] == "./scripts/deploy.sh"
    # Nothing the Taskfile runs may start a mise task, which could call the Taskfile again.
    tasks = yaml.safe_load((ROOT / "Taskfile.yaml").read_text())["tasks"]
    for name, task in tasks.items():
        commands = [
            command if isinstance(command, str) else str(command.get("cmd", ""))
            for command in task.get("cmds", [])
        ]
        assert not any(
            re.search(r"^\s*mise (run|r)\b", command, re.MULTILINE) for command in commands
        ), name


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
REVISION_STUB = '#!/bin/sh\necho "$* revision=${QDASH_BUILD_REVISION-unset}"\n'


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """The Taskfile and its deploy scripts in a directory of their own, with a stub docker."""
    project = tmp_path / "checkout"
    (project / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "Taskfile.yaml", project)
    for name in (
        "check_deploy_config.py",
        "ci.sh",
        "compose.sh",
        "deploy.sh",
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


def _deploy(
    checkout: Path, *arguments: str, shell: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run deploy.sh from another directory, with neither task nor mise on PATH."""
    return subprocess.run(  # noqa: S603 - the script under test with a stub docker
        [str(checkout / "scripts/deploy.sh"), *arguments],
        capture_output=True,
        text=True,
        check=False,
        cwd=checkout.parent,
        env={"PATH": f"{checkout.parent / 'bin'}{os.pathsep}/usr/bin:/bin", **(shell or {})},
    )


@pytest.mark.parametrize(
    ("arguments", "extra", "profiles"),
    [
        ([], "", ""),
        (["--tunnel"], "", "agent,tunnel"),
        (["--force-recreate", "--tunnel", "api"], " --force-recreate api", "agent,tunnel"),
        (["--tunnel", "--", "--no-deps", "api"], " --no-deps api", "agent,tunnel"),
        (["--", "--help"], " --help", ""),
    ],
)
def test_deploy_checks_pulls_and_starts_the_source_stack(
    checkout: Path, arguments: list[str], extra: str, profiles: str
) -> None:
    (checkout / ".env").write_text("DEFAULT_BACKEND=qubex\nCOMPOSE_PROFILES=agent\n")
    result = _deploy(checkout, *arguments)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "KNOWLEDGE_REPO_URL not set, skipping pull",
        UP + extra,
        f"profiles={profiles} backend=",
    ]


@pytest.mark.parametrize("option", ["-h", "--help"])
def test_deploy_help_starts_nothing(checkout: Path, option: str) -> None:
    result = _deploy(checkout, "--tunnel", option)
    assert result.returncode == 0
    assert result.stdout.startswith("Usage: deploy.sh [--tunnel]")
    assert "docker compose -f" not in result.stdout
    assert os.access(ROOT / "scripts/deploy.sh", os.X_OK)


@pytest.mark.parametrize(
    ("problem", "message"),
    [
        ("backend-yaml", "rename it to config/app/plugins.yaml"),
        ("env", "DEFAULT_BACKEND=fake is no longer supported"),
        ("python", "deploy.sh: python3 on PATH is missing or older than 3.10"),
    ],
)
def test_deploy_refuses_before_git_or_docker(checkout: Path, problem: str, message: str) -> None:
    bin_dir = checkout.parent / "bin"
    (bin_dir / "git").write_text("#!/bin/sh\necho git\n")
    (bin_dir / "git").chmod(0o755)
    env = "KNOWLEDGE_REPO_URL=https://example.com/knowledge.git\n"
    if problem == "backend-yaml":
        (checkout / "config/app").mkdir(parents=True)
        (checkout / "config/app/backend.yaml").touch()
    elif problem == "env":
        env += "DEFAULT_BACKEND=fake\n"
    else:
        (bin_dir / "python3").unlink()
        (bin_dir / "python3").write_text("#!/bin/sh\nexit 1\n")
        (bin_dir / "python3").chmod(0o755)
    (checkout / ".env").write_text(env)

    result = _deploy(checkout)

    assert result.returncode == 1
    assert message in result.stderr
    assert result.stdout == ""


def test_deploy_stops_when_the_knowledge_pull_fails(checkout: Path) -> None:
    git = checkout.parent / "bin/git"
    git.write_text("#!/bin/sh\nexit 7\n")
    git.chmod(0o755)
    (checkout / ".env").write_text("KNOWLEDGE_REPO_URL=https://example.com/knowledge.git\n")
    result = _deploy(checkout)
    assert result.returncode != 0
    assert "docker" not in result.stdout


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


@pytest.mark.parametrize(
    ("dotenv", "shell", "created"),
    [
        ("", {}, "data/plugins/qubex"),
        ("QDASH_HOME=./site\n", {}, "site/data/plugins/qubex"),
        ("QDASH_HOME=~/site\n", {}, "../site/data/plugins/qubex"),
        ("QDASH_HOME=./site\nCONFIG_PATH=./chips\n", {}, "chips"),
        ("QDASH_HOME=./site\nQUBEX_CONFIG_PATH=./tree\nCONFIG_PATH=./chips\n", {}, "tree"),
        ("QDASH_HOME=./site\n", {"QDASH_HOME": "./shell"}, "shell/data/plugins/qubex"),
        (
            "QDASH_HOME=./site\n",
            {"COMPOSE_ENV_FILES": "other.env"},
            "other/data/plugins/qubex",
        ),
    ],
)
def test_setup_plugins_creates_the_qubex_directory_compose_mounts(
    checkout: Path, dotenv: str, shell: dict[str, str], created: str
) -> None:
    for command in ("uv", "bun"):
        stub = checkout.parent / "bin" / command
        stub.write_text("#!/bin/sh\n")
        stub.chmod(0o755)
    (checkout / ".env").write_text(dotenv)
    (checkout / "other.env").write_text("QDASH_HOME=./other\n")
    result = _task(checkout, "setup-plugins", shell)
    assert result.returncode == 0, result.stderr
    assert (checkout / created).is_dir()
    assert (checkout / "data").exists() is created.startswith("data/")


def test_setup_plugins_goes_on_without_a_directory_it_cannot_create(checkout: Path) -> None:
    for command in ("uv", "bun"):
        stub = checkout.parent / "bin" / command
        stub.write_text(f'#!/bin/sh\necho "{command} $*"\n')
        stub.chmod(0o755)
    (checkout / "blocked").write_text("a file")
    (checkout / ".env").write_text("QDASH_HOME=./blocked\n")
    result = _task(checkout, "setup-plugins", {})
    assert result.returncode == 0, result.stderr
    assert "warning: create ./blocked/data/plugins/qubex by hand" in result.stderr
    assert "bun install --frozen-lockfile" in result.stdout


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


def _commit(repository: Path, message: str = "Initial") -> str:
    """Make ``repository`` a Git repository with one commit, and return the commit."""
    environ = {
        "PATH": os.environ["PATH"],
        "HOME": str(repository),
        "GIT_CONFIG_NOSYSTEM": "1",
        **dict.fromkeys(("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"), "Test"),
        **dict.fromkeys(("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"), "test@example.com"),
    }

    def git(*arguments: str) -> str:
        return subprocess.run(  # noqa: S603
            ["git", *arguments],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
            cwd=repository,
            env=environ,
        ).stdout.strip()

    git("init", "--quiet")
    git("commit", "--quiet", "--allow-empty", "-m", message)
    return git("rev-parse", "HEAD")


def _build_revision(
    checkout: Path, shell: dict[str, str] | None = None, options: tuple[str, ...] = ()
) -> str:
    """The QDASH_BUILD_REVISION docker sees when the script builds in ``checkout``."""
    (checkout.parent / "bin/docker").write_text(REVISION_STUB)
    git = shutil.which("git")
    assert git is not None
    result = subprocess.run(  # noqa: S603 - the script under test with a stub docker
        [sys.executable, str(checkout / "scripts/source_compose.py"), *options, "build", "api"],
        capture_output=True,
        text=True,
        check=False,
        cwd=checkout.parent,
        env={
            "PATH": os.pathsep.join(
                [str(checkout.parent / "bin"), str(Path(git).parent), "/usr/bin", "/bin"]
            ),
            **(shell or {}),
        },
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    command, _, revision = result.stdout.strip().rpartition(" revision=")
    files = ["-f", "compose.yaml", "-f", "deploy/compose.build.yaml"]
    assert command == " ".join(["compose", *files, *options, "build", "api"])
    return revision


def test_a_build_records_the_checked_out_commit(checkout: Path) -> None:
    commit = _commit(checkout)
    assert re.fullmatch(r"[0-9a-f]{40}", commit)
    assert _build_revision(checkout) == commit


@pytest.mark.parametrize("revision", ["release-candidate", ""])
def test_a_revision_of_the_operator_wins(checkout: Path, revision: str) -> None:
    _commit(checkout)
    assert _build_revision(checkout, {"QDASH_BUILD_REVISION": revision}) == revision


def test_a_revision_in_the_env_file_is_left_to_compose(checkout: Path) -> None:
    """A shell value would win over the one Compose reads from .env."""
    _commit(checkout)
    (checkout / ".env").write_text("QDASH_BUILD_REVISION=release-candidate\n")
    assert _build_revision(checkout) == "unset"


def test_a_directory_without_git_builds_without_a_revision(checkout: Path) -> None:
    assert _build_revision(checkout) == "unset"


def test_a_repository_around_the_source_tree_is_not_its_revision(checkout: Path) -> None:
    _commit(checkout.parent)
    assert _build_revision(checkout) == "unset"


def test_an_exported_git_dir_is_not_the_revision(checkout: Path, tmp_path: Path) -> None:
    """A Git hook exports GIT_DIR, with which Git answers from any directory."""
    other = tmp_path / "other"
    other.mkdir()
    commit = _commit(other)
    git_dir = {"GIT_DIR": str(other / ".git")}
    assert _build_revision(checkout, git_dir) == "unset"
    assert _build_revision(checkout, {**git_dir, "GIT_WORK_TREE": str(checkout)}) == "unset"

    own = _commit(checkout, "Another")
    assert own != commit
    assert _build_revision(checkout, git_dir) == own


@pytest.mark.parametrize(
    ("options", "kept"),
    [
        (("--env-file", "site.env"), True),
        (("--env-file=site.env",), True),
        (("--profile", "agent", "--env-file", "site.env"), True),
        (("--env-file", "site.env", "--env-file=empty.env"), True),
        (("--env-file", "empty.env"), False),
        # The value of another option, not an env file.
        (("--profile", "--env-file=site.env"), False),
    ],
)
def test_a_revision_in_a_named_env_file_is_left_to_compose(
    checkout: Path, options: tuple[str, ...], *, kept: bool
) -> None:
    commit = _commit(checkout)
    (checkout / "site.env").write_text("QDASH_BUILD_REVISION=from-file\n")
    (checkout / "empty.env").write_text("")
    assert _build_revision(checkout, options=options) == ("unset" if kept else commit)


def test_named_env_files_replace_the_others(checkout: Path) -> None:
    commit = _commit(checkout)
    for name in (".env", "other.env"):
        (checkout / name).write_text("QDASH_BUILD_REVISION=from-file\n")
    (checkout / "empty.env").write_text("")
    options = ("--env-file", "empty.env")
    assert _build_revision(checkout, options=options) == commit
    assert _build_revision(checkout, {"COMPOSE_ENV_FILES": "other.env"}, options) == commit


def _run_script(
    checkout: Path, *arguments: str, shell: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - the script under test with a stub docker
        [sys.executable, str(checkout / "scripts/source_compose.py"), *arguments],
        capture_output=True,
        text=True,
        check=False,
        cwd=checkout,
        env={"PATH": f"{checkout.parent / 'bin'}{os.pathsep}/usr/bin:/bin", **(shell or {})},
    )


SOURCE_OPTIONS = "-f compose.yaml -f deploy/compose.build.yaml"


def test_the_shell_wrapper_forwards_its_arguments_from_any_directory(checkout: Path) -> None:
    wrapper = checkout / "scripts/compose.sh"
    assert os.access(ROOT / "scripts/compose.sh", os.X_OK)
    (checkout.parent / "bin/docker").write_text('#!/bin/sh\npwd -P\nprintf "[%s]\\n" "$@"\nexit 3\n')

    result = subprocess.run(  # noqa: S603 - the script under test with a stub docker
        [str(wrapper), "exec", "api", "echo", "two words", ""],
        capture_output=True,
        text=True,
        check=False,
        cwd=checkout.parent,
        # A CDPATH match would make cd print the directory into the script path.
        env={
            "PATH": f"{checkout.parent / 'bin'}{os.pathsep}/usr/bin:/bin",
            "CDPATH": str(checkout),
        },
    )

    assert result.returncode == 3, result.stderr
    assert result.stdout.splitlines() == [
        str(checkout.resolve()),
        *(f"[{part}]" for part in ["compose", *SOURCE_OPTIONS.split()]),
        *(f"[{part}]" for part in ["exec", "api", "echo", "two words", ""]),
    ]


@pytest.mark.parametrize("version", ["3.9.6", None])
def test_the_shell_wrapper_explains_an_unusable_python(
    checkout: Path, tmp_path: Path, version: str | None
) -> None:
    bin_dir = tmp_path / "old-bin"
    bin_dir.mkdir()
    for name in ("sh", "dirname"):
        tool = shutil.which(name)
        assert tool is not None
        (bin_dir / name).symlink_to(tool)
    if version is not None:
        # Runs the wrapper's own check with the version of an old interpreter.
        info = tuple(int(part) for part in version.split("."))
        (bin_dir / "python3").write_text(
            f"#!{Path(sys.executable).resolve()}\nimport sys\n"
            f"sys.version_info = {info}\n"
            'if sys.argv[1] != "-c":\n    raise SyntaxError("invalid syntax")\n'
            "exec(sys.argv[2])\n"
        )
        (bin_dir / "python3").chmod(0o755)

    result = subprocess.run(  # noqa: S603 - the script under test with a stub python3
        [str(checkout / "scripts/compose.sh"), "ps"],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": str(bin_dir)},
    )

    assert result.returncode == 1
    assert "older than 3.10" in result.stderr
    assert "mise run compose -- " in result.stderr
    assert "SyntaxError" not in result.stderr


@pytest.mark.parametrize("options", [("--env-file", "site.env"), ("--env-file=site.env",)])
def test_a_named_env_file_chooses_the_compose_files(
    checkout: Path, options: tuple[str, ...]
) -> None:
    (checkout / "site.env").write_text("COMPOSE_FILE=compose.yaml\n")
    result = _run_script(checkout, *options, "up", "-d")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == " ".join(["docker compose", *options, "up -d"])
    assert "warning: COMPOSE_FILE=compose.yaml" in result.stderr


def test_a_named_env_file_hides_the_compose_file_of_dotenv(checkout: Path) -> None:
    (checkout / ".env").write_text("COMPOSE_FILE=compose.yaml\n")
    (checkout / "site.env").write_text("")
    result = _run_script(checkout, "--env-file", "site.env", "up")
    assert result.returncode == 0
    assert result.stdout.splitlines()[0] == (
        f"docker compose {SOURCE_OPTIONS} --env-file site.env up"
    )
    assert result.stderr == ""


@pytest.mark.parametrize("profile", [(), ("--add-profile", "tunnel")])
def test_a_named_env_file_replaces_a_missing_one(checkout: Path, profile: tuple[str, ...]) -> None:
    (checkout / "site.env").write_text("")
    shell = {"COMPOSE_ENV_FILES": "missing.env"}
    result = _run_script(checkout, *profile, "--env-file", "site.env", "up", shell=shell)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == (
        f"docker compose {SOURCE_OPTIONS} --env-file site.env up"
    )


def test_an_added_profile_keeps_those_of_a_named_env_file(checkout: Path) -> None:
    (checkout / ".env").write_text("COMPOSE_PROFILES=ignored\n")
    (checkout / "site.env").write_text("COMPOSE_PROFILES=agent\n")
    result = _run_script(checkout, "--add-profile", "tunnel", "--env-file", "site.env", "up")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        f"docker compose {SOURCE_OPTIONS} --env-file site.env up",
        "profiles=agent,tunnel backend=",
    ]


def test_docker_compose_reads_only_the_named_env_file(tmp_path: Path) -> None:
    """The expectations above are what the installed Docker Compose does."""
    if shutil.which("docker") is None:
        pytest.skip("Docker Compose CLI is not installed")
    _write_project(
        tmp_path,
        {
            ".env": "COMPOSE_FILE=missing.yaml\nCOMPOSE_PROFILES=tunnel\n",
            "site.env": "COMPOSE_FILE=site.yaml\nCOMPOSE_PROFILES=agent\n",
            "site.yaml": PROFILES_COMPOSE,
        },
    )
    environ = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "HOME"} or key.startswith("DOCKER_")
    }
    result = subprocess.run(
        ["docker", "compose", "--env-file", "site.env", "config", "--services"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env={**environ, "COMPOSE_ENV_FILES": "missing.env"},
    )
    assert result.returncode == 0, result.stderr
    assert set(result.stdout.split()) == {"core", "agent"}


@pytest.mark.parametrize(
    "arguments",
    [
        ["run", "--env-file", "site.env", "api"],
        ["--", "--env-file", "site.env"],
        ["build", "--env-file=site.env"],
    ],
)
def test_env_file_options_stop_at_the_command(
    monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    module = _load(monkeypatch)
    assert module.env_file_options(arguments) == []
    assert module.env_file_options(["--env-file", "a", "--env-file=b", *arguments]) == ["a", "b"]


def test_a_repository_without_commits_builds_without_a_revision(checkout: Path) -> None:
    subprocess.run(["git", "init", "--quiet"], check=True, cwd=checkout)  # noqa: S607
    assert _build_revision(checkout) == "unset"


def test_a_missing_git_builds_without_a_revision(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _load(monkeypatch)
    _commit(checkout)
    environ = {"PATH": str(checkout.parent / "bin")}
    assert module.with_revision(checkout, environ, ["build"]) == environ


def test_mise_run_forwards_arguments_to_the_source_stack(checkout: Path) -> None:
    """`mise run build` and `mise run deploy` run the files `task deploy-local` runs."""
    mise, task = shutil.which("mise"), shutil.which("task")
    if mise is None or task is None:
        pytest.skip("mise and Go Task are not installed")
    tasks = tomllib.loads((ROOT / "mise.toml").read_text())["tasks"]
    # The tasks alone: the tools of mise.toml would be installed first.
    (checkout / "mise.toml").write_text(
        "".join(f"[tasks.{name}]\nrun = '{tasks[name]['run']}'\n" for name in ("build", "deploy"))
    )
    (checkout / ".env").write_text("DEFAULT_BACKEND=qubex\n")
    bin_dir = checkout.parent / "bin"
    (bin_dir / "task").symlink_to(task)

    def run(*arguments: str) -> list[str]:
        result = subprocess.run(  # noqa: S603 - the mise tasks with a stub docker
            [mise, "run", *arguments],
            capture_output=True,
            text=True,
            check=False,
            cwd=checkout,
            env={
                "PATH": f"{bin_dir}{os.pathsep}/usr/bin:/bin",
                "HOME": str(checkout.parent),
                "MISE_TRUSTED_CONFIG_PATHS": str(checkout),
            },
        )
        assert result.returncode == 0, result.stderr
        return [line for line in result.stdout.splitlines() if line.startswith("docker ")]

    files = "docker compose -f compose.yaml -f deploy/compose.build.yaml"
    assert run("build") == [f"{files} build"]
    assert run("build", "--", "api") == [f"{files} build api"]
    assert run("build", "--", "--no-cache") == [f"{files} build --no-cache"]
    assert run("deploy") == [UP]


QM = "plugins/qdash-qm/deploy/compose.yaml"
QBLOX = "plugins/qdash-qblox/deploy/compose.yaml"


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (["-f", "a.yaml", "--file", "b.yaml", "up"], ["a.yaml", "b.yaml"]),
        (["-f=a.yaml", "--file=b.yaml", "-fc.yaml", "up"], ["a.yaml", "b.yaml", "c.yaml"]),
        (["--profile", "agent", "-p", "lab", "--dry-run", "-f", "a.yaml", "up"], ["a.yaml"]),
        # After the subcommand, -f is the subcommand's own flag.
        (["logs", "-f", "api"], []),
        (["--profile", "agent", "logs", "-f", "api"], []),
        (["-f"], []),
        ([], []),
    ],
)
def test_the_files_named_before_the_subcommand_are_found(
    monkeypatch: pytest.MonkeyPatch, arguments: list[str], expected: list[str]
) -> None:
    assert _load(monkeypatch).argument_files(arguments) == expected


BUILD = SOURCE[1]
TWO = "combine 2 backend overlays"
LATE = "must precede the backend overlay"


@pytest.mark.parametrize(
    ("compose_file", "arguments", "expected"),
    [
        ("compose.yaml", ["up"], "COMPOSE_FILE=compose.yaml selects compose.yaml without"),
        # -f makes Compose ignore COMPOSE_FILE, so only the -f files count.
        ("compose.yaml", ["-f", "compose.yaml", "-f", BUILD, "up"], None),
        ("compose.yaml", ["-f", "site.yaml", "up"], None),
        (
            f"compose.yaml:{BUILD}",
            ["-f", "compose.yaml", "up"],
            "the -f options select compose.yaml without",
        ),
        # Without COMPOSE_FILE the source files come first.
        ("", ["-f", "site.yaml", "up"], None),
    ],
)
def test_the_warning_follows_the_files_compose_loads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    compose_file: str,
    arguments: list[str],
    expected: str | None,
) -> None:
    warning = _load(monkeypatch).bypass_warning(tmp_path, {"COMPOSE_FILE": compose_file}, arguments)
    assert (warning is None) is (expected is None)
    if expected is not None and warning is not None:
        assert expected in warning


@pytest.mark.parametrize(
    ("compose_file", "arguments", "reason"),
    [
        (f"compose.yaml:{QM}:{QBLOX}", ["up"], TWO),
        ("compose.yaml:deploy/compose.qm.yaml:compose.tergite-emulator.yaml", ["up"], TWO),
        ("", ["-f", QM, "-f", "deploy/compose.qibocal-emulator.yaml", "up"], TWO),
        (f"compose.yaml:{QM}", ["up"], None),
        ("", ["-f", QM, "up"], None),
        ("compose.yaml:deploy/compose.qm.yaml:DEPLOY/COMPOSE.TERGITE-EMULATOR.YAML", ["up"], TWO),
        (f"compose.yaml:{QM}:{BUILD}", ["up"], LATE),
        ("", ["-f", QM, "-f", BUILD, "up"], LATE),
        (
            "site.yaml",
            ["-f", "compose.yaml", "-f", QM, "--file=DEPLOY/COMPOSE.BUILD.YAML", "up"],
            LATE,
        ),
        (f"compose.yaml:{BUILD}:{QM}", ["up"], None),
        # -f makes Compose ignore COMPOSE_FILE.
        (f"compose.yaml:{QM}", ["-f", "compose.yaml", "-f", QBLOX, "up"], None),
        (f"compose.yaml:{QM}:{BUILD}", ["-f", "compose.yaml", "-f", BUILD, "up"], None),
    ],
)
def test_misused_backend_overlays_never_reach_docker(
    checkout: Path, compose_file: str, arguments: list[str], reason: str | None
) -> None:
    result = subprocess.run(  # noqa: S603 - the script under test with a stub docker
        [sys.executable, str(checkout / "scripts/source_compose.py"), *arguments],
        capture_output=True,
        text=True,
        check=False,
        cwd=checkout,
        env={
            "PATH": f"{checkout.parent / 'bin'}{os.pathsep}/usr/bin:/bin",
            "COMPOSE_FILE": compose_file,
        },
    )
    assert result.returncode == int(reason is not None), result.stderr
    assert ("docker compose" in result.stdout) is (reason is None)
    for message in (TWO, LATE):
        assert (message in result.stderr) is (message == reason)


@pytest.mark.parametrize("name", ["deploy", "deploy-local", "deploy-local-emulator"])
def test_the_deploy_tasks_refuse_two_backend_overlays(checkout: Path, name: str) -> None:
    (checkout / ".env").write_text(f"COMPOSE_FILE=compose.yaml:{QM}:{QBLOX}\n")
    result = _task(checkout, name, {})
    assert result.returncode != 0
    assert "combine 2 backend overlays" in result.stderr
    assert "docker compose" not in result.stdout
