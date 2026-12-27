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
    env_file.write_text(env)
    return cast("list[str]", cdc.legacy_layout_errors(env_file, shell))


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
        ("\ufeffCALIB_DATA_PATH=./calib_data\n", "byte order mark"),
        ("CALIB_DATA_PATH: ./calib_data\n", "NAME: value form"),
        ('CALIB_DATA_PATH="./calib_data\n"\n', "continues on the next line"),
        ("export CONFIG_PATH='./qubex-config\n", "continues on the next line"),
    ],
)
def test_layout_settings_it_cannot_parse_stop_the_deploy(
    tmp_path: Path, env: str, problem: str
) -> None:
    (tmp_path / ".env").write_text(env, encoding="utf-8")

    [message] = cdc.legacy_layout_errors(tmp_path / ".env", {})

    assert problem in message
    assert "line 1" in message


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

    assert cdc.effective_value("CALIB_DATA_PATH", env_file, {}) is None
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
