"""scripts/migrate-layout.sh, run with bash end to end in a scratch project directory."""

import os
import shlex
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/migrate-layout.sh"
LAYOUT_VARIABLES = (
    "COMPOSE_ENV_FILES",
    "COMPOSE_DISABLE_ENV_FILE",
    "QDASH_HOME",
    "QDASH_CONFIG_OVERRIDE_DIR",
    "QDASH_CONFIG_OVERRIDE_PATH",
    "CALIB_DATA_PATH",
    "MONGO_DATA_PATH",
    "POSTGRES_DATA_PATH",
    "QUBEX_CONFIG_PATH",
    "CONFIG_PATH",
    "UI_PORT",
)
# What the script runs, for a PATH without docker.
TOOLS = (
    "cat", "cp", "date", "dirname", "find", "grep", "head", "ls", "mkdir", "mktemp", "mv", "od",
    "printenv", "readlink", "rm", "rmdir", "sed", "tail", "tr",
)  # fmt: skip
non_root = pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="root ignores permissions"
)


def _bash() -> str:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is not installed")
    return bash


def run(
    project: Path, *args: str, cwd: Path | None = None, shell: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the script from ``cwd`` (default: the project, as an operator would)."""
    environ = {key: value for key, value in os.environ.items() if key not in LAYOUT_VARIABLES}
    command = [_bash(), str(SCRIPT), *args]
    if cwd is not None:
        command += ["--dir", str(project)]
    return subprocess.run(  # noqa: S603 - bash and the repository script
        command,
        capture_output=True,
        check=False,
        cwd=cwd or project,
        env=environ | (shell or {}),
        text=True,
    )


def fill(path: Path, name: str = "file", text: str = "data") -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / name).write_text(text)


def tree(root: Path) -> set[str]:
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() or path.is_symlink()
    }


def legacy_checkout(project: Path) -> None:
    """A checkout with every directory of the layout before data/."""
    fill(project / "config.local", "app.yaml")
    fill(project / "calib_data", "calib.json")
    (project / "calib_data/.gitkeep").touch()
    fill(project / "mongo_data/data/db", "collection.wt")
    (project / "mongo_data/.gitkeep").touch()
    (project / "mongo_data/data/.gitkeep").touch()
    fill(project / "postgres_data", "PG_VERSION")
    fill(project / "config/qubex-config", "chip.yaml")
    fill(project / "config/app", "settings.yaml")


LEGACY_ENV = """\
ENV="dev"
# Keep these paths
export QDASH_CONFIG_OVERRIDE_PATH=./config.local
CALIB_DATA_PATH=./calib_data  # calibration data
MONGO_DATA_PATH="./mongo_data/data/db"
POSTGRES_DATA_PATH='./postgres_data/'
CONFIG_PATH=./config/qubex-config
# CALIB_DATA_PATH=./calib_data
OTHER=./calib_data
"""

MIGRATED_ENV = """\
ENV="dev"
# Keep these paths
export QDASH_CONFIG_OVERRIDE_DIR=./config.d
CALIB_DATA_PATH=./data/calib  # calibration data
MONGO_DATA_PATH=./data/mongo/db
POSTGRES_DATA_PATH=./data/postgres
QUBEX_CONFIG_PATH=./data/plugins/qubex
# CALIB_DATA_PATH=./calib_data
OTHER=./calib_data
"""


def assert_refused(result: subprocess.CompletedProcess[str], message: str) -> None:
    assert result.returncode == 1, result.stdout + result.stderr
    assert message in result.stderr
    assert "moved " not in result.stdout
    assert "rm -r" not in result.stdout + result.stderr


def test_help_exits_0() -> None:
    result = subprocess.run(  # noqa: S603
        [_bash(), str(SCRIPT), "--help"], capture_output=True, check=False, text=True
    )
    assert result.returncode == 0
    assert "--execute" in result.stdout


def test_unknown_or_conflicting_flags_are_refused(tmp_path: Path) -> None:
    assert run(tmp_path, "--bogus").returncode == 2
    assert run(tmp_path, "--dry-run", "--execute").returncode == 2


def test_the_default_is_a_dry_run_that_changes_nothing(tmp_path: Path) -> None:
    legacy_checkout(tmp_path)
    (tmp_path / ".env").write_text(LEGACY_ENV)
    before = tree(tmp_path)

    result = run(tmp_path)

    assert result.returncode == 0, result.stderr
    assert tree(tmp_path) == before
    assert (tmp_path / ".env").read_text() == LEGACY_ENV
    for line in (
        "./config.local -> ./config.d",
        "./calib_data -> ./data/calib",
        "./mongo_data/data/db -> ./data/mongo/db",
        "./postgres_data -> ./data/postgres",
        "./config/qubex-config -> ./data/plugins/qubex",
        "CALIB_DATA_PATH=./data/calib",
        "Dry run: nothing was changed",
    ):
        assert line in result.stdout
    assert run(tmp_path, "--dry-run").stdout == result.stdout


def test_dir_names_project_paths_in_full(tmp_path: Path) -> None:
    project = tmp_path / "project"
    fill(project / "calib_data")

    result = run(project, cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    assert f"{project.resolve()}/calib_data -> {project.resolve()}/data/calib" in result.stdout


def test_execute_moves_every_directory_and_rewrites_env(tmp_path: Path) -> None:
    legacy_checkout(tmp_path)
    env = tmp_path / ".env"
    env.write_text(LEGACY_ENV)
    env.chmod(0o600)
    # setup-plugins creates the new Qubex default empty; it is replaced.
    (tmp_path / "data/plugins/qubex").mkdir(parents=True)

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert result.returncode == 0, result.stderr
    assert tree(tmp_path) == {
        ".env",
        ".env.bak",
        "config.d/app.yaml",
        "data/calib/calib.json",
        "data/calib/.gitkeep",
        "data/mongo/db/collection.wt",
        "data/postgres/PG_VERSION",
        "data/plugins/qubex/chip.yaml",
        "config/app/settings.yaml",
    }
    # The emptied ./mongo_data is removed; ./config keeps the rest of the repository config.
    assert not (tmp_path / "mongo_data").exists()
    assert env.read_text() == MIGRATED_ENV
    backup = tmp_path / ".env.bak"
    assert backup.read_text() == LEGACY_ENV
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert stat.S_IMODE(env.stat().st_mode) == 0o600

    again = run(tmp_path, "--execute", "--skip-running-check")
    assert again.returncode == 0, again.stderr
    assert "Nothing to migrate" in again.stdout
    assert env.read_text() == MIGRATED_ENV


def test_a_deploy_directory_moves_qubex_config(tmp_path: Path) -> None:
    fill(tmp_path / "qubex-config", "chip.yaml")
    fill(tmp_path / "calib_data", "calib.json")

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert result.returncode == 0, result.stderr
    assert tree(tmp_path) == {"data/plugins/qubex/chip.yaml", "data/calib/calib.json"}
    # Without a .env there is nothing to back up.
    assert not (tmp_path / ".env.bak").exists()


def test_an_existing_backup_is_never_overwritten(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("CALIB_DATA_PATH=./calib_data\n")
    (tmp_path / ".env.bak").write_text("an older backup\n")

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / ".env.bak").read_text() == "an older backup\n"
    [timestamped] = list(tmp_path.glob(".env.bak.*"))
    assert timestamped.read_text() == "CALIB_DATA_PATH=./calib_data\n"
    assert (tmp_path / ".env").read_text() == "CALIB_DATA_PATH=./data/calib\n"


def test_a_dangling_backup_symlink_is_left_alone(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("CALIB_DATA_PATH=./calib_data\n")
    (tmp_path / ".env.bak").symlink_to(tmp_path / "missing")

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "missing").exists()
    [timestamped] = list(tmp_path.glob(".env.bak.*"))
    assert timestamped.read_text() == "CALIB_DATA_PATH=./calib_data\n"
    assert not list(tmp_path.glob(".env.migrate-layout.tmp*"))


def test_a_non_empty_destination_is_never_overwritten(tmp_path: Path) -> None:
    fill(tmp_path / "calib_data", "old.json")
    fill(tmp_path / "data/calib", "new.json")
    fill(tmp_path / "postgres_data", "PG_VERSION")
    (tmp_path / ".env").write_text("CALIB_DATA_PATH=./calib_data\n")

    for mode in ("--dry-run", "--execute"):
        result = run(tmp_path, mode, "--skip-running-check")

        assert_refused(result, "./data/calib already exists and is not empty")
    # Nothing moves while any conflict remains, not even the unrelated postgres_data.
    assert tree(tmp_path) == {
        "calib_data/old.json",
        "data/calib/new.json",
        "postgres_data/PG_VERSION",
        ".env",
    }
    assert (tmp_path / ".env").read_text() == "CALIB_DATA_PATH=./calib_data\n"


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("WiredTiger", "but so does ./data/mongo, outside ./data/mongo/db"),
        ("qdash-mongod.json", "./data/mongo belongs to a native qdash server start instance"),
    ],
)
@pytest.mark.parametrize("env", ["", "MONGO_DATA_PATH=./mongo_data/data/db\n"])
def test_files_beside_the_new_database_directory_are_refused(
    tmp_path: Path, name: str, message: str, env: str
) -> None:
    """A database or a native instance's marker in ./data/mongo must not end up around another."""
    fill(tmp_path / "mongo_data/data/db", "collection.wt")
    fill(tmp_path / "data/mongo", name)
    (tmp_path / "data/mongo/db").mkdir()
    (tmp_path / ".env").write_text(env)

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert_refused(result, message)
    assert tree(tmp_path) == {"mongo_data/data/db/collection.wt", f"data/mongo/{name}", ".env"}


@pytest.mark.parametrize("home", ["project", "env", "shell"])
@pytest.mark.parametrize("mode", ["--dry-run", "--execute"])
@pytest.mark.parametrize("linked", [False, True])
def test_mongo_files_beside_an_empty_database_are_refused_without_a_legacy_directory(
    tmp_path: Path, home: str, mode: str, *, linked: bool
) -> None:
    project, site = tmp_path / "project", tmp_path / "site"
    project.mkdir()
    root = project if home == "project" else site
    if linked:
        fill(tmp_path / "disk", "WiredTiger")
        (root / "data").mkdir(parents=True)
        (root / "data/mongo").symlink_to(tmp_path / "disk")
    else:
        fill(root / "data/mongo", "WiredTiger")
    env = f"QDASH_HOME={site}\n" if home == "env" else ""
    shell = {"QDASH_HOME": str(site)} if home == "shell" else {}
    (project / ".env").write_text(env)

    result = run(project, mode, "--skip-running-check", shell=shell)

    label = "./data/mongo" if home == "project" else f"{site.resolve()}/data/mongo"
    assert_refused(result, "holds files directly")
    assert "Nothing to migrate" not in result.stdout
    assert "Migration complete" not in result.stdout
    assert f"move those files into {label}/db" in result.stderr
    assert f"MONGO_DATA_PATH={label}" in result.stderr

    (project / ".env").write_text(f"{env}MONGO_DATA_PATH={root}/data/mongo\n")
    assert run(project, mode, "--skip-running-check", shell=shell).returncode == 0
    (project / ".env").write_text(env)
    fill(root / "data/mongo/db", "WiredTiger")
    result = run(project, mode, "--skip-running-check", shell=shell)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("home", ["project", "elsewhere"])
def test_an_empty_linked_database_is_not_a_misplaced_file(tmp_path: Path, home: str) -> None:
    project = tmp_path / "project"
    project.mkdir()
    root = project if home == "project" else tmp_path / "site"
    (tmp_path / "disk").mkdir()
    (root / "data/mongo").mkdir(parents=True)
    (root / "data/mongo/db").symlink_to(tmp_path / "disk")
    (project / ".env").write_text("" if home == "project" else f"QDASH_HOME={root}\n")

    result = run(project, "--execute", "--skip-running-check")

    assert result.returncode == 0, result.stderr


@non_root
@pytest.mark.parametrize("home", ["project", "elsewhere"])
@pytest.mark.parametrize("locked", ["data/mongo", "data"])
@pytest.mark.parametrize("files", ["data/mongo", "data/mongo/db"])
def test_an_unreadable_mongo_directory_may_be_the_database(
    tmp_path: Path, home: str, locked: str, files: str
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    root = project if home == "project" else tmp_path / "site"
    fill(root / files, "WiredTiger")
    (project / ".env").write_text("" if home == "project" else f"QDASH_HOME={root}\n")
    (root / locked).chmod(0)
    try:
        result = run(project, "--execute", "--skip-running-check")
    finally:
        (root / locked).chmod(0o700)
    assert_refused(result, "data/mongo cannot be inspected by this user")
    assert "Nothing to migrate" not in result.stdout
    assert "Migration complete" not in result.stdout


@pytest.mark.parametrize("existing", ["data/mongo", "data/mongo/db"])
def test_an_empty_database_destination_is_reused(tmp_path: Path, existing: str) -> None:
    fill(tmp_path / "mongo_data/data/db", "collection.wt")
    (tmp_path / existing).mkdir(parents=True)
    (tmp_path / existing / ".gitkeep").touch()

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "data/mongo/db/collection.wt").is_file()
    assert not (tmp_path / "mongo_data").exists()


def test_two_qubex_trees_are_a_conflict(tmp_path: Path) -> None:
    fill(tmp_path / "qubex-config", "a.yaml")
    fill(tmp_path / "config/qubex-config", "b.yaml")

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert_refused(result, "both ./qubex-config and ./config/qubex-config hold files")
    assert tree(tmp_path) == {"qubex-config/a.yaml", "config/qubex-config/b.yaml"}


def test_a_custom_path_in_env_is_left_alone(tmp_path: Path) -> None:
    fill(tmp_path / "calib_data", "stale.json")
    (tmp_path / ".env").write_text("CALIB_DATA_PATH=/srv/qdash/calib\n")

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert result.returncode == 0, result.stderr
    assert "CALIB_DATA_PATH (.env) names /srv/qdash/calib" in result.stdout
    assert tree(tmp_path) == {"calib_data/stale.json", ".env"}


@pytest.mark.parametrize(
    ("env", "shell", "message"),
    [
        ("QDASH_HOME=/srv/qdash/\n", {}, "QDASH_HOME (.env) names /srv/qdash/"),
        ("", {"QDASH_HOME": "/srv/qdash"}, "QDASH_HOME (shell) names /srv/qdash"),
        ("QDASH_HOME=$HOME/qdash\n", {}, "QDASH_HOME in ./.env uses a variable"),
        ("QDASH_HOME: /srv/qdash\n", {}, "QDASH_HOME uses the KEY: VALUE form"),
    ],
    ids=["env-file", "shell", "variable", "colon"],
)
@pytest.mark.parametrize("legacy", ["calib_data", "mongo_data"])
def test_a_home_elsewhere_is_refused(
    tmp_path: Path, env: str, shell: dict[str, str], message: str, legacy: str
) -> None:
    """Compose mounts the defaults under QDASH_HOME, so a move to ./data would lose the data."""
    fill(tmp_path / legacy)
    (tmp_path / ".env").write_text(env)

    result = run(tmp_path, "--execute", "--skip-running-check", shell=shell)

    assert_refused(result, message)
    if "names" in message:
        target = {"calib_data": "calib", "mongo_data": "mongo/db"}[legacy]
        assert f"Compose mounts /srv/qdash/data/{target}, not ./data/{target}" in result.stderr
    assert tree(tmp_path) == {f"{legacy}/file", ".env"}


@pytest.mark.parametrize(
    ("shell", "message"),
    [
        ({"COMPOSE_ENV_FILES": "site.env"}, "COMPOSE_ENV_FILES=site.env makes Compose"),
        ({"COMPOSE_ENV_FILES": ".env,site.env"}, "COMPOSE_ENV_FILES=.env,site.env makes"),
        (
            {"COMPOSE_ENV_FILES": "site.env", "COMPOSE_DISABLE_ENV_FILE": "true"},
            "COMPOSE_ENV_FILES=site.env makes Compose",
        ),
        ({"COMPOSE_DISABLE_ENV_FILE": "true"}, "COMPOSE_DISABLE_ENV_FILE=true makes Compose"),
        ({"COMPOSE_DISABLE_ENV_FILE": "1"}, "COMPOSE_DISABLE_ENV_FILE=1 makes Compose"),
    ],
)
@pytest.mark.parametrize("mode", ["--dry-run", "--execute"])
def test_other_compose_env_files_are_refused(
    tmp_path: Path, shell: dict[str, str], message: str, mode: str
) -> None:
    """Compose would mount the QDASH_HOME of a file this script does not read."""
    fill(tmp_path / "calib_data")
    (tmp_path / ".env").write_text("CALIB_DATA_PATH=./calib_data\n")
    (tmp_path / "site.env").write_text("QDASH_HOME=/srv/site\n")
    before = tree(tmp_path)

    result = run(tmp_path, mode, "--skip-running-check", shell=shell)

    assert_refused(result, message)
    assert tree(tmp_path) == before
    assert (tmp_path / ".env").read_text() == "CALIB_DATA_PATH=./calib_data\n"


@pytest.mark.parametrize(
    "shell",
    [
        {"COMPOSE_ENV_FILES": ""},
        {"COMPOSE_ENV_FILES": ","},
        {"COMPOSE_ENV_FILES": ".env"},
        {"COMPOSE_ENV_FILES": "./.env", "COMPOSE_DISABLE_ENV_FILE": "true"},
        {"COMPOSE_DISABLE_ENV_FILE": "false"},
    ],
)
def test_a_selection_of_the_default_env_file_migrates(
    tmp_path: Path, shell: dict[str, str]
) -> None:
    fill(tmp_path / "calib_data")
    (tmp_path / ".env").write_text("CALIB_DATA_PATH=./calib_data\n")

    result = run(tmp_path, "--execute", "--skip-running-check", shell=shell)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / ".env").read_text() == "CALIB_DATA_PATH=./data/calib\n"


