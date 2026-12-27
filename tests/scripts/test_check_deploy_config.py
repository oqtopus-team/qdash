"""The deploy guard against legacy data directories that the data/ layout would hide."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import cast

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/check_deploy_config.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_deploy_config", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve the module through sys.modules while building the class.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cdc = _load()

LAYOUT_VARIABLES = (
    "QDASH_CONFIG_OVERRIDE_DIR",
    "QDASH_CONFIG_OVERRIDE_PATH",
    "CALIB_DATA_PATH",
    "MONGO_DATA_PATH",
    "POSTGRES_DATA_PATH",
    "QUBEX_CONFIG_PATH",
    "CONFIG_PATH",
)


def _fill(path: Path, name: str = "file") -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / name).write_text("data")


def _errors(project: Path, env: str = "", **shell: str) -> list[str]:
    env_file = project / ".env"
    env_file.write_text(env, encoding="utf-8")
    settings = cdc.compose_environment([env_file], shell)
    return cast("list[str]", cdc.legacy_layout_errors(project, [env_file], settings))


@pytest.mark.parametrize(
    ("legacy", "target", "variable"),
    [
        ("config.local", "config.d", "QDASH_CONFIG_OVERRIDE_DIR"),
        ("calib_data", "data/calib", "CALIB_DATA_PATH"),
        ("mongo_data/data/db", "data/mongo", "MONGO_DATA_PATH"),
        ("mongo_data", "data/mongo", "MONGO_DATA_PATH"),
        ("postgres_data", "data/postgres", "POSTGRES_DATA_PATH"),
        ("qubex-config", "data/plugins/qubex", "QUBEX_CONFIG_PATH"),
        ("config/qubex-config", "data/plugins/qubex", "QUBEX_CONFIG_PATH"),
    ],
)
def test_a_non_empty_legacy_directory_stops_the_deploy(
    tmp_path: Path, legacy: str, target: str, variable: str
) -> None:
    _fill(tmp_path / legacy)

    [message] = _errors(tmp_path)

    assert f"./{legacy} -> ./{target}" in message
    assert "bash scripts/migrate-layout.sh --dry-run" in message
    assert "bash scripts/migrate-layout.sh --execute" in message
    assert f"{variable}=./{legacy}" in message


def test_every_legacy_directory_is_listed(tmp_path: Path) -> None:
    for legacy in ("config.local", "calib_data", "mongo_data/data/db", "postgres_data"):
        _fill(tmp_path / legacy)
    _fill(tmp_path / "config/qubex-config")
    # The new default exists but is empty, as setup-plugins or Docker leaves it.
    (tmp_path / "data/plugins/qubex").mkdir(parents=True)

    [message] = _errors(tmp_path)

    for line in (
        "./config.local -> ./config.d",
        "./calib_data -> ./data/calib",
        "./mongo_data/data/db -> ./data/mongo",
        "./postgres_data -> ./data/postgres",
        "./config/qubex-config -> ./data/plugins/qubex",
    ):
        assert line in message


def test_main_exits_1_with_the_message(tmp_path: Path) -> None:
    _fill(tmp_path / "calib_data")
    (tmp_path / ".env").write_text("DEFAULT_BACKEND=qubex_emulator\n")
    environ = {
        key: value
        for key, value in os.environ.items()
        if key not in LAYOUT_VARIABLES and key != "DEFAULT_BACKEND"
    }

    result = subprocess.run(  # noqa: S603 - this interpreter and the repository script
        [sys.executable, str(SCRIPT), "--env-file", str(tmp_path / ".env")],
        capture_output=True,
        check=False,
        env=environ,
        text=True,
    )

    assert result.returncode == 1
    assert "./calib_data -> ./data/calib" in result.stderr


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="root reads every directory")
def test_an_unreadable_legacy_directory_counts_as_holding_data(tmp_path: Path) -> None:
    legacy = tmp_path / "postgres_data"
    _fill(legacy)
    legacy.chmod(0)
    try:
        [message] = _errors(tmp_path)
    finally:
        legacy.chmod(0o755)

    assert "./postgres_data (cannot be read:" in message
    assert "-> ./data/postgres" in message


@pytest.mark.parametrize(
    ("legacy", "env", "shell"),
    [
        ("calib_data", "CALIB_DATA_PATH=./calib_data\n", {}),
        ("calib_data", "CALIB_DATA_PATH=/srv/qdash/calib\n", {}),
        ("calib_data", "", {"CALIB_DATA_PATH": "./calib_data"}),
        ("mongo_data/data/db", "MONGO_DATA_PATH=./mongo_data/data/db\n", {}),
        ("postgres_data", "export POSTGRES_DATA_PATH='./postgres_data'\n", {}),
        ("config.local", "QDASH_CONFIG_OVERRIDE_PATH=./config.local\n", {}),
        ("config.local", "QDASH_CONFIG_OVERRIDE_DIR=./config.local\n", {}),
        ("qubex-config", "CONFIG_PATH=./qubex-config\n", {}),
        ("config/qubex-config", "QUBEX_CONFIG_PATH=./config/qubex-config\n", {}),
        ("config/qubex-config", "", {"CONFIG_PATH": "./config/qubex-config"}),
        # A reference resolves as Compose resolves it.
        ("calib_data", "SITE=/srv\nCALIB_DATA_PATH=${SITE}/calib\n", {}),
    ],
)
def test_an_explicit_setting_keeps_a_legacy_directory_working(
    tmp_path: Path, legacy: str, env: str, shell: dict[str, str]
) -> None:
    _fill(tmp_path / legacy)

    assert _errors(tmp_path, env, **shell) == []


def test_an_empty_setting_does_not_count_as_explicit(tmp_path: Path) -> None:
    """Compose's ${VAR:-default} falls back on an empty value too."""
    _fill(tmp_path / "calib_data")

    [message] = _errors(tmp_path, "CALIB_DATA_PATH=\n")

    assert "./calib_data -> ./data/calib" in message


