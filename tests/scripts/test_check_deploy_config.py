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
    return cast("list[str]", cdc.legacy_layout_errors(project, [env_file], settings, shell))


@pytest.mark.parametrize(
    ("legacy", "target", "variable"),
    [
        ("config.local", "config.d", "QDASH_CONFIG_OVERRIDE_DIR"),
        ("calib_data", "data/calib", "CALIB_DATA_PATH"),
        ("mongo_data/data/db", "data/mongo/db", "MONGO_DATA_PATH"),
        ("mongo_data", "data/mongo/db", "MONGO_DATA_PATH"),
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
        "./mongo_data/data/db -> ./data/mongo/db",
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


@pytest.mark.parametrize(
    ("env", "shell"),
    [
        ("QDASH_HOME=/srv/qdash\n", {}),
        ("QDASH_HOME=./site\n", {}),
        ("", {"QDASH_HOME": "/srv/qdash"}),
        ("SITE=/srv\nQDASH_HOME=${SITE}/qdash\n", {}),
        # A variable that names a legacy path keeps it in use, whatever the home is.
        ("QDASH_HOME=/srv/qdash\nCALIB_DATA_PATH=./calib_data\n", {}),
    ],
)
def test_a_home_elsewhere_allows_legacy_directories(
    tmp_path: Path, env: str, shell: dict[str, str]
) -> None:
    _fill(tmp_path / "calib_data")
    _fill(tmp_path / "mongo_data/data/db")

    assert _errors(tmp_path, env, **shell) == []


@pytest.mark.parametrize("home", ["", ".", "./", "{project}", "{project}/", "{link}"])
@pytest.mark.parametrize("source", ["env-file", "shell"])
def test_a_home_in_the_project_directory_still_stops_the_deploy(
    tmp_path: Path, home: str, source: str
) -> None:
    project = tmp_path / "project"
    _fill(project / "calib_data")
    link = tmp_path / "link"
    link.symlink_to(project)
    value = home.format(project=project, link=link)
    # The shell wins over .env, also when it is empty.
    env, shell = (
        (f"QDASH_HOME={value}\n", {})
        if source == "env-file"
        else ("QDASH_HOME=/srv/qdash\n", {"QDASH_HOME": value})
    )

    [message] = _errors(project, env, **shell)

    assert "./calib_data -> ./data/calib" in message


@pytest.mark.parametrize("home", ["loop", "./loop/site"])
def test_a_symlink_loop_in_the_home_gives_guidance_instead_of_a_traceback(
    tmp_path: Path, home: str
) -> None:
    (tmp_path / "loop").symlink_to("loop")
    (tmp_path / ".env").write_text(f"QDASH_HOME={home}\n")

    result = _preflight(tmp_path, {})

    assert result.returncode == 1
    assert f"QDASH_HOME={home} cannot be resolved" in result.stderr
    assert "Traceback" not in result.stderr


def test_an_empty_setting_does_not_count_as_explicit(tmp_path: Path) -> None:
    """Compose's ${VAR:-default} falls back on an empty value too."""
    _fill(tmp_path / "calib_data")

    [message] = _errors(tmp_path, "CALIB_DATA_PATH=\n")

    assert "./calib_data -> ./data/calib" in message


@pytest.mark.parametrize(
    ("legacy", "target"),
    [
        ("calib_data", "data/calib"),
        ("mongo_data/data/db", "data/mongo/db"),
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
        ('QDASH_HOME="/srv/qdash\n"\n', "continues on the next line"),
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


QM = "plugins/qdash-qm/deploy/compose.yaml"
QBLOX = "plugins/qdash-qblox/deploy/compose.yaml"


@pytest.mark.parametrize(
    ("name", "backend"),
    [
        (QM, "qm"),
        (f"./{QBLOX}", "qblox"),
        ("plugins/qdash-laboneq/deploy/compose.yaml", "laboneq"),
        ("/srv/qdash/plugins/qdash-tergite-emulator/deploy/compose.yaml", "tergite-emulator"),
        ("deploy/compose.qm.yaml", "qm"),
        ("compose.qibocal-emulator.yaml", "qibocal-emulator"),
        ("/srv/qdash/compose.tergite-emulator.yaml", "tergite-emulator"),
        ("DEPLOY/COMPOSE.TERGITE-EMULATOR.YAML", "tergite-emulator"),
        ("Plugins/QDash-QM/deploy/Compose.yaml", "qm"),
        ("deploy/../plugins/./qdash-qm/deploy/compose.yaml", "qm"),
        ("compose.yaml", None),
        ("deploy/compose.yaml", None),
        ("deploy/compose.build.yaml", None),
        ("compose.override.yaml", None),
    ],
)
def test_backend_overlays_are_recognized(tmp_path: Path, name: str, backend: str | None) -> None:
    assert cdc.overlay_backend(name, tmp_path) == backend


def test_an_overlay_is_recognized_from_its_own_directory(tmp_path: Path) -> None:
    project = tmp_path / "plugins/qdash-qm/deploy"
    assert cdc.overlay_backend("compose.yaml", project) == "qm"


@pytest.mark.parametrize(
    ("files", "refused"),
    [
        (["compose.yaml", QM, QBLOX], True),
        (["compose.yaml", "compose.qm.yaml", "compose.tergite-emulator.yaml"], True),
        (["compose.yaml", "deploy/compose.qibocal-emulator.yaml", QM], True),
        (["compose.yaml", "deploy/compose.build.yaml", QM], False),
        # Two identical copies of one overlay do not conflict.
        (["compose.yaml", "deploy/compose.qm.yaml", QM], False),
        (["compose.yaml"], False),
        ([], False),
    ],
)
@pytest.mark.parametrize("source", ["env", "shell", "option"])
def test_two_backend_overlays_are_refused(
    tmp_path: Path, files: list[str], source: str, *, refused: bool
) -> None:
    compose_file = f"COMPOSE_FILE={':'.join(files)}\n"
    (tmp_path / ".env").write_text(compose_file if source == "env" else "")
    shell = {"COMPOSE_FILE": ":".join(files)} if source == "shell" else {}
    options = [part for name in files for part in ("-f", name)] if source == "option" else []
    result = subprocess.run(  # noqa: S603 - the script under test
        [sys.executable, str(SCRIPT), *options],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env={"PATH": os.environ["PATH"], **shell},
    )
    assert result.returncode == int(refused), result.stderr
    assert ("combine 2 backend overlays" in result.stderr) is refused
    if refused:
        assert all(name in result.stderr for name in files[1:])
        assert "Keep one of them" in result.stderr


def test_the_compose_path_separator_splits_the_files(tmp_path: Path) -> None:
    settings = {"COMPOSE_FILE": f"compose.yaml,{QM},{QBLOX}", "COMPOSE_PATH_SEPARATOR": ","}
    files = cdc.compose_file_names(settings)
    assert files == ["compose.yaml", QM, QBLOX]
    assert len(cdc.backend_overlay_errors(tmp_path, files)) == 1


def test_the_prebuilt_check_ignores_compose_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`task deploy-image` names its own file with -f, so Compose does not read COMPOSE_FILE."""
    (tmp_path / ".env").write_text(f"COMPOSE_FILE=compose.yaml:{QM}:{QBLOX}\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("COMPOSE_FILE", raising=False)
    assert cdc.main([]) == 1
    assert cdc.main(["--prebuilt"]) == 0


BUILD = "deploy/compose.build.yaml"


@pytest.mark.parametrize(
    ("files", "refused"),
    [
        (["compose.yaml", QM, BUILD], True),
        (["compose.yaml", "deploy/compose.qm.yaml", "site.yaml", f"./{BUILD}"], True),
        (["compose.yaml", "compose.qibocal-emulator.yaml", "DEPLOY/COMPOSE.BUILD.YAML"], True),
        (["compose.yaml", BUILD, QM, BUILD], True),
        (["compose.yaml", BUILD, QM, "compose.override.yaml"], False),
        (["compose.yaml", BUILD], False),
    ],
)
@pytest.mark.parametrize("source", ["COMPOSE_FILE", "-f"])
def test_the_build_overlay_after_a_backend_overlay_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    files: list[str],
    source: str,
    *,
    refused: bool,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("COMPOSE_FILE", raising=False)
    options = [part for name in files for part in ("-f", name)]
    if source == "COMPOSE_FILE":
        (tmp_path / ".env").write_text(f"COMPOSE_FILE={os.pathsep.join(files)}\n")
        options = []
    assert cdc.main(options) == int(refused)
    assert ("must precede the backend overlay" in capsys.readouterr().err) is refused


def test_links_to_the_overlays_are_recognized(tmp_path: Path) -> None:
    for name in (QM, "deploy/compose.tergite-emulator.yaml", BUILD):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("services: {}\n")
    (tmp_path / "linked.yaml").symlink_to(tmp_path / QM)
    # A hard link has no other name to resolve to, only the same file.
    (tmp_path / "hard.yaml").hardlink_to(tmp_path / "deploy/compose.tergite-emulator.yaml")
    (tmp_path / "source.yaml").symlink_to(tmp_path / BUILD)
    (tmp_path / "site.yaml").write_text("services: {}\n")

    assert cdc.overlay_backend("linked.yaml", tmp_path) == "qm"
    assert cdc.overlay_backend("hard.yaml", tmp_path) == "tergite-emulator"
    assert cdc.overlay_backend("site.yaml", tmp_path) is None
    assert cdc.is_build_overlay("source.yaml", tmp_path)
    assert not cdc.is_build_overlay("site.yaml", tmp_path)


def _compose_home(tmp_path: Path, home: str) -> tuple[Path, Path, str]:
    """The project, the directory Compose roots its defaults at, and the .env that selects it."""
    project = tmp_path / "project"
    project.mkdir()
    if home == "project":
        return project, project, ""
    return project, tmp_path / "site", f"QDASH_HOME={tmp_path / 'site'}\n"


homes = pytest.mark.parametrize("home", ["project", "elsewhere"])


@homes
@pytest.mark.parametrize(
    "marker", ["data/mongo/qdash-mongod.json", "config/mongo-credentials.json"]
)
def test_a_native_home_stops_the_deploy(tmp_path: Path, home: str, marker: str) -> None:
    project, root, env = _compose_home(tmp_path, home)
    _fill(root / "data/mongo/db", "WiredTiger")
    _fill((root / marker).parent, Path(marker).name)

    # MONGO_DATA_PATH does not make the rest of the home shareable.
    for setting in ("", "MONGO_DATA_PATH=/srv/mongo\n"):
        [message] = _errors(project, env + setting)
        assert "native qdash server start instance" in message
        assert marker in message


@homes
@pytest.mark.parametrize("database", ["absent", "empty", "placeholder", "empty-link"])
def test_mongo_files_beside_an_empty_database_stop_the_deploy(
    tmp_path: Path, home: str, database: str
) -> None:
    project, root, env = _compose_home(tmp_path, home)
    _fill(root / "data/mongo", "WiredTiger")
    if database == "empty-link":
        (tmp_path / "disk").mkdir()
        (root / "data/mongo/db").symlink_to(tmp_path / "disk")
    elif database != "absent":
        (root / "data/mongo/db").mkdir()
    if database == "placeholder":
        (root / "data/mongo/db/.gitkeep").touch()

    [message] = _errors(project, env)

    label = "." if home == "project" else str(root)
    assert f"{label}/data/mongo holds files directly" in message
    assert f"MONGO_DATA_PATH={label}/data/mongo in .env" in message
    assert _errors(project, f"{env}MONGO_DATA_PATH={root}/data/mongo\n") == []
    _fill(root / "data/mongo/db", "WiredTiger")
    assert _errors(project, env) == []


@homes
@pytest.mark.parametrize("link", [False, True])
def test_a_compose_home_without_other_mongo_files_passes(
    tmp_path: Path, home: str, *, link: bool
) -> None:
    project, root, env = _compose_home(tmp_path, home)
    (root / "data/mongo").mkdir(parents=True)
    (root / "data/mongo/.gitkeep").touch()
    if link:
        (tmp_path / "disk").mkdir()
        (root / "data/mongo/db").symlink_to(tmp_path / "disk")
    assert _errors(project, env) == []

    _fill(root / "data/mongo/db", "WiredTiger")
    assert _errors(project, env) == []


@homes
@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="root reads every directory")
@pytest.mark.parametrize("locked", ["data/mongo", "data"])
@pytest.mark.parametrize("files", ["data/mongo", "data/mongo/db"])
def test_an_unreadable_mongo_directory_may_be_the_database(
    tmp_path: Path, home: str, locked: str, files: str
) -> None:
    project, root, env = _compose_home(tmp_path, home)
    _fill(root / files, "WiredTiger")
    (root / locked).chmod(0)
    try:
        [message] = _errors(project, env)
        assert _errors(project, f"{env}MONGO_DATA_PATH=/srv/mongo\n") == []
    finally:
        (root / locked).chmod(0o755)
    assert "data/mongo cannot be inspected (Permission denied)" in message


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="root reads every directory")
def test_a_mongo_link_into_an_unsearchable_directory_is_refused(tmp_path: Path) -> None:
    project = tmp_path / "project"
    (project / "data").mkdir(parents=True)
    _fill(tmp_path / "disk/mongo", "WiredTiger")
    (project / "data/mongo").symlink_to(tmp_path / "disk/mongo")
    (tmp_path / "disk").chmod(0)
    try:
        [message] = _errors(project)
    finally:
        (tmp_path / "disk").chmod(0o755)
    assert "cannot be inspected" in message


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="root reads every directory")
def test_a_database_link_that_cannot_be_followed_does_not_hide_other_files(tmp_path: Path) -> None:
    project = tmp_path / "project"
    (project / "data/mongo").mkdir(parents=True)
    _fill(tmp_path / "disk/db", "WiredTiger")
    (project / "data/mongo/db").symlink_to(tmp_path / "disk/db")
    (tmp_path / "disk").chmod(0)
    try:
        assert _errors(project) == []
        _fill(project / "data/mongo", "WiredTiger")
        [message] = _errors(project)
    finally:
        (tmp_path / "disk").chmod(0o755)
    assert "./data/mongo holds files directly" in message


databases = pytest.mark.parametrize(
    ("variable", "legacy", "target"),
    [
        ("MONGO_DATA_PATH", "mongo_data/data/db", "data/mongo/db"),
        ("POSTGRES_DATA_PATH", "postgres_data", "data/postgres"),
    ],
)
MIGRATE = "bash scripts/migrate-layout.sh --execute"


def _leave_empty(path: Path, state: str) -> None:
    if state != "absent":
        path.mkdir(parents=True)
    if state == "placeholder":
        (path / ".gitkeep").touch()


@databases
@pytest.mark.parametrize("state", ["absent", "empty", "placeholder"])
@pytest.mark.parametrize("form", ["./{legacy}", "{legacy}/", "{project}/{legacy}"])
def test_an_emptied_legacy_database_path_stops_the_deploy(
    tmp_path: Path, variable: str, legacy: str, target: str, state: str, form: str
) -> None:
    """A migration that stopped before .env leaves the variable on the directory it emptied."""
    _leave_empty(tmp_path / legacy, state)
    _fill(tmp_path / target)
    value = form.format(legacy=legacy, project=tmp_path)

    [message] = _errors(tmp_path, f"{variable}={value}\n")

    assert f"{variable}={value} names ./{legacy}, which is absent or empty" in message
    assert f"./{target} already holds data" in message
    assert f"finish the migration with {MIGRATE}" in message
    assert f"{variable}=./{target} in .env" in message
    assert "unset" not in message
    assert _errors(tmp_path, f"{variable}=./{target}\n") == []


@databases
@pytest.mark.parametrize("in_env", [False, True])
def test_an_emptied_legacy_database_path_in_the_shell_is_unset_first(
    tmp_path: Path, variable: str, legacy: str, target: str, *, in_env: bool
) -> None:
    """migrate-layout.sh refuses while the shell exports a legacy path, and .env has no effect."""
    _fill(tmp_path / target)
    env = f"{variable}=./{legacy}\n" if in_env else ""

    [message] = _errors(tmp_path, env, **{variable: f"./{legacy}"})

    assert f"./{target} already holds data" in message
    assert "finish the migration with" not in message
    assert f"set {variable}=./{target} in .env" in message
    assert f"export {variable}=./{target}" in message
    assert message.index(f"unset {variable}") < message.index(f"Only after that, run {MIGRATE}")
    # Each remedy works.
    assert _errors(tmp_path, f"{variable}=./{target}\n") == []
    assert _errors(tmp_path, env, **{variable: f"./{target}"}) == []


@databases
def test_an_emptied_legacy_database_path_in_another_env_file(
    tmp_path: Path, variable: str, legacy: str, target: str
) -> None:
    """migrate-layout.sh reads only .env, so it refuses COMPOSE_ENV_FILES=site.env."""
    _fill(tmp_path / target)
    (tmp_path / "site.env").write_text(f"{variable}=./{legacy}\n")

    result = _preflight(tmp_path, {"COMPOSE_ENV_FILES": "site.env"})

    assert result.returncode == 1
    assert f"set {variable}=./{target} in the env file Compose reads" in result.stderr
    assert MIGRATE not in result.stderr


def test_both_emptied_databases_are_reported(tmp_path: Path) -> None:
    _fill(tmp_path / "data/mongo/db")
    _fill(tmp_path / "data/postgres")

    messages = _errors(
        tmp_path, "MONGO_DATA_PATH=./mongo_data/data/db\nPOSTGRES_DATA_PATH=./postgres_data\n"
    )

    assert [message.split("=")[0] for message in messages] == [
        "MONGO_DATA_PATH",
        "POSTGRES_DATA_PATH",
    ]


def test_an_emptied_mongo_data_root_gets_only_the_remedy_that_works(tmp_path: Path) -> None:
    """migrate-layout.sh does not rewrite MONGO_DATA_PATH=./mongo_data."""
    _fill(tmp_path / "data/mongo/db")

    [message] = _errors(tmp_path, "MONGO_DATA_PATH=./mongo_data\n")

    assert "MONGO_DATA_PATH=./data/mongo/db in .env" in message
    assert MIGRATE not in message


@databases
@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="root reads every directory")
@pytest.mark.parametrize("parent", [False, True])
def test_an_unreadable_new_database_may_hold_the_data(
    tmp_path: Path, variable: str, legacy: str, target: str, *, parent: bool
) -> None:
    """The container's user owns a database directory, often with mode 0700."""
    _fill(tmp_path / target)
    locked = tmp_path / "data" if parent else tmp_path / target
    # Set first, so that an unset MONGO_DATA_PATH adds no message about ./data/mongo.
    env = f"MONGO_DATA_PATH=/srv/mongo\n{variable}=./{legacy}\n"
    locked.chmod(0)
    try:
        [message] = _errors(tmp_path, env)
    finally:
        locked.chmod(0o755)

    assert f"./{target} cannot be read (Permission denied)" in message
    # Below an unsearchable ./data, a native instance's marker cannot be ruled out either.
    assert (MIGRATE in message) is not parent
    assert ("cannot tell whether" in message) is (parent and variable == "MONGO_DATA_PATH")


@databases
@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="root reads every directory")
def test_an_unreadable_legacy_database_stays_in_use(
    tmp_path: Path, variable: str, legacy: str, target: str
) -> None:
    _fill(tmp_path / legacy)
    _fill(tmp_path / target)
    (tmp_path / legacy).chmod(0)
    try:
        assert _errors(tmp_path, f"{variable}=./{legacy}\n") == []
    finally:
        (tmp_path / legacy).chmod(0o755)


@databases
@pytest.mark.parametrize("state", ["absent", "empty", "placeholder"])
@pytest.mark.parametrize("populated", [False, True])
def test_a_legacy_database_path_without_new_data_passes(
    tmp_path: Path, variable: str, legacy: str, target: str, state: str, *, populated: bool
) -> None:
    """The data stays in the legacy directory on purpose, or this is a fresh installation."""
    _leave_empty(tmp_path / target, state)
    if populated:
        _fill(tmp_path / legacy)

    assert _errors(tmp_path, f"{variable}=./{legacy}\n") == []


@databases
@pytest.mark.parametrize("value", ["/srv/qdash/database", "~no-such-user/database", "./loop"])
def test_an_empty_database_path_that_is_no_legacy_default_passes(
    tmp_path: Path, variable: str, legacy: str, target: str, value: str
) -> None:
    _fill(tmp_path / target)
    (tmp_path / "loop").symlink_to("loop")

    assert _errors(tmp_path, f"{variable}={value}\n") == []


@databases
def test_an_emptied_legacy_database_path_with_a_home_elsewhere(
    tmp_path: Path, variable: str, legacy: str, target: str
) -> None:
    """migrate-layout.sh moves to the project's ./data, but Compose's default is in the home."""
    project, root, env = _compose_home(tmp_path, "elsewhere")
    env += f"{variable}=./{legacy}\n"
    assert _errors(project, env) == []

    _fill(root / target)
    [message] = _errors(project, env)
    assert f"{variable}={root / target} in .env" in message
    assert MIGRATE not in message

    _fill(project / target)
    [message] = _errors(project, env)
    assert f"{variable}=./{target} in .env" in message
    assert MIGRATE in message


def test_the_database_of_a_native_instance_is_never_suggested(tmp_path: Path) -> None:
    project, _, env = _compose_home(tmp_path, "elsewhere")
    _fill(project / "data/mongo/db", "WiredTiger")
    _fill(project / "data/mongo", "qdash-mongod.json")

    assert _errors(project, f"{env}MONGO_DATA_PATH=./mongo_data/data/db\n") == []


@homes
@pytest.mark.parametrize(
    "marker", ["data/mongo/qdash-mongod.json", "config/mongo-credentials.json"]
)
@pytest.mark.parametrize("link", ["data/mongo/db", "data/mongo", "data"])
def test_a_link_to_a_native_database_is_never_suggested(
    tmp_path: Path, home: str, marker: str, link: str
) -> None:
    project, root, env = _compose_home(tmp_path, home)
    native = tmp_path / "native"
    _fill(native / "data/mongo/db", "WiredTiger")
    (root / link).parent.mkdir(parents=True, exist_ok=True)
    (root / link).symlink_to(native / link)
    env += "MONGO_DATA_PATH=./mongo_data/data/db\n"
    [message] = _errors(project, env)
    assert "/data/mongo/db already holds data" in message

    _fill((native / marker).parent, Path(marker).name)

    messages = _errors(project, env)
    assert not any(MIGRATE in message for message in messages)
    assert not any("/data/mongo/db in .env" in message for message in messages)


@homes
@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="root reads every directory")
@pytest.mark.parametrize("locked", ["data/mongo", "config"])
@pytest.mark.parametrize("link", [False, True])
@pytest.mark.parametrize("exported", [False, True])
def test_a_database_whose_owner_is_unknown_is_never_suggested(
    tmp_path: Path, home: str, locked: str, *, link: bool, exported: bool
) -> None:
    """The deploy still stops, but the database may be that of a native instance."""
    project, root, env = _compose_home(tmp_path, home)
    owner = tmp_path / "native" if link else root
    _fill(owner / "data/mongo/db", "WiredTiger")
    _fill(owner / "config", "mongo-credentials.json")
    _fill(owner / "data/mongo", "qdash-mongod.json")
    # Only the marker that cannot be seen is left.
    other = (
        "config/mongo-credentials.json" if locked != "config" else "data/mongo/qdash-mongod.json"
    )
    (owner / other).unlink()
    if link:
        (root / "data/mongo").mkdir(parents=True)
        (root / "data/mongo/db").symlink_to(owner / "data/mongo/db")
    # An unreadable ./config may also hold the legacy qubex-config, which has its own message.
    env += "QUBEX_CONFIG_PATH=/srv/qubex\n"
    setting = {"MONGO_DATA_PATH": "./mongo_data/data/db"}
    shell = setting if exported else {}
    env += "" if exported else "MONGO_DATA_PATH=./mongo_data/data/db\n"
    (owner / locked).chmod(0)
    try:
        [message] = _errors(project, env, **shell)
    finally:
        (owner / locked).chmod(0o755)

    assert "cannot tell whether" in message
    assert "native qdash server start instance" in message
    assert "(Permission denied)" in message
    assert MIGRATE not in message
    assert "set MONGO_DATA_PATH=" not in message
    assert "export MONGO_DATA_PATH=" not in message


BOTH_LEGACY = {
    "MONGO_DATA_PATH": "./mongo_data/data/db",
    "POSTGRES_DATA_PATH": "./postgres_data",
}


@homes
@pytest.mark.parametrize("exported", [False, True])
def test_a_native_mongo_database_rules_out_the_script_for_postgres(
    tmp_path: Path, home: str, *, exported: bool
) -> None:
    """migrate-layout.sh would rewrite MONGO_DATA_PATH along with POSTGRES_DATA_PATH."""
    project, _, env = _compose_home(tmp_path, home)
    native = tmp_path / "native"
    _fill(native / "data/mongo/db", "WiredTiger")
    _fill(native / "data/mongo", "qdash-mongod.json")
    (project / "data/mongo").mkdir(parents=True)
    (project / "data/mongo/db").symlink_to(native / "data/mongo/db")
    _fill(project / "data/postgres", "PG_VERSION")
    env += "".join(f"{name}={value}\n" for name, value in BOTH_LEGACY.items())

    [message] = _errors(project, env, **(BOTH_LEGACY if exported else {}))

    assert message.startswith("POSTGRES_DATA_PATH=./postgres_data names")
    assert "set POSTGRES_DATA_PATH=./data/postgres in .env" in message
    assert MIGRATE not in message


@homes
@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="root reads every directory")
@pytest.mark.parametrize("locked", ["data/mongo", "config"])
@pytest.mark.parametrize("exported", [False, True])
def test_an_unknown_mongo_owner_rules_out_the_script_for_postgres(
    tmp_path: Path, home: str, locked: str, *, exported: bool
) -> None:
    project, _, env = _compose_home(tmp_path, home)
    native = tmp_path / "native"
    _fill(native / "data/mongo/db", "WiredTiger")
    (native / "config").mkdir()
    (project / "data/mongo").mkdir(parents=True)
    (project / "data/mongo/db").symlink_to(native / "data/mongo/db")
    _fill(project / "data/postgres", "PG_VERSION")
    env += "".join(f"{name}={value}\n" for name, value in BOTH_LEGACY.items())
    (native / locked).chmod(0)
    try:
        mongo, postgres = _errors(project, env, **(BOTH_LEGACY if exported else {}))
    finally:
        (native / locked).chmod(0o755)

    assert "cannot tell whether ./data/mongo/db is the database of a native" in mongo
    assert "set POSTGRES_DATA_PATH=./data/postgres in .env" in postgres
    assert MIGRATE not in mongo + postgres


@pytest.mark.parametrize("native", [False, True])
def test_a_native_mongo_database_rules_out_the_script_for_other_directories(
    tmp_path: Path, *, native: bool
) -> None:
    project, owner = tmp_path / "project", tmp_path / "owner"
    _fill(owner / "data/mongo/db", "WiredTiger")
    if native:
        _fill(owner / "data/mongo", "qdash-mongod.json")
    (project / "data/mongo").mkdir(parents=True)
    (project / "data/mongo/db").symlink_to(owner / "data/mongo/db")
    _fill(project / "calib_data")

    message = _errors(project, "MONGO_DATA_PATH=./mongo_data/data/db\n")[-1]

    assert "./calib_data -> ./data/calib" in message
    assert "CALIB_DATA_PATH=./calib_data" in message
    assert (MIGRATE in message) is not native
    assert ("by hand" in message) is native