def test_a_home_elsewhere_keeps_a_path_set_in_env_movable(tmp_path: Path) -> None:
    """The variable, not QDASH_HOME, places the directory before and after the move."""
    fill(tmp_path / "calib_data")
    (tmp_path / ".env").write_text("QDASH_HOME=/srv/qdash\nCALIB_DATA_PATH=./calib_data\n")

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert result.returncode == 0, result.stderr
    assert tree(tmp_path) == {"data/calib/file", ".env", ".env.bak"}
    env = (tmp_path / ".env").read_text()
    assert env == "QDASH_HOME=/srv/qdash\nCALIB_DATA_PATH=./data/calib\n"


LEGACY_SOURCES = [
    ("QDASH_CONFIG_OVERRIDE_DIR", "config.local", "config.d"),
    ("CALIB_DATA_PATH", "calib_data", "data/calib"),
    ("MONGO_DATA_PATH", "mongo_data/data/db", "data/mongo/db"),
    ("POSTGRES_DATA_PATH", "postgres_data", "data/postgres"),
    ("QUBEX_CONFIG_PATH", "config/qubex-config", "data/plugins/qubex"),
    ("QUBEX_CONFIG_PATH", "qubex-config", "data/plugins/qubex"),
]


@pytest.mark.parametrize(("variable", "legacy", "target"), LEGACY_SOURCES)
@pytest.mark.parametrize(
    "home",
    [
        "{project}/{legacy}",
        "{project}/{legacy}/site",
        "./{legacy}/site/",
        "{project}/other/../{legacy}/site",
        "{project}/{legacy}/not-created/yet",
        "{outside}/source-alias/site",
        "{outside}/home-alias",
        "{outside}/home-alias/not-created",
    ],
)
@pytest.mark.parametrize("source", ["env-file", "shell"])
def test_a_directory_that_contains_the_home_is_never_moved(
    tmp_path: Path, variable: str, legacy: str, target: str, home: str, source: str
) -> None:
    """The variable places the category, but the move would take the other data away with it."""
    project, outside = tmp_path / "project", tmp_path / "outside"
    fill(project / legacy)
    fill(project / legacy / "site/data/postgres")
    outside.mkdir()
    (outside / "source-alias").symlink_to(project / legacy)
    (outside / "home-alias").symlink_to(project / legacy / "site")
    value = home.format(project=project, legacy=legacy, outside=outside)
    env = f"{variable}=./{legacy}\n" + (f"QDASH_HOME={value}\n" if source == "env-file" else "")
    (project / ".env").write_text(env)
    before = tree(project)

    shell = {"QDASH_HOME": value} if source == "shell" else {}
    result = run(project, "--execute", "--skip-running-check", shell=shell)

    assert_refused(result, f"names {value}, inside ./{legacy}")
    assert tree(project) == before
    assert not (project / target).exists()
    assert (project / ".env").read_text() == env