@pytest.mark.parametrize(
    ("legacy", "target"),
    [
        ("calib_data", "data/calib"),
        ("mongo_data/data/db", "data/mongo"),
        ("config/qubex-config", "data/plugins/qubex"),
        ("config.local", "config.d"),
    ],
)
def test_a_migrated_layout_passes(tmp_path: Path, legacy: str, target: str) -> None:
    """A non-empty new default wins; leftovers in the legacy directory are not reported."""
    _fill(tmp_path / target)
    _fill(tmp_path / legacy)

    assert _errors(tmp_path) == []


def test_placeholders_and_empty_directories_do_not_count(tmp_path: Path) -> None:
    """The .gitkeep files that earlier checkouts tracked leave a legacy directory empty."""
    for legacy in ("calib_data", "mongo_data/data/db"):
        (tmp_path / legacy).mkdir(parents=True)
    (tmp_path / "calib_data/.gitkeep").touch()
    (tmp_path / "mongo_data/.gitkeep").touch()
    (tmp_path / "mongo_data/data/.gitkeep").touch()
    (tmp_path / "mongo_data/data/db/.gitkeep").touch()
    (tmp_path / "postgres_data").mkdir()

    assert _errors(tmp_path) == []


def test_a_fresh_directory_passes(tmp_path: Path) -> None:
    assert _errors(tmp_path) == []


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="root reads every directory")
def test_an_unreadable_parent_gives_guidance_instead_of_a_traceback(tmp_path: Path) -> None:
    config = tmp_path / "config"
    _fill(config / "qubex-config")
    config.chmod(0)
    try:
        [message] = _errors(tmp_path)
    finally:
        config.chmod(0o755)

    assert "./config/qubex-config (cannot be read:" in message
    assert "bash scripts/migrate-layout.sh --dry-run" in message


@pytest.mark.parametrize(
    ("env", "problem"),
    [
        ('CALIB_DATA_PATH="./calib_data\n"\n', "continues on the next line"),
        ("export CONFIG_PATH='./qubex-config\n", "continues on the next line"),
    ],
)
def test_layout_settings_it_cannot_parse_stop_the_deploy(
    tmp_path: Path, env: str, problem: str
) -> None:
    [message] = _errors(tmp_path, env)

    assert problem in message
    assert "line 1" in message


@pytest.mark.parametrize(
    "env", ["\ufeffCALIB_DATA_PATH=./calib_data\n", "CALIB_DATA_PATH: ./calib_data\n"]
)
def test_layout_settings_are_read_in_every_one_line_form(tmp_path: Path, env: str) -> None:
    """Compose reads both, so the setting keeps the legacy directory in use."""
    _fill(tmp_path / "calib_data")
    assert _errors(tmp_path, env) == []


def test_other_settings_may_use_any_syntax(tmp_path: Path) -> None:
    env = 'CERT="-----BEGIN\nabc\n-----END"\nTITLE: x\nCALIB_DATA_PATH=./data/calib\n'

    assert _errors(tmp_path, env) == []


@pytest.mark.parametrize(
    "env",
    [
        "OTHER='I\\'m first\nCALIB_DATA_PATH=./calib_data\nlast'\n",
        "OTHER: 'first\nCALIB_DATA_PATH=./calib_data\nlast'\n",
        'OTHER="first\nCALIB_DATA_PATH=./calib_data\nlast"\n',
        "OTHER='first\nCALIB_DATA_PATH=./calib_data\nlast'\n",
    ],
    ids=["escaped-single", "colon-single", "double", "single"],
)
def test_a_line_inside_a_multiline_value_is_not_an_assignment(tmp_path: Path, env: str) -> None:
    """Compose reads CALIB_DATA_PATH=... here as part of OTHER, so CALIB_DATA_PATH is unset."""
    _fill(tmp_path / "calib_data")
    env_file = tmp_path / ".env"
    env_file.write_text(env)

    assert "CALIB_DATA_PATH" not in cdc.compose_environment([env_file], {})
    [message] = _errors(tmp_path, env)
    assert "./calib_data -> ./data/calib" in message