@pytest.mark.parametrize(("variable", "legacy", "target"), LEGACY_SOURCES)
@pytest.mark.parametrize(
    "home",
    [
        "./{legacy}/link",
        "./{legacy}/link/sub",
        "./{legacy}/link/not-created",
        "{project}/{legacy}/link",
        "{outside}/source-alias/link/sub",
        # Neither this path nor its target is in the source, but the link between them is.
        "{outside}/chain/sub",
    ],
)
def test_a_directory_with_a_symlink_to_the_home_is_never_moved(
    tmp_path: Path, variable: str, legacy: str, target: str, home: str
) -> None:
    """The home is elsewhere, but its path would break once the symlink moves."""
    project, outside = tmp_path / "project", tmp_path / "outside"
    fill(project / legacy)
    fill(outside / "site/sub")
    (project / legacy / "link").symlink_to(
        os.path.relpath(outside / "site", project / legacy), target_is_directory=True
    )
    (outside / "source-alias").symlink_to(project / legacy)
    (outside / "chain").symlink_to(project / legacy / "link")
    value = home.format(project=project, legacy=legacy, outside=outside)
    env = f"QDASH_HOME={value}\n{variable}=./{legacy}\n"
    (project / ".env").write_text(env)
    before = tree(project)

    result = run(project, "--execute", "--skip-running-check")

    assert_refused(result, f"names {value}, inside ./{legacy} or reached through it")
    assert tree(project) == before
    assert not (project / target).exists()
    assert (project / ".env").read_text() == env


@pytest.mark.parametrize(("variable", "legacy", "target"), LEGACY_SOURCES)
@pytest.mark.parametrize(
    "link_target",
    [
        "{legacy}/{up}/site",
        "{project}/{legacy}/{up}/site",
        "./other/../{legacy}/sub/../{up}/site",
        # The .. follows another symlink, so it leaves the directory that one names.
        "alias/{up}/site",
        "nested",
    ],
)
@pytest.mark.parametrize("home", ["./via", "./via/sub", "./via/not-created"])
def test_a_symlink_target_that_leaves_the_source_again_still_needs_it(
    tmp_path: Path, variable: str, legacy: str, target: str, link_target: str, home: str
) -> None:
    """The kernel enters the source before the .. leaves it, so the move would break the link."""
    fill(tmp_path / legacy)
    fill(tmp_path / legacy / "sub")
    fill(tmp_path / "site/sub")
    (tmp_path / "other").mkdir()
    up = "/".join([".."] * len(Path(legacy).parts))
    (tmp_path / "alias").symlink_to(legacy)
    (tmp_path / "nested").symlink_to(f"{legacy}/{up}/site")
    (tmp_path / "via").symlink_to(link_target.format(legacy=legacy, project=tmp_path, up=up))
    assert (tmp_path / "via/sub/file").is_file()
    env = f"QDASH_HOME={home}\n{variable}=./{legacy}\n"
    (tmp_path / ".env").write_text(env)
    before = tree(tmp_path)

    for mode in ("--dry-run", "--execute"):
        result = run(tmp_path, mode, "--skip-running-check")
        assert_refused(result, f"names {home}, inside ./{legacy} or reached through it")

    assert tree(tmp_path) == before
    assert not (tmp_path / target).exists()
    assert (tmp_path / ".env").read_text() == env