def test_an_assignment_after_a_multiline_value_still_counts(tmp_path: Path) -> None:
    _fill(tmp_path / "calib_data")

    assert _errors(tmp_path, 'CERT="a\nb"\nCALIB_DATA_PATH=./calib_data\n') == []


def test_prebuilt_rejects_emulator_without_switching_to_hardware(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("DEFAULT_BACKEND=qubex_emulator\n")
    result = subprocess.run(  # noqa: S603 - repository deployment check
        [sys.executable, str(SCRIPT), "--env-file", str(env_file), "--prebuilt"],
        env={},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "task deploy-local" in result.stderr


def _preflight(
    project: Path, shell: dict[str, str], *arguments: str
) -> subprocess.CompletedProcess[str]:
    """Run the check in ``project`` as the deploy tasks do, with only these shell variables."""
    return subprocess.run(  # noqa: S603 - repository deployment check
        [sys.executable, str(SCRIPT), *arguments],
        cwd=project,
        env=shell,
        capture_output=True,
        text=True,
        check=False,
    )


OTHER = {"COMPOSE_ENV_FILES": "other.env"}


@pytest.mark.parametrize(
    ("dotenv", "other", "shell", "ok"),
    [
        ("DEFAULT_BACKEND=qubex\n", "DEFAULT_BACKEND=fake\n", OTHER, False),
        ("DEFAULT_BACKEND=fake\n", "DEFAULT_BACKEND=qubex\n", OTHER, True),
        ("DEFAULT_BACKEND=fake\n", "DEFAULT_BACKEND=qubex\n", {}, False),
        ("DEFAULT_BACKEND=fake\n", "", {"COMPOSE_DISABLE_ENV_FILE": "true"}, True),
        ("DEFAULT_BACKEND=fake\n", "", {"COMPOSE_DISABLE_ENV_FILE": "false"}, False),
        (
            "DEFAULT_BACKEND=qubex\n",
            "DEFAULT_BACKEND=fake\n",
            {"COMPOSE_DISABLE_ENV_FILE": "true", **OTHER},
            False,
        ),
        ("\ufeffDEFAULT_BACKEND=fake\n", "", {}, False),
        ("\ufeffDEFAULT_BACKEND=qubex\n", "", {}, True),
        ("DEFAULT_BACKEND: fake\n", "", {}, False),
    ],
)
def test_the_preflight_reads_the_env_files_compose_reads(
    tmp_path: Path, dotenv: str, other: str, shell: dict[str, str], *, ok: bool
) -> None:
    (tmp_path / ".env").write_text(dotenv, encoding="utf-8")
    (tmp_path / "other.env").write_text(other, encoding="utf-8")
    result = _preflight(tmp_path, shell)
    assert result.returncode == (0 if ok else 1), result.stderr
    assert ("DEFAULT_BACKEND=fake is no longer supported" in result.stderr) is not ok


def test_named_env_files_keep_the_project_directory(tmp_path: Path) -> None:
    """Compose resolves paths against the project, not against the directory of an env file."""
    _fill(tmp_path / "calib_data")
    (tmp_path / "envs").mkdir()
    env_file = tmp_path / "envs/site.env"
    env_file.write_text("DEFAULT_BACKEND=qubex\n")
    shell = {"COMPOSE_ENV_FILES": "envs/site.env"}
    assert "./calib_data -> ./data/calib" in _preflight(tmp_path, shell).stderr
    env_file.write_text("CALIB_DATA_PATH=./calib_data\n")
    assert _preflight(tmp_path, shell).returncode == 0


@pytest.mark.parametrize(
    ("named", "missing"),
    [
        ("missing.env", "'missing.env'"),
        ("base.env,missing.env", "'missing.env'"),
        ("missing.env,base.env", "'missing.env'"),
        ("base.env, base.env", "' base.env'"),
        ("directory", "'directory'"),
    ],
)
def test_a_missing_named_env_file_stops_the_deploy(
    tmp_path: Path, named: str, missing: str
) -> None:
    (tmp_path / "directory").mkdir()
    (tmp_path / "base.env").write_text("DEFAULT_BACKEND=qubex\n")
    for shell in (
        {"COMPOSE_ENV_FILES": named},
        {"COMPOSE_ENV_FILES": named, "COMPOSE_DISABLE_ENV_FILE": "true"},
    ):
        result = _preflight(tmp_path, shell, "--skip-default-backend")
        assert result.returncode == 1
        assert f"COMPOSE_ENV_FILES names {missing}, which is not a file" in result.stderr
        assert "Traceback" not in result.stderr


@pytest.mark.parametrize(
    "shell", [{}, {"COMPOSE_ENV_FILES": ""}, {"COMPOSE_ENV_FILES": os.devnull}]
)
def test_the_default_env_file_is_optional(tmp_path: Path, shell: dict[str, str]) -> None:
    result = _preflight(tmp_path, shell)
    assert result.returncode == 0, result.stderr