def test_a_symlink_target_with_dot_dot_outside_the_source_keeps_it_movable(tmp_path: Path) -> None:
    fill(tmp_path / "calib_data")
    fill(tmp_path / "site")
    (tmp_path / "other").mkdir()
    (tmp_path / "via").symlink_to("other/../site")
    (tmp_path / ".env").write_text("QDASH_HOME=./via\nCALIB_DATA_PATH=./calib_data\n")

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "data/calib/file").is_file()
    assert (tmp_path / "via/file").is_file()


@pytest.mark.parametrize("home", ["./loop", "./loop/site"])
def test_a_symlink_loop_in_the_home_stops_an_explicit_move(tmp_path: Path, home: str) -> None:
    fill(tmp_path / "calib_data")
    (tmp_path / "loop").symlink_to("loop")
    (tmp_path / ".env").write_text(f"QDASH_HOME={home}\nCALIB_DATA_PATH=./calib_data\n")
    before = tree(tmp_path)

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert_refused(result, f"QDASH_HOME (.env) is {home}, which this script cannot resolve")
    assert tree(tmp_path) == before


@pytest.mark.parametrize(("variable", "legacy", "target"), LEGACY_SOURCES)
@pytest.mark.parametrize(
    "home",
    [
        "{outside}/site",
        "{outside}/site-alias",
        "{outside}/not-created",
        # A name that only starts with the source's name, and a path that leaves the source.
        "{project}/{legacy}-site",
        "{project}/{legacy}/../site",
    ],
)
def test_a_home_outside_the_source_keeps_an_explicit_path_movable(
    tmp_path: Path, variable: str, legacy: str, target: str, home: str
) -> None:
    project, outside = tmp_path / "project", tmp_path / "outside"
    fill(project / legacy)
    (outside / "site").mkdir(parents=True)
    (outside / "site-alias").symlink_to(outside / "site")
    value = home.format(project=project, legacy=legacy, outside=outside)
    (project / ".env").write_text(f"QDASH_HOME={value}\n{variable}=./{legacy}\n")

    result = run(project, "--execute", "--skip-running-check")

    assert result.returncode == 0, result.stderr
    assert tree(project) == {f"{target}/file", ".env", ".env.bak"}
    assert (project / ".env").read_text() == f"QDASH_HOME={value}\n{variable}=./{target}\n"


@pytest.mark.parametrize("home", ["$HOME/qdash", "./dangling", "./dangling/site"])
def test_a_home_that_cannot_be_resolved_stops_an_explicit_move(tmp_path: Path, home: str) -> None:
    fill(tmp_path / "calib_data")
    (tmp_path / "dangling").symlink_to(tmp_path / "calib_data/missing")
    (tmp_path / ".env").write_text(f"QDASH_HOME={home}\nCALIB_DATA_PATH=./calib_data\n")
    before = tree(tmp_path)

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert_refused(result, f"QDASH_HOME (.env) is {home}, which this script cannot resolve")
    assert tree(tmp_path) == before


@pytest.mark.parametrize("home", ["", ".", "./", "{project}"])
def test_a_home_in_the_project_directory_migrates(tmp_path: Path, home: str) -> None:
    fill(tmp_path / "calib_data")
    (tmp_path / ".env").write_text("QDASH_HOME=/srv/qdash\n")

    result = run(
        tmp_path,
        "--execute",
        "--skip-running-check",
        shell={"QDASH_HOME": home.format(project=tmp_path)},
    )

    assert result.returncode == 0, result.stderr
    assert tree(tmp_path) == {"data/calib/file", ".env"}


def test_the_override_dir_wins_over_the_legacy_override_path(tmp_path: Path) -> None:
    fill(tmp_path / "config.local", "app.yaml")
    env = "QDASH_CONFIG_OVERRIDE_DIR=./site\nQDASH_CONFIG_OVERRIDE_PATH=./config.local\n"
    (tmp_path / ".env").write_text(env)

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / ".env").read_text() == env
    assert (tmp_path / "config.local/app.yaml").is_file()


@pytest.mark.parametrize(
    ("variable", "value", "legacy"),
    [
        ("CALIB_DATA_PATH", "./calib_data", "calib_data"),
        ("MONGO_DATA_PATH", "./mongo_data/data/db/", "mongo_data/data/db"),
        ("CONFIG_PATH", "./config/qubex-config", "config/qubex-config"),
        ("QDASH_CONFIG_OVERRIDE_PATH", "config.local", "config.local"),
    ],
)
def test_a_shell_exported_legacy_path_is_refused(
    tmp_path: Path, variable: str, value: str, legacy: str
) -> None:
    """The shell wins over .env, so moving the directory would cut the stack off from it."""
    fill(tmp_path / legacy)
    fill(tmp_path / "postgres_data")
    (tmp_path / ".env").write_text(f"{variable}={value}\n")

    result = run(tmp_path, "--execute", "--skip-running-check", shell={variable: value})

    assert_refused(result, f"the shell exports {variable}={value}")
    assert f"unset {variable}" in result.stderr
    assert tree(tmp_path) == {f"{legacy}/file", "postgres_data/file", ".env"}
    assert (tmp_path / ".env").read_text() == f"{variable}={value}\n"


def test_a_shell_exported_new_path_is_fine(tmp_path: Path) -> None:
    fill(tmp_path / "calib_data")

    result = run(
        tmp_path, "--execute", "--skip-running-check", shell={"CALIB_DATA_PATH": "./data/calib"}
    )

    assert result.returncode == 0, result.stderr
    assert tree(tmp_path) == {"data/calib/file"}


@pytest.mark.parametrize("env", ["", "CALIB_DATA_PATH=./calib_data\n"])
def test_a_symlinked_legacy_directory_is_refused(tmp_path: Path, env: str) -> None:
    project = tmp_path / "project"
    project.mkdir()
    fill(tmp_path / "external", "calib.json")
    (project / "calib_data").symlink_to(tmp_path / "external")
    fill(project / "postgres_data")
    (project / ".env").write_text(env)

    result = run(project, "--execute", "--skip-running-check")

    assert_refused(result, "./calib_data is a symlink")
    assert (project / "calib_data").is_symlink()
    assert (tmp_path / "external/calib.json").is_file()
    assert (project / "postgres_data/file").is_file()
    assert not (project / "data").exists()
    assert (project / ".env").read_text() == env


def test_a_symlinked_parent_of_a_legacy_directory_is_refused(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    fill(tmp_path / "external/data/db")
    (project / "mongo_data").symlink_to(tmp_path / "external")

    result = run(project, "--execute", "--skip-running-check")

    assert_refused(result, "./mongo_data is a symlink")
    assert (tmp_path / "external/data/db/file").is_file()


def test_a_file_in_place_of_a_legacy_directory_is_refused(tmp_path: Path) -> None:
    (tmp_path / "calib_data").write_text("not a directory")
    fill(tmp_path / "postgres_data")

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert_refused(result, "./calib_data is not a directory")
    assert tree(tmp_path) == {"calib_data", "postgres_data/file"}


@non_root
def test_a_read_only_env_stops_before_anything_moves(tmp_path: Path) -> None:
    fill(tmp_path / "calib_data")
    env = tmp_path / ".env"
    env.write_text("CALIB_DATA_PATH=./calib_data\n")
    env.chmod(0o400)

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert_refused(result, "./.env is not a writable regular file")
    assert tree(tmp_path) == {"calib_data/file", ".env"}
    assert not (tmp_path / ".env.bak").exists()


def test_a_symlinked_env_stops_before_anything_moves(tmp_path: Path) -> None:
    fill(tmp_path / "calib_data")
    (tmp_path / "real.env").write_text("CALIB_DATA_PATH=./calib_data\n")
    (tmp_path / ".env").symlink_to(tmp_path / "real.env")

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert_refused(result, "./.env is a symlink")
    assert (tmp_path / "calib_data/file").is_file()


def test_a_file_in_place_of_the_data_directory_is_refused(tmp_path: Path) -> None:
    fill(tmp_path / "calib_data")
    fill(tmp_path / "config.local")
    (tmp_path / "data").write_text("not a directory")

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert_refused(
        result, "./data, on the way to the new location ./data/calib, is not a directory"
    )
    # config.local -> config.d would have worked, but nothing moves.
    assert tree(tmp_path) == {"calib_data/file", "config.local/file", "data"}


def test_a_symlinked_destination_is_refused(tmp_path: Path) -> None:
    project = tmp_path / "project"
    fill(project / "calib_data")
    fill(project / "config.local")
    (tmp_path / "elsewhere").mkdir()
    (project / "data").mkdir()
    (project / "data/calib").symlink_to(tmp_path / "elsewhere")

    result = run(project, "--execute", "--skip-running-check")

    assert_refused(
        result, "./data/calib, on the way to the new location ./data/calib, is a symlink"
    )
    assert (project / "calib_data/file").is_file()
    assert (project / "config.local/file").is_file()
    assert not any((tmp_path / "elsewhere").iterdir())


@pytest.mark.parametrize("args", [(), ("--execute", "--skip-running-check")])
def test_empty_or_placeholder_directories_are_a_no_op(
    tmp_path: Path, args: tuple[str, ...]
) -> None:
    (tmp_path / "calib_data").mkdir()
    (tmp_path / "calib_data/.gitkeep").touch()
    (tmp_path / "mongo_data/data/db").mkdir(parents=True)
    (tmp_path / "postgres_data").mkdir()

    result = run(tmp_path, *args)

    assert result.returncode == 0, result.stderr
    assert "Nothing to migrate" in result.stdout
    assert (tmp_path / "calib_data/.gitkeep").is_file()
    assert not (tmp_path / "data").exists()


def test_a_legacy_ui_port_client_url_is_reported(tmp_path: Path) -> None:
    env = "UI_PORT=5714\nCLIENT_URL=http://localhost:${UI_PORT}\n"
    (tmp_path / ".env").write_text(env)

    result = run(tmp_path)

    assert result.returncode == 0
    assert "QDASH_PORT replaces UI_PORT" in result.stderr
    assert (tmp_path / ".env").read_text() == env


@non_root
@pytest.mark.parametrize("name", ["lab", "my lab & co"])
def test_a_directory_it_cannot_move_stops_before_anything_moves(tmp_path: Path, name: str) -> None:
    project = tmp_path / name
    fill(project / "calib_data", "calib.json")
    postgres = project / "postgres_data"
    fill(postgres, "PG_VERSION")
    postgres.chmod(0o500)
    try:
        result = run(project, "--execute", "--skip-running-check", cwd=tmp_path)
    finally:
        postgres.chmod(0o755)

    assert_refused(result, "nothing was moved")
    [hint] = [line for line in result.stderr.splitlines() if " && sudo mv " in line]
    # The paths are quoted for the shell and name the project in full.
    base = str(project.resolve())
    assert shlex.split(hint) == [
        "mkdir", "-p", f"{base}/data", "&&",
        "sudo", "mv", f"{base}/postgres_data", f"{base}/data/postgres",
    ]  # fmt: skip
    assert tree(project) == {"calib_data/calib.json", "postgres_data/PG_VERSION"}


@non_root
@pytest.mark.parametrize(
    ("data_mode", "make_parent"),
    [(None, "mkdir"), (0o755, "mkdir"), (0o500, "sudo mkdir")],
    ids=["absent", "writable", "read-only"],
)
def test_the_sudo_hint_creates_parents_as_the_operator_where_possible(
    tmp_path: Path, data_mode: int | None, make_parent: str
) -> None:
    """A ./data that sudo mkdir creates belongs to root and blocks the moves that need no sudo."""
    database = tmp_path / "mongo_data/data/db"
    fill(database, "collection.wt")
    database.chmod(0o500)
    data = tmp_path / "data"
    if data_mode is not None:
        data.mkdir()
        data.chmod(data_mode)
    try:
        result = run(tmp_path, "--execute", "--skip-running-check")
    finally:
        database.chmod(0o755)
        if data_mode is not None:
            data.chmod(0o755)

    assert_refused(result, "nothing was moved")
    hints = [line.strip() for line in result.stderr.splitlines() if " && sudo mv " in line]
    assert hints == [
        f"{make_parent} -p ./data/mongo && sudo mv ./mongo_data/data/db ./data/mongo/db"
    ]


def test_a_run_after_moving_the_databases_by_hand_rewrites_env(tmp_path: Path) -> None:
    """The state the sudo hints leave, which check_deploy_config.py sends back here."""
    fill(tmp_path / "data/mongo/db", "collection.wt")
    fill(tmp_path / "data/postgres", "PG_VERSION")
    (tmp_path / "mongo_data/data").mkdir(parents=True)
    (tmp_path / ".env").write_text(
        "MONGO_DATA_PATH=./mongo_data/data/db\nPOSTGRES_DATA_PATH=./postgres_data\n"
    )

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / ".env").read_text() == (
        "MONGO_DATA_PATH=./data/mongo/db\nPOSTGRES_DATA_PATH=./data/postgres\n"
    )


@non_root
def test_a_root_owned_empty_destination_gets_rmdir_not_rm(tmp_path: Path) -> None:
    fill(tmp_path / "calib_data")
    target = tmp_path / "data/calib"
    target.mkdir(parents=True)
    (tmp_path / "data").chmod(0o500)
    try:
        result = run(tmp_path, "--execute", "--skip-running-check")
    finally:
        (tmp_path / "data").chmod(0o755)

    assert_refused(result, "sudo rmdir ./data/calib && sudo mv ./calib_data ./data/calib")
    assert (tmp_path / "calib_data/file").is_file()


def _fake_docker(tmp_path: Path, script: str) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text("#!/bin/sh\n" + script)
    docker.chmod(0o755)
    return bin_dir


def test_running_containers_stop_the_move(tmp_path: Path) -> None:
    project = tmp_path / "project"
    fill(project / "calib_data", "calib.json")
    (project / "compose.yaml").write_text("services: {}\n")
    bin_dir = _fake_docker(tmp_path, "echo 0123456789ab\n")

    result = run(project, "--execute", shell={"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"})

    # A plain `docker compose down` leaves the containers of a profile, such as tunnel, running.
    assert_refused(result, "docker compose --profile '*' down")
    assert (project / "calib_data/calib.json").is_file()


def test_a_failing_docker_fails_closed(tmp_path: Path) -> None:
    project = tmp_path / "project"
    fill(project / "calib_data", "calib.json")
    (project / "compose.yaml").write_text("services: {}\n")
    bin_dir = _fake_docker(tmp_path, "echo 'Cannot connect to the Docker daemon' >&2\nexit 1\n")

    result = run(project, "--execute", shell={"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"})

    assert_refused(result, "--skip-running-check")
    assert "docker compose --profile '*' down" in result.stderr
    assert (project / "calib_data/calib.json").is_file()


def test_a_missing_docker_cli_fails_closed(tmp_path: Path) -> None:
    project = tmp_path / "project"
    fill(project / "calib_data", "calib.json")
    (project / "compose.yaml").write_text("services: {}\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in TOOLS:
        found = shutil.which(tool)
        assert found is not None, tool
        (bin_dir / tool).symlink_to(found)

    result = run(project, "--execute", shell={"PATH": str(bin_dir)})

    assert_refused(result, "the docker CLI is not on PATH")
    assert "--skip-running-check" in result.stderr
    assert "docker compose --profile '*' down" in result.stderr
    assert tree(project) == {"calib_data/calib.json", "compose.yaml"}


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ("\ufeffENV=dev\nCALIB_DATA_PATH=./calib_data\n", "UTF-8 byte order mark"),
        ("CALIB_DATA_PATH: ./calib_data\n", "CALIB_DATA_PATH uses the KEY: VALUE form"),
        ('CERT="-----BEGIN\nabc\n-----END"\nCALIB_DATA_PATH=./calib_data\n', "continues on"),
        ("CALIB_DATA_PATH='./calib_data\n", "continues on"),
        ("BASE=.\nCALIB_DATA_PATH=${BASE}/calib_data\n", "uses a variable"),
        ('CALIB_DATA_PATH="$PWD/calib_data"\n', "uses a variable"),
        (
            "CONFIG_PATH=./config/qubex-config\nCHIPS=${CONFIG_PATH}/64Q\n",
            "line 2 refers to $CONFIG_PATH",
        ),
        (
            "QDASH_CONFIG_OVERRIDE_PATH=./config.local\nX=$QDASH_CONFIG_OVERRIDE_PATH\n",
            "line 2 refers to $QDASH_CONFIG_OVERRIDE_PATH",
        ),
    ],
    ids=[
        "bom",
        "colon",
        "multiline-double",
        "multiline-single",
        "braced",
        "bare",
        "config-ref",
        "override-ref",
    ],  # fmt: skip
)
def test_env_syntax_it_cannot_rewrite_is_refused(tmp_path: Path, env: str, message: str) -> None:
    for legacy in ("calib_data", "config/qubex-config", "config.local"):
        fill(tmp_path / legacy)
    (tmp_path / ".env").write_text(env, encoding="utf-8")
    before = tree(tmp_path)

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert_refused(result, message)
    assert tree(tmp_path) == before
    assert (tmp_path / ".env").read_text(encoding="utf-8") == env


@pytest.mark.parametrize(
    "env",
    [
        "OTHER='I\\'m first\nCALIB_DATA_PATH=./calib_data\nlast'\n",
        "OTHER: 'first\nCALIB_DATA_PATH=./calib_data\nlast'\n",
        "OTHER='closed'trailing\nCALIB_DATA_PATH=./calib_data\n",
    ],
    ids=["escaped-single", "colon-single", "unclean-close"],
)
def test_a_value_that_may_span_lines_is_refused(tmp_path: Path, env: str) -> None:
    fill(tmp_path / "calib_data")
    (tmp_path / ".env").write_text(env)

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert_refused(result, "the quoted value of OTHER continues on the next line")
    assert tree(tmp_path) == {"calib_data/file", ".env"}
    assert (tmp_path / ".env").read_text() == env


@non_root
def test_an_unsearchable_legacy_parent_is_refused(tmp_path: Path) -> None:
    """Under chmod 000 config, config/qubex-config looks absent; .env must not be rewritten."""
    fill(tmp_path / "config/qubex-config", "chip.yaml")
    env = "CONFIG_PATH=./config/qubex-config\n"
    (tmp_path / ".env").write_text(env)
    (tmp_path / "config").chmod(0)
    try:
        result = run(tmp_path, "--execute", "--skip-running-check")
    finally:
        (tmp_path / "config").chmod(0o755)

    assert_refused(result, "./config cannot be searched")
    assert (tmp_path / ".env").read_text() == env
    assert not (tmp_path / ".env.bak").exists()
    assert tree(tmp_path) == {"config/qubex-config/chip.yaml", ".env"}


@non_root
def test_a_writable_but_unsearchable_data_directory_stops_every_move(tmp_path: Path) -> None:
    fill(tmp_path / "config.local", "app.yaml")
    fill(tmp_path / "calib_data", "calib.json")
    (tmp_path / "data").mkdir()
    (tmp_path / "data").chmod(0o600)
    try:
        result = run(tmp_path, "--execute", "--skip-running-check")
    finally:
        (tmp_path / "data").chmod(0o755)

    assert_refused(
        result, "./data, on the way to the new location ./data/calib, cannot be searched"
    )
    assert tree(tmp_path) == {"config.local/app.yaml", "calib_data/calib.json"}
    assert not (tmp_path / "config.d").exists()


def test_a_qubex_config_path_reference_is_not_a_config_path_reference(tmp_path: Path) -> None:
    fill(tmp_path / "config/qubex-config")
    env = "CONFIG_PATH=./config/qubex-config\nOTHER=${QUBEX_CONFIG_PATH:-x}\n"
    (tmp_path / ".env").write_text(env)

    result = run(tmp_path, "--execute", "--skip-running-check")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / ".env").read_text() == (
        "QUBEX_CONFIG_PATH=./data/plugins/qubex\nOTHER=${QUBEX_CONFIG_PATH:-x}\n"
    )
