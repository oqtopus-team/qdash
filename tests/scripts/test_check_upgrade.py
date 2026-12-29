"""scripts/check-upgrade.sh, run with bash end to end in a scratch project directory."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from tests.mise_tasks import MISE_TASKS, ROOT

SCRIPT = ROOT / "scripts/check-upgrade.sh"
CANARY = "SUPER_SECRET_TOKEN_12345"
# The simulator needs no chip configuration; the tests of the Qubex tree select qubex.
CLEAN = 'ENV="dev"\nDEFAULT_BACKEND="qubex_emulator"\nMONGO_VERSION=8.0.4\n'
READY = "Summary: 0 error(s), 0 warning(s) — ready to deploy."
non_root = pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="root ignores permissions"
)


def run(
    project: Path, *args: str, shell_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the script in ``project`` with only ``shell_env`` and the basic environment set."""
    # macOS ships bash 3.2 here, the oldest release the script supports.
    bash = "/bin/bash" if Path("/bin/bash").exists() else shutil.which("bash")
    if bash is None:
        pytest.skip("bash is not installed")
    environ = {"PATH": os.environ["PATH"], "HOME": str(project / "home")}
    return subprocess.run(  # noqa: S603 - bash and the repository script
        [bash, str(SCRIPT), *args],
        capture_output=True,
        check=False,
        cwd=project,
        env=environ | (shell_env or {}),
        encoding="utf-8",
    )


def fill(path: Path, name: str = "file", text: str = "data") -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / name).write_text(text)


def findings(
    project: Path, env: str = "", *, shell_env: dict[str, str] | None = None
) -> list[tuple[str, str, str]]:
    """The (level, release, problem) of each finding, with the exit status and summary checked."""
    (project / ".env").write_text(CLEAN + env)
    result = run(project, shell_env=shell_env)
    assert result.stderr == ""
    pattern = re.compile(r"^\[(ERROR|WARN)\] \[([^]]+)\] (.*)$", re.MULTILINE)
    found = [(str(m[1]), str(m[2]), str(m[3])) for m in pattern.finditer(result.stdout)]
    errors = sum(level == "ERROR" for level, _, _ in found)
    warnings = len(found) - errors
    assert result.returncode == (1 if errors else 0)
    summary = f"Summary: {errors} error(s), {warnings} warning(s)"
    assert result.stdout.splitlines()[-1].startswith(summary)
    assert ("ready to deploy" in result.stdout) == (errors == 0)
    return found


def one(project: Path, env: str = "", *, shell_env: dict[str, str] | None = None) -> str:
    """The only finding, as ``LEVEL RELEASE problem``."""
    [found] = findings(project, env, shell_env=shell_env)
    return " ".join(found)


def test_a_clean_deployment_is_ready(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(CLEAN + "DEFAULT_BACKEND=qubex\n")
    fill(tmp_path / "data/plugins/qubex")

    result = run(tmp_path)

    assert (result.returncode, result.stdout, result.stderr) == (0, READY + "\n", "")


@pytest.mark.parametrize("example", [".env.example", "deploy/.env.example"])
def test_the_current_example_has_no_outdated_setting(tmp_path: Path, example: str) -> None:
    fill(tmp_path / "data/plugins/qubex")
    shutil.copy(ROOT / example, tmp_path / ".env")

    result = run(tmp_path)

    assert result.stdout == READY + "\n"


@pytest.mark.parametrize("kind", ["missing", "directory"])
def test_a_missing_env_file_is_the_only_finding(tmp_path: Path, kind: str) -> None:
    if kind == "directory":
        (tmp_path / ".env").mkdir()

    result = run(tmp_path)

    assert result.returncode == 1
    assert result.stdout.startswith("[ERROR] [general] .env is not a file")
    assert result.stdout.endswith("Summary: 1 error(s), 0 warning(s).\n")


@non_root
def test_an_unreadable_env_file_is_an_error(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(CLEAN)
    (tmp_path / ".env").chmod(0)

    result = run(tmp_path)

    assert result.returncode == 1
    assert "[ERROR] [general] .env cannot be read" in result.stdout


@pytest.mark.parametrize(
    "line", ["", "MONGO_VERSION=", 'MONGO_VERSION=""', "# MONGO_VERSION=8.0", "MONGO_VERSION= # x"]
)
def test_mongo_version_is_required(tmp_path: Path, line: str) -> None:
    (tmp_path / ".env").write_text(f"ENV=dev\n{line}\n")

    result = run(tmp_path)

    assert result.returncode == 1
    assert "[ERROR] [general] MONGO_VERSION is not set" in result.stdout
    assert "9.0.8 is only for a new installation" in result.stdout


def test_the_shell_wins_over_the_env_file(tmp_path: Path) -> None:
    assert (
        findings(
            tmp_path, "DEFAULT_BACKEND=fake\n", shell_env={"DEFAULT_BACKEND": "qubex_emulator"}
        )
        == []
    )
    # An empty value in the shell hides the env file too, as in Compose.
    assert one(tmp_path, shell_env={"MONGO_VERSION": ""}).startswith("ERROR general MONGO_VERSION")


@pytest.mark.parametrize(
    "line",
    [
        "DEFAULT_BACKEND=fake",
        'DEFAULT_BACKEND="fake"  # simulator',
        "DEFAULT_BACKEND='fake'",
        "export DEFAULT_BACKEND = fake # simulator",
        "DEFAULT_BACKEND: fake",
        "DEFAULT_BACKEND=fake\r",
    ],
)
def test_the_fake_backend_is_refused(tmp_path: Path, line: str) -> None:
    (tmp_path / ".env").write_bytes(f"\ufeff{CLEAN}{line}\n".encode())

    result = run(tmp_path)

    assert result.returncode == 1
    assert "[ERROR] [v1.12] DEFAULT_BACKEND=fake (.env line 4)" in result.stdout
    assert "DEFAULT_BACKEND=qubex_emulator" in result.stdout
    assert "Keep ENV unchanged" in result.stdout


@pytest.mark.parametrize(
    "note",
    [
        'NOTE="first\nDEFAULT_BACKEND=fake\nlast"\n',
        'NOTE="first\nsecond \\"inner\\"\nDEFAULT_BACKEND=fake\nlast"\n',
        'NOTE="first \\"\nDEFAULT_BACKEND=fake\nlast"\n',
        "NOTE='first\nsecond \"inner\"\nDEFAULT_BACKEND=fake\nlast'\n",
        "NOTE='it\\'s\nDEFAULT_BACKEND=fake\nlast'\n",
        "NOTE='first\nit\\'s\nDEFAULT_BACKEND=fake\nlast'\n",
    ],
)
def test_a_line_inside_a_quoted_value_is_not_an_assignment(tmp_path: Path, note: str) -> None:
    assert findings(tmp_path, note) == []
    # Parsing resumes after the closing quote.
    assert one(tmp_path, note + "UI_PORT=80\n").startswith("WARN v1.13 UI_PORT")


@pytest.mark.parametrize(
    "note", ['NOTE="first\nends in a backslash \\\\"\n', "NOTE='first\nends in a backslash \\\\'\n"]
)
def test_a_backslash_does_not_always_keep_a_value_open(tmp_path: Path, note: str) -> None:
    assert one(tmp_path, note + "DEFAULT_BACKEND=fake\n").startswith("ERROR v1.12 DEFAULT_BACKEND")


@pytest.mark.parametrize("quote", ['"', "'"])
def test_a_quote_that_never_closes_is_an_error(tmp_path: Path, quote: str) -> None:
    message = one(tmp_path, f"NOTE={quote}first\nDEFAULT_BACKEND=fake\n")

    assert message.startswith("ERROR general .env line 4: the quoted value of NOTE never closes")


@pytest.mark.parametrize("value", ["${MISSING}", '"$MISSING"', "${MISSING:-}", "8.0.${PATCH}"])
def test_mongo_version_may_not_refer_to_another_variable(tmp_path: Path, value: str) -> None:
    message = one(tmp_path, f"MONGO_VERSION={value}\n")

    assert message.startswith("ERROR general MONGO_VERSION (.env line 4) refers to another")


@pytest.mark.parametrize("name", ["CALIB_TASKS_PATH", "CALIBTASKS_PATH"])
@pytest.mark.parametrize(
    "value",
    [
        "./src/qdash/workflow/calibtasks",
        '"src/qdash/workflow/calibtasks/"',
        "{project}/src/qdash/workflow/caltasks",
        "./missing",
        "./empty",
        "./file",
    ],
)
def test_an_unusable_task_directory_is_an_error(tmp_path: Path, name: str, value: str) -> None:
    fill(tmp_path / "src/qdash/workflow/calibtasks/qubex")
    fill(tmp_path / "src/qdash/workflow/caltasks/qubex")
    (tmp_path / "empty").mkdir()
    (tmp_path / "file").touch()

    message = one(tmp_path, f"{name}={value.format(project=tmp_path)}\n")

    assert message.startswith(f"ERROR v1.12 {name} (.env line 4)")


def test_a_custom_task_directory_is_accepted(tmp_path: Path) -> None:
    fill(tmp_path / "my tasks/qubex")
    fill(tmp_path / "home/tasks", "task_catalog.json")

    assert findings(tmp_path, 'CALIB_TASKS_PATH="./my tasks"\n') == []
    assert findings(tmp_path, "CALIB_TASKS_PATH=~/tasks\n") == []
    assert findings(tmp_path, "CALIB_TASKS_PATH=${HOME}/tasks\n") == []
    assert one(tmp_path, "CALIBTASKS_PATH=~/tasks\n").startswith("WARN v1.12 CALIBTASKS_PATH")


def test_a_value_with_another_variable_is_left_to_the_operator(tmp_path: Path) -> None:
    message = one(tmp_path, "CALIB_TASKS_PATH=${TASKS}/custom\n")

    assert message.startswith("WARN general CALIB_TASKS_PATH (.env line 4) refers to another")


@pytest.mark.parametrize(
    ("directory", "env", "label"),
    [
        ("config", "", "./config"),
        ("config.d", "", "./config.d"),
        ("site", "QDASH_CONFIG_OVERRIDE_DIR=./site\n", "$QDASH_CONFIG_OVERRIDE_DIR"),
        ("other/config.d", "QDASH_HOME=./other\n", "$QDASH_HOME/config.d"),
    ],
)
def test_backend_yaml_needs_its_new_name(
    tmp_path: Path, directory: str, env: str, label: str
) -> None:
    fill(tmp_path / directory / "app", "backend.yaml")

    message = one(tmp_path, env)
    assert message.startswith(f"ERROR v1.12 {label}/app/backend.yaml is no longer loaded")

    fill(tmp_path / directory / "app", "plugins.yaml")
    message = one(tmp_path, env)
    assert message.startswith(f"WARN v1.12 {label}/app/backend.yaml is ignored")


LEGACY = [
    ("mongo_data/data/db", "data/mongo/db", "MONGO_DATA_PATH"),
    ("mongo_data", "data/mongo/db", "MONGO_DATA_PATH"),
    ("postgres_data", "data/postgres", "POSTGRES_DATA_PATH"),
    ("calib_data", "data/calib", "CALIB_DATA_PATH"),
    ("config.local", "config.d", "QDASH_CONFIG_OVERRIDE_DIR"),
    ("config/qubex-config", "data/plugins/qubex", "QUBEX_CONFIG_PATH"),
    ("qubex-config", "data/plugins/qubex", "QUBEX_CONFIG_PATH"),
]


@pytest.mark.parametrize(("legacy", "target", "variable"), LEGACY)
@pytest.mark.parametrize("home", ["", "QDASH_HOME=\n", "QDASH_HOME=.\n", "QDASH_HOME={project}/\n"])
def test_an_unmigrated_directory_is_an_error(
    tmp_path: Path, legacy: str, target: str, variable: str, home: str
) -> None:
    fill(tmp_path / legacy)
    (tmp_path / target).mkdir(parents=True)
    (tmp_path / target / ".gitkeep").touch()
    env = home.format(project=tmp_path)

    message = one(tmp_path, env)

    assert message.startswith(f"ERROR v1.13 ./{legacy} still holds")
    assert f"./{target}" in message
    assert "migrate-layout.sh --dry-run" in run(tmp_path).stdout
    # The variable, even naming the earlier path, or a filled new default resolves it.
    assert findings(tmp_path, f"{env}{variable}=./{legacy}\n") == []
    fill(tmp_path / target)
    assert findings(tmp_path, env) == []


@pytest.mark.parametrize(("legacy", "target", "variable"), LEGACY)
def test_a_home_elsewhere_only_warns_about_an_earlier_directory(
    tmp_path: Path, legacy: str, target: str, variable: str
) -> None:
    project, home = tmp_path / "project", tmp_path / "home"
    fill(project / legacy)
    home.mkdir()

    message = one(project, f"QDASH_HOME={home}\n")

    assert message.startswith(f"WARN v1.13 ./{legacy} holds the earlier")
    assert variable in run(project).stdout
    fill(home / target)
    assert findings(project, f"QDASH_HOME={home}\n") == []


def test_placeholders_do_not_count_as_data(tmp_path: Path) -> None:
    fill(tmp_path / "calib_data", ".gitkeep")
    fill(tmp_path / "mongo_data/data/db", ".gitkeep")

    assert findings(tmp_path) == []


@non_root
def test_an_unreadable_database_directory_counts_as_data(tmp_path: Path) -> None:
    database = tmp_path / "postgres_data"
    database.mkdir()
    database.chmod(0)
    try:
        assert one(tmp_path).startswith("ERROR v1.13 ./postgres_data")
    finally:
        database.chmod(0o700)


def compose_home(tmp_path: Path, home: str) -> tuple[Path, Path, str, dict[str, str]]:
    """The project, the directory Compose roots its defaults at, and the settings selecting it."""
    project, site = tmp_path / "project", tmp_path / "site"
    project.mkdir()
    if home == "project":
        return project, project, "", {}
    if home == "env":
        return project, site, f"QDASH_HOME={site}\n", {}
    return project, site, "", {"QDASH_HOME": str(site)}


homes = pytest.mark.parametrize("home", ["project", "env", "shell"])


@homes
@pytest.mark.parametrize(
    "markers",
    [
        ["data/mongo/qdash-mongod.json"],
        ["config/mongo-credentials.json"],
        ["data/mongo/qdash-mongod.json", "config/mongo-credentials.json"],
    ],
    ids=["data-marker", "credentials", "both"],
)
@pytest.mark.parametrize("database", ["data/mongo/db", "data/mongo"])
def test_a_native_home_is_not_shared_with_compose(
    tmp_path: Path, home: str, markers: list[str], database: str
) -> None:
    project, root, env, shell_env = compose_home(tmp_path, home)
    # Files directly in data/mongo add no second finding.
    fill(root / database, "WiredTiger")
    for marker in markers:
        fill((root / marker).parent, Path(marker).name)

    message = one(project, env, shell_env=shell_env)

    subject = "The project directory is" if home == "project" else "QDASH_HOME"
    assert message.startswith(f"ERROR v1.13 {subject}")
    assert "qdash server start" in message
    assert markers[0] in message


@homes
@pytest.mark.parametrize("link", [False, True])
def test_a_compose_home_without_other_mongo_files_passes(
    tmp_path: Path, home: str, *, link: bool
) -> None:
    """Compose keeps MongoDB in data/mongo/db too, so that directory alone is no native home."""
    project, root, env, shell_env = compose_home(tmp_path, home)
    fill(root / "data/mongo", ".gitkeep")
    if link:
        (tmp_path / "disk").mkdir()
        (root / "data/mongo/db").symlink_to(tmp_path / "disk")
    assert findings(project, env, shell_env=shell_env) == []

    fill(root / "data/mongo/db", "WiredTiger")
    assert findings(project, env, shell_env=shell_env) == []


@homes
@pytest.mark.parametrize("empty_database", [False, True])
def test_mongo_files_beside_an_empty_database_are_an_error(
    tmp_path: Path, home: str, *, empty_database: bool
) -> None:
    project, root, env, shell_env = compose_home(tmp_path, home)
    fill(root / "data/mongo", "WiredTiger")
    if empty_database:
        (root / "data/mongo/db").mkdir()

    message = one(project, env, shell_env=shell_env)

    label = "./data/mongo" if home == "project" else "$QDASH_HOME/data/mongo"
    assert message.startswith(f"ERROR v1.13 {label} holds files directly")
    output = run(project, shell_env=shell_env).stdout
    assert f"move those files into {label}/db" in output
    assert "set MONGO_DATA_PATH" in output
    setting = f"MONGO_DATA_PATH={root}/data/mongo\n"
    assert findings(project, env + setting, shell_env=shell_env) == []
    fill(root / "data/mongo/db", "WiredTiger")
    assert findings(project, env, shell_env=shell_env) == []


@non_root
@homes
@pytest.mark.parametrize("locked", ["data/mongo", "data"])
@pytest.mark.parametrize("files", ["data/mongo", "data/mongo/db"])
def test_an_unreadable_mongo_directory_may_be_the_database(
    tmp_path: Path, home: str, locked: str, files: str
) -> None:
    project, root, env, shell_env = compose_home(tmp_path, home)
    fill(root / files, "WiredTiger")
    (root / locked).chmod(0)
    try:
        message = one(project, env, shell_env=shell_env)
        setting = "MONGO_DATA_PATH=/srv/mongo\n"
        assert findings(project, env + setting, shell_env=shell_env) == []
    finally:
        (root / locked).chmod(0o700)
    label = "./data/mongo" if home == "project" else "$QDASH_HOME/data/mongo"
    assert message.startswith(f"ERROR v1.13 {label} cannot be inspected")


@non_root
@pytest.mark.parametrize("target", ["{tmp}/disk/mongo", "../../disk/mongo", "mongo"])
def test_a_mongo_link_that_cannot_be_followed_is_an_error(tmp_path: Path, target: str) -> None:
    project = tmp_path / "project"
    (project / "data").mkdir(parents=True)
    fill(tmp_path / "disk/mongo", "WiredTiger")
    (project / "data/mongo").symlink_to(target.format(tmp=tmp_path))
    (tmp_path / "disk").chmod(0)
    try:
        assert one(project).startswith("ERROR v1.13 ./data/mongo cannot be inspected")
    finally:
        (tmp_path / "disk").chmod(0o700)


OUTDATED = {
    "CALTASKS_PATH": "v1.5",
    "OLLAMA_BASE_URL": "v1.10",
    "OLLAMA_API_KEY": "v1.10",
    "VLLM_BASE_URL": "v1.10",
    "VLLM_API_KEY": "v1.10",
    "MONGO_PORT": "v1.10",
    "MONGO_EXPRESS_PORT": "v1.10",
    "POSTGRES_PORT": "v1.10",
    "PREFECT_PORT": "v1.10",
    "DEPLOYMENT_SERVICE_PORT": "v1.10",
    "QDASH_COPILOT_PROFILE": "v1.11",
    "COPILOT_CONFIG_PATH": "v1.11",
    "SLACK_BOT_TOKEN": "v1.12",
    "SLACK_CHANNEL_ID": "v1.12",
    "SLACK_AGENT_CHANNEL_ID": "v1.12",
    "SLACK_WEBHOOK_URL": "v1.12",
    "SLACK_FORUM_CHANNEL_ID": "v1.12",
    "SLACK_FORUM_NOTIFICATION": "v1.12",
    "SLACK_AGENT_NOTIFICATION": "v1.12",
    "SLACK_APP_TOKEN": "v1.12",
    "NEXT_PUBLIC_DEFAULT_THEME": "v1.12",
    "NEXT_PUBLIC_API_URL": "v1.10",
    "NEXT_PUBLIC_PREFECT_URL": "v1.10",
    "NEXT_PUBLIC_COPILOT_ENABLED": "v1.10",
    "NEXT_ALLOWED_DEV_ORIGINS": "v1.12",
    "INTERNAL_API_URL": "v1.10",
    "AGENT_EXEC_SOCKET": "v1.12",
    "AGENT_EXEC_MEMORY_LIMIT": "v1.12",
    "AGENT_EXEC_CPU_LIMIT": "v1.12",
    "UI_PORT": "v1.13",
    "QDASH_CONFIG_OVERRIDE_PATH": "v1.13",
}


@pytest.mark.parametrize(("name", "release"), OUTDATED.items())
def test_an_outdated_variable_is_a_warning(tmp_path: Path, name: str, release: str) -> None:
    for message in (one(tmp_path, f"{name}=x\n"), one(tmp_path, shell_env={name: "x"})):
        assert message.startswith(f"WARN {release} ")
        assert name in message
    assert findings(tmp_path, f"{name}=\n") == []


def test_unused_variables_share_one_warning(tmp_path: Path) -> None:
    message = one(tmp_path, "MONGO_PORT=27017\nPOSTGRES_PORT=5432\nPREFECT_PORT=4200\n")

    assert "MONGO_PORT, POSTGRES_PORT, PREFECT_PORT" in message


def test_an_earlier_name_beside_its_replacement_is_to_be_removed(tmp_path: Path) -> None:
    assert "set too" in one(tmp_path, "UI_PORT=80\nQDASH_PORT=80\n")
    assert "Keep QDASH_PORT and remove UI_PORT" in run(tmp_path).stdout


def test_config_path_points_to_the_qubex_variable(tmp_path: Path) -> None:
    fill(tmp_path / "config/qubex-config")

    message = one(tmp_path, "CONFIG_PATH=./config/qubex-config\n")
    assert message.startswith("WARN v1.13 CONFIG_PATH (.env line 4) is the earlier name of QUBEX")
    assert "./data/plugins/qubex" in run(tmp_path).stdout

    message = one(tmp_path, "CONFIG_PATH=./x\nQUBEX_CONFIG_PATH=./config/qubex-config\n")
    assert "is set too and wins" in message


def test_a_qubex_path_without_the_chip_configuration_is_a_warning(tmp_path: Path) -> None:
    env = "DEFAULT_BACKEND=qubex\nQUBEX_CONFIG_PATH=./data/plugins/qubex\n"

    assert one(tmp_path, env).startswith("WARN v1.13 QUBEX_CONFIG_PATH (.env line 5) names")
    fill(tmp_path / "config/qubex-config")
    findings(tmp_path, env)
    assert "The tree is still in ./config/qubex-config" in run(tmp_path).stdout
    # Only the hardware backend needs it.
    assert findings(tmp_path, env + "DEFAULT_BACKEND=qubex_emulator\n") == []


@pytest.mark.parametrize("backend", ["DEFAULT_BACKEND=qubex\n", "DEFAULT_BACKEND=\n"])
def test_the_default_qubex_path_needs_the_chip_configuration(tmp_path: Path, backend: str) -> None:
    home = tmp_path / "elsewhere"

    assert one(tmp_path, backend).startswith("WARN v1.13 ./data/plugins/qubex, the default of")
    message = one(tmp_path, f"{backend}QDASH_HOME={home}\n")
    assert message.startswith("WARN v1.13 $QDASH_HOME/data/plugins/qubex, the default of")

    fill(home / "data/plugins/qubex")
    assert findings(tmp_path, f"{backend}QDASH_HOME={home}\n") == []
    fill(tmp_path / "data/plugins/qubex")
    assert findings(tmp_path, backend) == []


@pytest.mark.parametrize("legacy", ["config/qubex-config", "qubex-config"])
def test_an_unmigrated_qubex_tree_is_reported_once(tmp_path: Path, legacy: str) -> None:
    fill(tmp_path / legacy)

    assert one(tmp_path, "DEFAULT_BACKEND=qubex\n").startswith(f"ERROR v1.13 ./{legacy}")


def test_an_unset_backend_is_the_default_of_plugins_yaml(tmp_path: Path) -> None:
    env = "DEFAULT_BACKEND=\n"
    fill(tmp_path / "config/app", "plugins.yaml", "default_backend: qubex\n")
    assert one(tmp_path, env).startswith("WARN v1.13 ./data/plugins/qubex")

    fill(tmp_path / "config.d/app", "plugins.yaml", "plugins: {}\n")
    assert one(tmp_path, env).startswith("WARN v1.13 ./data/plugins/qubex")

    fill(tmp_path / "config.d/app", "plugins.yaml", 'default_backend: "qm" # site\n')
    assert findings(tmp_path, env) == []


@pytest.mark.parametrize(
    "env",
    [
        "",
        "CONFIG_PATH=./config/qubex-config\n",
        "QUBEX_CONFIG_PATH=./data/plugins/qubex\n",
    ],
)
def test_migration_advice_separates_the_preview_and_names_its_env_file(
    tmp_path: Path, env: str
) -> None:
    fill(tmp_path / "config/qubex-config")
    text = f"{CLEAN}DEFAULT_BACKEND=qubex\n{env}"
    for name in (".env", "site.env"):
        (tmp_path / name).write_text(text)
    only = "migrate-layout.sh reads and updates only .env"

    default = run(tmp_path).stdout
    [advice] = [line for line in default.splitlines() if "--dry-run" in line]
    assert re.search(r"--dry-run (to preview|previews) .*--execute (to make|makes) it", advice)
    assert only not in default
    assert only not in run(tmp_path, "--env-file", "./.env").stdout
    assert only in run(tmp_path, "--env-file", "site.env").stdout
    assert only in run(tmp_path, shell_env={"COMPOSE_ENV_FILES": ".env,site.env"}).stdout
    assert "update site.env" not in run(tmp_path, "--env-file", "site.env").stdout


@pytest.mark.parametrize("value", ["http://localhost:${UI_PORT}", '"http://localhost:$UI_PORT"'])
def test_client_url_may_not_refer_to_the_earlier_port(tmp_path: Path, value: str) -> None:
    assert one(tmp_path, f"CLIENT_URL={value}\n").startswith("WARN v1.13 CLIENT_URL")
    assert findings(tmp_path, "CLIENT_URL=http://localhost:${UI_PORTAL}\n") == []


ISSUER = "https://example-team.cloudflareaccess.com"
WEB_AUD = "0a" * 32
MCP_AUD = "1b" * 32
CLOUDFLARE = {
    "QDASH_CF_ISSUER": ISSUER,
    "QDASH_CF_WEB_AUD": WEB_AUD,
    "QDASH_CF_MCP_AUD": MCP_AUD,
    "CLIENT_URL": "https://qdash.example.com",
}


def cloudflare(project: Path, source: str = "env", **changes: str) -> list[str]:
    """The problems of ``CLOUDFLARE`` with ``changes``, none of which prints a value."""
    settings = CLOUDFLARE | changes
    env = "".join(f"{name}={value}\n" for name, value in settings.items())
    if source == "shell":
        # The shell wins over valid settings in the env file.
        valid = "".join(f"{name}={value}\n" for name, value in CLOUDFLARE.items())
        found = findings(project, valid, shell_env=settings)
        output = run(project, shell_env=settings).stdout
    else:
        found = findings(project, env)
        output = run(project).stdout
    assert {(level, release) for level, release, _ in found} <= {("WARN", "v1.13")}
    for value in settings.values():
        # The advice itself shows https://qdash.example.com.
        assert not value or value == CLOUDFLARE["CLIENT_URL"] or value not in output
    return [problem for _, _, problem in found]


@pytest.mark.parametrize("source", ["env", "shell"])
@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"CLIENT_URL": "HTTPS://QDash.Example.com/"},
        {"QDASH_CF_ISSUER": f'"  {ISSUER} "', "QDASH_CF_WEB_AUD": f"' {WEB_AUD} '"},
        dict.fromkeys(["QDASH_CF_ISSUER", "QDASH_CF_WEB_AUD", "QDASH_CF_MCP_AUD"], ""),
        {
            "QDASH_CF_ISSUER": '"  "',
            "QDASH_CF_WEB_AUD": "",
            "QDASH_CF_MCP_AUD": "",
            "CLIENT_URL": "",
        },
    ],
)
def test_valid_or_unset_cloudflare_settings_pass(
    tmp_path: Path, source: str, changes: dict[str, str]
) -> None:
    if source == "shell":
        changes = {name: value.strip("\"'") for name, value in changes.items()}
    assert cloudflare(tmp_path, source, **changes) == []


@pytest.mark.parametrize("source", ["env", "shell"])
@pytest.mark.parametrize(
    "missing",
    [
        ["QDASH_CF_ISSUER"],
        ["QDASH_CF_WEB_AUD"],
        ["QDASH_CF_MCP_AUD"],
        ["QDASH_CF_ISSUER", "QDASH_CF_MCP_AUD"],
        ["QDASH_CF_WEB_AUD", "QDASH_CF_MCP_AUD"],
    ],
)
def test_partial_cloudflare_settings_name_what_is_missing(
    tmp_path: Path, source: str, missing: list[str]
) -> None:
    [problem] = cloudflare(tmp_path, source, **dict.fromkeys(missing, ""))
    assert f"is set without {', '.join(missing)}, so" in problem


@pytest.mark.parametrize("source", ["env", "shell"])
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("QDASH_CF_ISSUER", f"{ISSUER}/"),
        ("QDASH_CF_ISSUER", ISSUER.replace("https", "http")),
        ("QDASH_CF_ISSUER", ISSUER.replace("example", "Example")),
        ("QDASH_CF_ISSUER", "https://team.example.net"),
        ("QDASH_CF_ISSUER", "https://teamXcloudflareaccess.com"),
        ("QDASH_CF_WEB_AUD", CANARY),
        ("QDASH_CF_WEB_AUD", WEB_AUD[:-1]),
        ("QDASH_CF_MCP_AUD", MCP_AUD + "0"),
        ("QDASH_CF_MCP_AUD", MCP_AUD.upper()),
        ("CLIENT_URL", ""),
        ("CLIENT_URL", "http://qdash.example.com"),
        ("CLIENT_URL", "https://localhost"),
        ("CLIENT_URL", "https://lab.example.org:8443"),
        ("CLIENT_URL", "https://lab.example.org/qdash"),
    ],
)
def test_an_invalid_cloudflare_setting_is_a_warning(
    tmp_path: Path, source: str, name: str, value: str
) -> None:
    [problem] = cloudflare(tmp_path, source, **{name: value})
    assert problem.startswith(f"{name} ")
    assert "stays off" in problem


@pytest.mark.parametrize("source", ["env", "shell"])
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("QDASH_CF_ISSUER", f"{ISSUER}\n{CANARY}"),
        ("QDASH_CF_WEB_AUD", f"{WEB_AUD}\n{CANARY}"),
        ("QDASH_CF_WEB_AUD", f"\n{WEB_AUD}"),
        ("QDASH_CF_MCP_AUD", f"{MCP_AUD}\n\n{CANARY}\n"),
        ("CLIENT_URL", f"https://qdash.example.com\n{CANARY}"),
        ("CLIENT_URL", f"\n{CANARY}"),
    ],
)
@pytest.mark.parametrize("quote", ['"', "'"])
def test_a_cloudflare_setting_on_several_lines_is_a_warning(
    tmp_path: Path, source: str, name: str, value: str, quote: str
) -> None:
    settings = CLOUDFLARE | {name: value}
    env = "".join(f"{key}={quote}{text}{quote} # x\n" for key, text in settings.items())
    shell_env = settings if source == "shell" else None

    message = one(tmp_path, "" if source == "shell" else env, shell_env=shell_env)

    assert message.startswith(f"WARN v1.13 {name} (")
    assert "spans several lines" in message
    output = run(tmp_path, shell_env=shell_env).stdout
    assert "on a single line" in output
    assert not [text for text in (CANARY, ISSUER, WEB_AUD, MCP_AUD) if text in output]


def test_a_blank_cloudflare_setting_on_several_lines_is_unset(tmp_path: Path) -> None:
    assert findings(tmp_path, 'QDASH_CF_WEB_AUD="\n \n"\n') == []


def test_the_cloudflare_audiences_must_differ(tmp_path: Path) -> None:
    [problem] = cloudflare(tmp_path, QDASH_CF_MCP_AUD=f'" {WEB_AUD}"')
    assert problem.startswith("QDASH_CF_WEB_AUD and QDASH_CF_MCP_AUD are the same")


def test_every_cloudflare_problem_is_reported(tmp_path: Path) -> None:
    problems = cloudflare(
        tmp_path,
        QDASH_CF_ISSUER="",
        QDASH_CF_WEB_AUD=CANARY,
        QDASH_CF_MCP_AUD=CANARY,
        CLIENT_URL="",
    )
    assert [problem.split(" (")[0].split(" is ")[0].split(" are ")[0] for problem in problems] == [
        "QDASH_CF_WEB_AUD",
        "QDASH_CF_MCP_AUD",
        "QDASH_CF_WEB_AUD, QDASH_CF_MCP_AUD",
        "QDASH_CF_WEB_AUD and QDASH_CF_MCP_AUD",
        "CLIENT_URL",
    ]


def test_a_cloudflare_reference_is_set_but_left_to_the_operator(tmp_path: Path) -> None:
    env = "".join(f"{name}={value}\n" for name, value in CLOUDFLARE.items())
    message = one(tmp_path, env + "QDASH_CF_ISSUER=https://${TEAM}.cloudflareaccess.com\n")
    assert message.startswith("WARN general QDASH_CF_ISSUER (.env line 8) refers to another")


@pytest.mark.parametrize(
    ("env", "warns"),
    [
        ("COMPOSE_FILE=compose.yaml\n", True),
        ("COMPOSE_FILE=./compose.yaml:compose.override.yaml\n", True),
        ("COMPOSE_PATH_SEPARATOR=;\nCOMPOSE_FILE=compose.yaml;x.yaml\n", True),
        ("COMPOSE_FILE=compose.yaml:deploy/compose.build.yaml\n", False),
        ("COMPOSE_FILE=./compose.yaml:./deploy/compose.build.yaml:x.yaml\n", False),
        ("COMPOSE_FILE=deploy/compose.yaml\n", False),
    ],
)
def test_compose_file_needs_the_source_build(tmp_path: Path, env: str, warns: bool) -> None:
    assert findings(tmp_path, env) == []

    fill(tmp_path / "deploy", "compose.build.yaml")
    if warns:
        assert one(tmp_path, env).startswith("WARN v1.13 COMPOSE_FILE")
    else:
        assert findings(tmp_path, env) == []


OVERRIDE = """\
# ui: a comment, python start_worker.py
services:
  "ui":
    ports: ["80:80"]
  deployment-service:
  calibration-migration:
  mongo-express: # admin
  agent-runtime-auth:
  agent-exec:
  api:
    build:
      dockerfile: ./src/qdash/api/Dockerfile
    command: ["gunicorn", "main:app", "--workers", "8"]
  user-flow-worker:
    build:
      dockerfile: "src/qdash/workflow/Dockerfile"
    command:
      - python
      - start_worker.py
"""


@pytest.mark.parametrize("name", ["compose.override.yaml", "compose.override.yml"])
def test_an_outdated_compose_override_is_a_warning(tmp_path: Path, name: str) -> None:
    (tmp_path / name).write_text(OVERRIDE)

    found = findings(tmp_path)

    assert {level for level, _, _ in found} == {"WARN"}
    assert [(release, message.split(" ")[2]) for _, release, message in found] == [
        *[("v1.12", str(line)) for line in (3, 5, 6, 7, 8, 9)],
        *[("v1.13", str(line)) for line in (12, 13, 16, 19)],
    ]
    assert all(message.startswith(f"{name} line ") for _, _, message in found)


def test_a_current_compose_override_is_accepted(tmp_path: Path) -> None:
    (tmp_path / "compose.override.yaml").write_text(
        """\
services:
  api:
    build: {dockerfile: ./Dockerfile, target: api}
    depends_on:
      ui:
        condition: service_started
    command: uvicorn src.qdash.api.main:app
volumes:
  agent-runtime-auth:
    external: true
"""
    )

    assert findings(tmp_path) == []


def test_a_workflow_override_names_the_qubex_plugin_file(tmp_path: Path) -> None:
    fill(tmp_path / "config.d/app", "workflow.yaml")

    assert one(tmp_path).startswith("WARN v1.13 ./config.d/app/workflow.yaml")
    assert "config.d/plugins/qubex.yaml" in run(tmp_path).stdout


def test_an_override_waiting_for_the_migration_is_checked_too(tmp_path: Path) -> None:
    fill(tmp_path / "config.local/app", "workflow.yaml")

    messages = [message for _, _, message in findings(tmp_path)]

    assert any("./config.local/app/workflow.yaml" in message for message in messages)


def test_local_edits_of_tracked_configuration_are_a_warning(tmp_path: Path) -> None:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    fill(tmp_path / "config/app", "workflow.yaml")
    fill(tmp_path / "config/app", "settings.yaml")
    environ = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.com"]
    for command in (
        ["init", "-q"],
        ["add", "config"],
        [*identity, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "x"],
    ):
        subprocess.run([git, *command], cwd=tmp_path, env=environ, check=True)  # noqa: S603

    assert findings(tmp_path) == []
    fill(tmp_path / "config/app", "workflow.yaml", CANARY)
    index = (tmp_path / ".git/index").read_bytes()

    message = one(tmp_path)
    assert message.startswith("WARN v1.13 Tracked configuration files have local edits")
    assert "config/app/workflow.yaml" in message
    assert "settings.yaml" not in message
    assert (tmp_path / ".git/index").read_bytes() == index


@pytest.mark.parametrize("source", ["env", "shell"])
def test_values_are_never_printed(tmp_path: Path, source: str) -> None:
    names = [
        *OUTDATED,
        "CONFIG_PATH",
        "OPENAI_API_KEY",
        "QDASH_ADMIN_PASSWORD",
        "MONGO_INITDB_ROOT_PASSWORD",
        "QDASH_SLACK_BOT_TOKEN",
        "GITHUB_TOKEN",
        # Credentials pasted into the wrong variable.
        "CALIB_TASKS_PATH",
        "QUBEX_CONFIG_PATH",
        "QDASH_CONFIG_OVERRIDE_DIR",
        "QDASH_HOME",
        "COMPOSE_FILE",
        "CLIENT_URL",
        "QDASH_CF_ISSUER",
        "QDASH_CF_WEB_AUD",
        "QDASH_CF_MCP_AUD",
    ]
    fill(tmp_path / "calib_data")
    fill(tmp_path / "deploy", "compose.build.yaml")
    fill(tmp_path / CANARY / "app", "backend.yaml")
    fill(tmp_path / CANARY / "app", "workflow.yaml")
    (tmp_path / "compose.override.yaml").write_text(
        f"services:\n  api:\n    command: gunicorn main:app --key {CANARY}\n"
    )
    values = dict.fromkeys(names, CANARY)
    lines = "".join(f"{name}={value}\n" for name, value in values.items())
    unclosed = f"BROKEN {CANARY}\nPRIVATE_KEY='{CANARY}\n{CANARY}\n"
    (tmp_path / ".env").write_text(CLEAN + (lines if source == "env" else "") + unclosed)

    result = run(tmp_path, shell_env=values if source == "shell" else None)

    assert result.returncode == 1
    assert "SLACK_BOT_TOKEN" in result.stdout
    assert CANARY not in result.stdout + result.stderr


@pytest.mark.parametrize("options", ["xtrace", "verbose:xtrace"])
def test_inherited_tracing_prints_no_value(tmp_path: Path, options: str) -> None:
    (tmp_path / ".env").write_text(f"{CLEAN}OPENAI_API_KEY={CANARY}\nSLACK_BOT_TOKEN={CANARY}\n")

    result = run(tmp_path, shell_env={"SHELLOPTS": options, "GITHUB_TOKEN": CANARY})

    assert result.returncode == 0
    assert "SLACK_BOT_TOKEN" in result.stdout
    assert CANARY not in result.stdout + result.stderr
    assert "env_values" not in result.stderr


def test_an_escaped_single_quote_does_not_expose_the_value(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        f"MONGO_VERSION=8\nDEFAULT_BACKEND=qubex_emulator\nNOTE='it\\'s\n{CANARY}=\"\nend'\n"
    )

    result = run(tmp_path)

    assert (result.returncode, result.stdout, result.stderr) == (0, READY + "\n", "")


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(None, id="missing"),
        pytest.param(f"{CLEAN}DEFAULT_BACKEND=fake\nUI_PORT=80\n", id="outdated"),
        pytest.param(f'{CLEAN}NOTE="open\n', id="unclosed"),
        pytest.param("ENV=dev\n", id="no-version"),
    ],
)
def test_compose_env_files_is_never_printed(tmp_path: Path, content: str | None) -> None:
    # The legacy directories make the advice name the file to edit.
    fill(tmp_path / "calib_data")
    fill(tmp_path / "config/qubex-config")
    if content is not None:
        (tmp_path / CANARY).write_text(content)

    result = run(tmp_path, shell_env={"COMPOSE_ENV_FILES": CANARY})

    assert result.returncode == 1
    assert "COMPOSE_ENV_FILES" in result.stdout
    assert CANARY not in result.stdout + result.stderr


@non_root
def test_an_unreadable_compose_env_file_is_not_named(tmp_path: Path) -> None:
    (tmp_path / CANARY).write_text(CLEAN)
    (tmp_path / CANARY).chmod(0)

    result = run(tmp_path, shell_env={"COMPOSE_ENV_FILES": CANARY})

    assert result.returncode == 1
    assert "COMPOSE_ENV_FILES entry 1 cannot be read" in result.stdout
    assert CANARY not in result.stdout + result.stderr


def test_compose_env_files_replaces_the_env_file(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(CLEAN)
    (tmp_path / "site.env").write_text(f"{CLEAN}DEFAULT_BACKEND=fake\n")

    result = run(tmp_path, shell_env={"COMPOSE_ENV_FILES": "site.env"})
    assert result.returncode == 1
    assert "DEFAULT_BACKEND=fake (COMPOSE_ENV_FILES entry 1 line 4)" in result.stdout

    # .env may be broken or absent when Compose does not read it, and an explicit option wins.
    (tmp_path / ".env").unlink()
    (tmp_path / "clean.env").write_text(CLEAN)
    assert run(tmp_path, shell_env={"COMPOSE_ENV_FILES": "clean.env"}).stdout == READY + "\n"
    result = run(tmp_path, "--env-file", "clean.env", shell_env={"COMPOSE_ENV_FILES": "site.env"})
    assert result.stdout == READY + "\n"


def test_a_later_compose_env_file_wins(tmp_path: Path) -> None:
    (tmp_path / "a.env").write_text("DEFAULT_BACKEND=fake\nUI_PORT=80\n")
    (tmp_path / "b.env").write_text(CLEAN)

    result = run(tmp_path, shell_env={"COMPOSE_ENV_FILES": "a.env,,b.env"})
    assert result.returncode == 0
    assert "UI_PORT (COMPOSE_ENV_FILES entry 1 line 2)" in result.stdout

    result = run(tmp_path, shell_env={"COMPOSE_ENV_FILES": "b.env,a.env"})
    assert result.returncode == 1
    assert "DEFAULT_BACKEND=fake (COMPOSE_ENV_FILES entry 2 line 1)" in result.stdout

    shell_env = {"COMPOSE_ENV_FILES": "b.env,a.env", "DEFAULT_BACKEND": "qubex_emulator"}
    assert run(tmp_path, shell_env=shell_env).returncode == 0


@pytest.mark.parametrize("files", ["missing.env", ".env,missing.env", ".env, .env"])
def test_a_missing_compose_env_file_is_an_error(tmp_path: Path, files: str) -> None:
    (tmp_path / ".env").write_text(CLEAN)

    result = run(tmp_path, shell_env={"COMPOSE_ENV_FILES": files})

    assert result.returncode == 1
    assert "is not a file" in result.stdout
    assert "COMPOSE_ENV_FILES" in result.stdout


@pytest.mark.parametrize("value", ["1", "t", "T", "true", "TRUE", "True"])
def test_a_disabled_env_file_is_not_read(tmp_path: Path, value: str) -> None:
    (tmp_path / ".env").write_text(f"{CLEAN}DEFAULT_BACKEND=fake\n")
    shell_env = {"COMPOSE_DISABLE_ENV_FILE": value, "DEFAULT_BACKEND": "qubex_emulator"}

    result = run(tmp_path, shell_env=shell_env)
    assert result.returncode == 1
    assert "[ERROR] [general] MONGO_VERSION is not set" in result.stdout
    assert "in the shell environment" in result.stdout

    (tmp_path / ".env").unlink()
    shell_env["MONGO_VERSION"] = "8.0.4"
    assert run(tmp_path, shell_env=shell_env).stdout == READY + "\n"


def test_only_the_default_env_file_can_be_disabled(tmp_path: Path) -> None:
    (tmp_path / "site.env").write_text(f"{CLEAN}DEFAULT_BACKEND=fake\n")
    disabled = {"COMPOSE_DISABLE_ENV_FILE": "1"}

    for result in (
        run(tmp_path, "--env-file", "site.env", shell_env=disabled),
        run(tmp_path, shell_env=disabled | {"COMPOSE_ENV_FILES": "site.env"}),
    ):
        assert re.search(r"=fake \((site\.env|COMPOSE_ENV_FILES entry 1) line 4\)", result.stdout)


@pytest.mark.parametrize("value", ["", "0", "false"])
def test_a_false_value_keeps_the_env_file(tmp_path: Path, value: str) -> None:
    message = one(tmp_path, "UI_PORT=80\n", shell_env={"COMPOSE_DISABLE_ENV_FILE": value})

    assert message.startswith("WARN v1.13 UI_PORT")


@pytest.mark.parametrize("value", ["yes", "on"])
def test_a_value_compose_rejects_is_an_error(tmp_path: Path, value: str) -> None:
    message = one(tmp_path, shell_env={"COMPOSE_DISABLE_ENV_FILE": value})

    assert message.startswith("ERROR general COMPOSE_DISABLE_ENV_FILE is not a boolean")


@pytest.mark.parametrize("form", ["separate", "joined"])
def test_env_file_selects_another_file(tmp_path: Path, form: str) -> None:
    (tmp_path / ".env").write_text("DEFAULT_BACKEND=fake\n")
    (tmp_path / "site env").write_text(CLEAN + "UI_PORT=80\n")
    args = ["--env-file", "site env"] if form == "separate" else ["--env-file=site env"]

    result = run(tmp_path, *args)

    assert result.returncode == 0
    assert "UI_PORT (site env line 4)" in result.stdout


@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_help(tmp_path: Path, flag: str) -> None:
    result = run(tmp_path, flag)

    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout.startswith("Usage: check-upgrade.sh")
    assert ".env.example" in result.stdout


def test_the_mise_task_forwards_its_arguments(tmp_path: Path) -> None:
    bash = shutil.which("bash")
    assert bash is not None
    command = f'{MISE_TASKS["check-upgrade"]["run"]} "$@"'

    result = subprocess.run(  # noqa: S603 - bash and the repository script
        [bash, "-c", command, "bash", "--help"],
        capture_output=True,
        check=False,
        cwd=ROOT,
        encoding="utf-8",
    )

    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout == run(tmp_path, "--help").stdout


@pytest.mark.parametrize(
    "args", [["--execute"], ["--env-file"], ["--env-file="], ["--dry-run"], ["extra"]]
)
def test_an_invalid_option_is_refused(tmp_path: Path, args: list[str]) -> None:
    (tmp_path / ".env").write_text(CLEAN)

    result = run(tmp_path, *args)

    assert (result.returncode, result.stdout) == (1, "")
    assert "Usage: check-upgrade.sh" in result.stderr


def test_nothing_is_changed(tmp_path: Path) -> None:
    for legacy, _, _ in LEGACY:
        fill(tmp_path / legacy)
    fill(tmp_path / "config/app", "backend.yaml")
    (tmp_path / "compose.override.yaml").write_text(OVERRIDE)
    (tmp_path / ".env").write_text("DEFAULT_BACKEND=fake\nUI_PORT=80\n")

    def snapshot() -> dict[str, tuple[int, int, bytes]]:
        return {
            str(path): (
                path.stat().st_mtime_ns,
                path.stat().st_mode,
                path.read_bytes() if path.is_file() else b"",
            )
            for path in [tmp_path, *tmp_path.rglob("*")]
        }

    before = snapshot()

    assert run(tmp_path).returncode == 1
    assert snapshot() == before


RENAMED = {
    "UI_PORT": "QDASH_PORT",
    "CONFIG_PATH": "QUBEX_CONFIG_PATH",
    "QDASH_CONFIG_OVERRIDE_PATH": "QDASH_CONFIG_OVERRIDE_DIR",
    "NEXT_PUBLIC_DEFAULT_THEME": "DEFAULT_THEME",
    "AGENT_EXEC_SOCKET": "AGENT_SANDBOX_SOCKET",
    "AGENT_EXEC_MEMORY_LIMIT": "AGENT_SANDBOX_MEMORY_LIMIT",
    "AGENT_EXEC_CPU_LIMIT": "AGENT_SANDBOX_CPU_LIMIT",
    "QDASH_COPILOT_PROFILE": "QDASH_AGENT_PROFILE",
    "COPILOT_CONFIG_PATH": "AGENT_CONFIG_PATH",
}
MANUAL = [
    "CALTASKS_PATH",
    "OLLAMA_BASE_URL",
    "OLLAMA_API_KEY",
    "VLLM_BASE_URL",
    "VLLM_API_KEY",
    "SLACK_BOT_TOKEN",
    "SLACK_CHANNEL_ID",
    "SLACK_AGENT_CHANNEL_ID",
    "SLACK_WEBHOOK_URL",
]
REMOVED = [name for name in OUTDATED if name not in RENAMED and name not in MANUAL]


def fix(
    project: Path, env: str | bytes, *args: str, shell_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run --fix on ``CLEAN`` plus ``env``; whatever it does, it leaves no temporary file."""
    content = env if isinstance(env, bytes) else (CLEAN + env).encode()
    (project / ".env").write_bytes(content)
    result = run(project, "--fix", *args, shell_env=shell_env)
    assert not list(project.glob(".env.bak.tmp.*"))
    return result


def fixed(project: Path, env: str, *, shell_env: dict[str, str] | None = None) -> str:
    """What --fix makes of ``env``."""
    result = fix(project, env, shell_env=shell_env)
    assert result.stderr == ""
    content = (project / ".env").read_bytes().decode()
    assert content.startswith(CLEAN)
    return content.removeprefix(CLEAN)


def refused(project: Path, env: str | bytes, *args: str, **shell_env: str) -> str:
    """The message of a --fix that refuses and leaves the env file alone, in either mode."""
    for mode in (["--dry-run"], []):
        result = fix(project, env, *mode, *args, shell_env=shell_env)
        assert (result.returncode, result.stdout) == (1, "")
        assert (project / ".env").read_bytes() == (
            env if isinstance(env, bytes) else (CLEAN + env).encode()
        )
        assert not list(project.glob("*.bak*")) + list(project.glob(".env.bak*"))
        assert CANARY not in result.stderr
    return result.stderr


@pytest.mark.parametrize(("old", "new"), RENAMED.items())
def test_fix_renames_a_variable_in_place(tmp_path: Path, old: str, new: str) -> None:
    env = (
        f"# {old} is the port\n"
        f"  export {old} = '{CANARY} $x' # {old}, keep\r\n"
        f'{old}="{CANARY}#1"  # last one wins\n'
        f"{old}={CANARY} # no newline"
    )

    result = fix(tmp_path, env)

    assert (result.returncode, result.stderr) == (0, "")
    lines = env.splitlines(keepends=True)
    lines[1:] = [line.replace(old, new, 1) for line in lines[1:]]
    assert (tmp_path / ".env").read_bytes() == (CLEAN + "".join(lines)).encode()
    assert (tmp_path / ".env.bak").read_bytes() == (CLEAN + env).encode()
    assert "Fixed .env (backup: .env.bak):" in result.stdout
    assert f"line 5: rename {old} to {new}" in result.stdout
    assert result.stdout.endswith("ready to deploy.\n")
    assert f"{old} (" not in result.stdout.split("Remaining findings:")[1]
    assert CANARY not in result.stdout


@pytest.mark.parametrize("name", REMOVED)
def test_fix_removes_an_unused_variable(tmp_path: Path, name: str) -> None:
    result = fix(tmp_path, f"A=1\nexport {name}='{CANARY}' # x\nB=2\n{name}=y\n")

    assert (tmp_path / ".env").read_text() == CLEAN + "A=1\nB=2\n"
    assert f"line 5: remove {name}, which is no longer read" in result.stdout
    assert result.stdout.endswith(f"\nRemaining findings:\n{READY}\n")
    assert CANARY not in result.stdout + result.stderr


def test_fix_changes_a_whole_env_file_once(tmp_path: Path) -> None:
    env = "".join(f"{name}=x\n" for name in OUTDATED)
    expected = "".join(f"{RENAMED.get(name, name)}=x\n" for name in OUTDATED if name not in REMOVED)

    assert fixed(tmp_path, env) == expected
    (tmp_path / ".env.bak").unlink()
    assert fixed(tmp_path, expected) == expected
    assert not (tmp_path / ".env.bak").exists()


@pytest.mark.parametrize("line", [*(f"{name}={CANARY}" for name in MANUAL), "DEFAULT_BACKEND=fake"])
def test_fix_leaves_manual_findings_to_the_operator(tmp_path: Path, line: str) -> None:
    result = fix(tmp_path, f"{line}\n")

    assert (tmp_path / ".env").read_text() == f"{CLEAN}{line}\n"
    assert not (tmp_path / ".env.bak").exists()
    assert "No automatic fix applies to .env" in result.stdout
    assert line.split("=", 1)[0] in result.stdout
    assert result.returncode == (1 if line.endswith("fake") else 0)
    assert CANARY not in result.stdout + result.stderr


def test_a_fix_reports_what_remains(tmp_path: Path) -> None:
    result = fix(tmp_path, f"UI_PORT=80\nSLACK_BOT_TOKEN={CANARY}\nDEFAULT_BACKEND=fake\n")

    assert result.returncode == 1
    remaining = result.stdout.split("Remaining findings:\n")[1]
    assert "DEFAULT_BACKEND=fake (.env line 6)" in remaining
    assert "SLACK_BOT_TOKEN (.env line 5)" in remaining
    assert "UI_PORT" not in remaining
    assert remaining.endswith("Summary: 1 error(s), 1 warning(s).\n")
    assert CANARY not in result.stdout + result.stderr


@pytest.mark.parametrize("current", ["QDASH_PORT=81\n", "QDASH_PORT=\n", "export QDASH_PORT: 81\n"])
def test_fix_never_replaces_a_new_name_that_is_set(tmp_path: Path, current: str) -> None:
    for env in (f"UI_PORT=80\n{current}", f"{current}UI_PORT=80\n"):
        assert fixed(tmp_path, env) == env
        assert not (tmp_path / ".env.bak").exists()
    assert "UI_PORT was not renamed: QDASH_PORT is already set" in fix(tmp_path, env).stdout


@pytest.mark.parametrize("value", ["81", ""])
def test_fix_yields_to_the_shell(tmp_path: Path, value: str) -> None:
    env = "UI_PORT=80\nMONGO_PORT=1\n"
    # The new name, empty or not, would win over the renamed one.
    assert fixed(tmp_path, env, shell_env={"QDASH_PORT": value}) == "UI_PORT=80\n"
    # Renamed, the env file would win over the earlier name in the shell.
    assert fixed(tmp_path, env, shell_env={"UI_PORT": value}) == "UI_PORT=80\n"

    result = fix(tmp_path, "", shell_env={"UI_PORT": CANARY, "MONGO_PORT": CANARY})
    assert "UI_PORT comes from the shell environment" in result.stdout
    assert "MONGO_PORT comes from the shell environment" in result.stdout
    assert (tmp_path / ".env").read_text() == CLEAN
    assert CANARY not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("http://x:${UI_PORT}", "http://x:${QDASH_PORT}"),
        ("http://x:$UI_PORT # $UI_PORT", "http://x:$QDASH_PORT # $UI_PORT"),
        ('"http://x:${UI_PORT}/" # ${UI_PORT}', '"http://x:${QDASH_PORT}/" # ${UI_PORT}'),
        ('"$UI_PORT$UI_PORT ${UI_PORT:-80}"\r', '"$QDASH_PORT$QDASH_PORT ${QDASH_PORT:-80}"\r'),
        ("'http://x:${UI_PORT}'", "'http://x:${UI_PORT}'"),
        ("http://x:${UI_PORTAL}", "http://x:${UI_PORTAL}"),
    ],
)
def test_client_url_follows_the_renamed_port(tmp_path: Path, before: str, after: str) -> None:
    for order in ("CLIENT_URL={}\n{}=80\n", "UI_PORT=80\nexport CLIENT_URL = {}\n"):
        env = order.format(before, "UI_PORT")
        expected = order.replace("UI_PORT", "QDASH_PORT").format(after, "QDASH_PORT")
        assert fixed(tmp_path, env) == expected


@pytest.mark.parametrize(
    "line",
    [
        "LINK=http://x:${UI_PORT}",
        'LINK="${PORT:-$UI_PORT}"',
        'LINK="first\n$UI_PORT"',
        "CLIENT_URL=http://x:$$UI_PORT",
        'CLIENT_URL="http://x:\\${UI_PORT}"',
        "UI_PORT=${UI_PORT}",
        # Kept for its new name, it keeps the port too.
        "CONFIG_PATH=./$UI_PORT\nQUBEX_CONFIG_PATH=./x",
    ],
)
def test_fix_keeps_a_variable_another_setting_uses(tmp_path: Path, line: str) -> None:
    env = f"UI_PORT=80\n{line}\n"

    assert fixed(tmp_path, env) == env
    assert "UI_PORT was kept: .env line " in fix(tmp_path, env).stdout


@pytest.mark.parametrize(
    "line",
    [
        "CLIENT_URL=http://x:${QDASH_PORT:-60999}",
        "CLIENT_URL=http://x:${QDASH_PORT:-${UI_PORT}}",
        'LINK="first\n$QDASH_PORT"',
    ],
)
def test_fix_does_not_set_a_new_name_another_setting_uses(tmp_path: Path, line: str) -> None:
    for env in (f"UI_PORT=57981\n{line}\n", f"{line}\nUI_PORT=57981\n"):
        assert fixed(tmp_path, env) == env
        result = fix(tmp_path, env)
        assert re.search(
            r"UI_PORT was not renamed: \.env line \d refers to QDASH_PORT", result.stdout
        )
        assert re.search(
            r"Rename it to QDASH_PORT\. Change \.env line \d together with it", result.stdout
        )


def test_an_unrelated_reference_does_not_stop_a_rename(tmp_path: Path) -> None:
    rest = "A='$QDASH_PORT'\nB=$QDASH_PORTAL # $QDASH_PORT\n"
    env = f"{rest}UI_PORT=80\nNEXT_PUBLIC_API_URL=http://x:$QDASH_PORT\n"

    assert fixed(tmp_path, env) == f"{rest}QDASH_PORT=80\n"


COMPOSE_USERS = pytest.mark.parametrize(
    ("file", "user"),
    [
        ("compose.override.yaml", "compose.override.yaml"),
        ("deploy/compose.site.yaml", "a file in COMPOSE_FILE"),
    ],
)


@COMPOSE_USERS
def test_a_variable_a_compose_file_uses_is_not_called_unused(
    tmp_path: Path, file: str, user: str
) -> None:
    names = ["MONGO_PORT", "INTERNAL_API_URL"]
    text = "".join(f"  - ${{{name}:?must be set}}\n" for name in names)
    fill((tmp_path / file).parent, Path(file).name, f"x:\n{text}")
    env = f"COMPOSE_FILE=compose.yaml:{file}\n" + "".join(f"{name}={CANARY}\n" for name in names)

    assert findings(tmp_path, env) == []
    message = one(tmp_path, f"{env}POSTGRES_PORT=1\n")
    assert "no longer uses POSTGRES_PORT:" in message

    result = fix(tmp_path, f"{env}POSTGRES_PORT=1\n")
    assert (tmp_path / ".env").read_text() == CLEAN + env
    assert f"MONGO_PORT was kept: {user} may use it" in result.stdout
    assert result.stdout.endswith(f"\nRemaining findings:\n{READY}\n")
    assert CANARY not in result.stdout + result.stderr


@COMPOSE_USERS
@pytest.mark.parametrize(("old", "new"), RENAMED.items())
def test_a_rename_warning_names_the_compose_file_to_change(
    tmp_path: Path, file: str, user: str, old: str, new: str
) -> None:
    env = f"COMPOSE_FILE=compose.yaml:{file}\n{old}=x\n"
    for name in (old, new):
        fill((tmp_path / file).parent, Path(file).name, f"x: ${{{name}}}\n")
        assert old in one(tmp_path, env)
        assert f"Change {user} together with it, as it may use {name}." in run(tmp_path).stdout

    # Once the new name is set, only a use of the earlier one is left to change.
    (tmp_path / ".env").write_text(f"{CLEAN}{env}{new}=x\n")
    assert "together with it" not in run(tmp_path).stdout
    fill((tmp_path / file).parent, Path(file).name, f"x: ${old}\n")
    assert f"Change {user} together with it, as it may use {old}." in run(tmp_path).stdout


@pytest.mark.parametrize("name", ["UI_PORT", "CONFIG_PATH", "MONGO_PORT", "SLACK_APP_TOKEN"])
def test_a_warning_names_the_setting_to_change(tmp_path: Path, name: str) -> None:
    one(tmp_path, f"{name}=x\nNOTE=${name}\n")

    advice = f"Change .env line 5 together with it, as it refers to {name}."
    assert advice in run(tmp_path).stdout


def test_a_reference_from_a_removed_line_does_not_count(tmp_path: Path) -> None:
    env = "UI_PORT=80\nNEXT_PUBLIC_API_URL=http://x:${UI_PORT}/api\nNOTE='$UI_PORT' # $UI_PORT\n"
    assert fixed(tmp_path, env) == "QDASH_PORT=80\nNOTE='$UI_PORT' # $UI_PORT\n"

    # Unless that line has to stay.
    env += "LINK=$NEXT_PUBLIC_API_URL\n"
    assert fixed(tmp_path, env) == env


def test_fix_keeps_a_variable_a_compose_override_uses(tmp_path: Path) -> None:
    env = "MONGO_PORT=1\nPOSTGRES_PORT=2\nPREFECT_PORT=3\n"
    (tmp_path / "compose.override.yaml").write_text(
        'services:\n  mongo:\n    # PREFECT_PORT\n    ports: ["${MONGO_PORT}:27017"]\n'
    )
    assert fixed(tmp_path, env) == "MONGO_PORT=1\n"

    (tmp_path / "compose.override.yaml").unlink()
    (tmp_path / f"{CANARY}.yaml").write_text("x: $POSTGRES_PORT\n")
    (tmp_path / "compose.yaml").write_text("x: $PREFECT_PORT\n")
    setting = f"COMPOSE_FILE=compose.yaml:{CANARY}.yaml\n"
    assert fixed(tmp_path, env + setting) == "POSTGRES_PORT=2\n" + setting
    result = fix(tmp_path, env + setting)
    assert "POSTGRES_PORT was kept: a file in COMPOSE_FILE may use it" in result.stdout
    assert CANARY not in result.stdout + result.stderr


def test_fix_keeps_the_port_of_an_external_mongodb(tmp_path: Path) -> None:
    env = f"MONGO_HOST={CANARY}\nMONGO_PORT=27018\n"
    assert fixed(tmp_path, env) == env
    assert CANARY not in fix(tmp_path, env).stdout
    assert fixed(tmp_path, "MONGO_HOST=mongo\nMONGO_PORT=1\n") == "MONGO_HOST=mongo\n"


@pytest.mark.parametrize(
    ("host", "shell_env"),
    [
        (CANARY, {}),
        (f"'{CANARY}'", {"MONGO_HOST": "mongo"}),
        (CANARY, {"MONGO_HOST": ""}),
        ("mongo", {"MONGO_HOST": CANARY}),
        ("${DB_HOST}", {}),
    ],
)
def test_an_external_mongo_host_keeps_its_port(
    tmp_path: Path, host: str, shell_env: dict[str, str]
) -> None:
    env = f"MONGO_HOST={host}\nMONGO_PORT=27018\n"
    assert findings(tmp_path, env, shell_env=shell_env) == []

    result = fix(tmp_path, env + "POSTGRES_PORT=1\n", shell_env=shell_env)

    assert (tmp_path / ".env").read_text() == CLEAN + env
    assert "MONGO_PORT was kept: MONGO_HOST may name another" in result.stdout
    assert result.stdout.endswith(f"\nRemaining findings:\n{READY}\n")
    assert CANARY not in result.stdout + result.stderr


@pytest.mark.parametrize("name", ["compose.override.yaml", "deploy/compose.site.yaml"])
def test_a_mongo_host_in_a_compose_file_keeps_the_port(tmp_path: Path, name: str) -> None:
    env = f"COMPOSE_FILE=compose.yaml:deploy/compose.build.yaml:{name}\nMONGO_PORT=27018\n"
    path = tmp_path / name
    fill(path.parent, path.name, f"x: {{MONGO_HOST: {CANARY}}}\n")

    assert findings(tmp_path, env) == []
    assert fixed(tmp_path, env) == env

    path.write_text("# MONGO_HOST\n")
    assert "MONGO_PORT" in one(tmp_path, env)
    assert fixed(tmp_path, env) == env.replace("MONGO_PORT=27018\n", "")


@pytest.mark.parametrize("host", ["", "MONGO_HOST=\n", "MONGO_HOST=db\nMONGO_HOST=mongo # x\n"])
def test_the_compose_mongodb_needs_no_port(tmp_path: Path, host: str) -> None:
    assert "MONGO_PORT, POSTGRES_PORT" in one(tmp_path, f"{host}MONGO_PORT=1\nPOSTGRES_PORT=2\n")
    assert fixed(tmp_path, f"{host}MONGO_PORT=1\n") == host


def test_an_unresolved_compose_file_is_one_warning(tmp_path: Path) -> None:
    fill(tmp_path / "deploy", "compose.build.yaml")

    message = one(tmp_path, "COMPOSE_FILE=$FILES\nMONGO_PORT=1\n")

    assert message.startswith("WARN general COMPOSE_FILE (.env line 4) refers to another")


SHIPPED = [
    path.relative_to(ROOT).as_posix()
    for path in (
        ROOT / "compose.yaml",
        *sorted((ROOT / "deploy").glob("compose*.yaml")),
        *sorted((ROOT / "plugins").glob("qdash-*/deploy/compose.yaml")),
    )
]


@pytest.mark.parametrize(
    "name",
    [
        "deploy/compose.site.yaml",
        "deploy/site/compose.yaml",
        "plugins/site/deploy/compose.yaml",
        "plugins/qdash-site/deploy/compose.yaml",
        "plugins/qdash-qm/compose.yaml",
    ],
)
def test_fix_reads_the_compose_files_beside_the_shipped_ones(tmp_path: Path, name: str) -> None:
    assert name not in SHIPPED
    fill((tmp_path / name).parent, Path(name).name, "x: ${MONGO_PORT:?must be set}\n")
    env = f"COMPOSE_FILE=compose.yaml:{name}\nMONGO_PORT=1\n"

    assert fixed(tmp_path, env) == env
    assert "MONGO_PORT was kept: a file in COMPOSE_FILE may use it" in fix(tmp_path, env).stdout


@pytest.mark.parametrize("name", SHIPPED)
def test_a_shipped_compose_file_does_not_stop_a_fix(tmp_path: Path, name: str) -> None:
    (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / name, tmp_path / name)
    setting = f"COMPOSE_FILE=./{name}\n"
    env = setting + "".join(f"{old}=x\n" for old in RENAMED)

    assert fixed(tmp_path, env) == setting + "".join(f"{new}=x\n" for new in RENAMED.values())


@pytest.mark.parametrize(("old", "new"), RENAMED.items())
@pytest.mark.parametrize("name", ["compose.override.yml", "deploy/compose.site.yaml"])
def test_fix_does_not_set_a_new_name_a_compose_file_uses(
    tmp_path: Path, old: str, new: str, name: str
) -> None:
    env = f"COMPOSE_FILE=compose.yaml:{name}\n{old}={CANARY}\n"
    fill((tmp_path / name).parent, Path(name).name, f"x: ${{{new}:-60999}}\n")

    result = fix(tmp_path, env)

    assert (tmp_path / ".env").read_text() == CLEAN + env
    user = name if name.startswith("compose.override") else "a file in COMPOSE_FILE"
    assert f"{old} was not renamed: {user} may use {new}" in result.stdout
    assert CANARY not in result.stdout + result.stderr


PATHS = [
    ("CONFIG_PATH", "QUBEX_CONFIG_PATH", "data/plugins/qubex", "config/qubex-config"),
    ("CONFIG_PATH", "QUBEX_CONFIG_PATH", "data/plugins/qubex", "qubex-config"),
    ("QDASH_CONFIG_OVERRIDE_PATH", "QDASH_CONFIG_OVERRIDE_DIR", "config.d", "config.local"),
]


@pytest.mark.parametrize(("old", "new", "target", "legacy"), PATHS)
@pytest.mark.parametrize("args", [[], ["--dry-run"]])
def test_a_renamed_path_says_that_its_directory_stays(
    tmp_path: Path, old: str, new: str, target: str, legacy: str, args: list[str]
) -> None:
    fill(tmp_path / legacy)
    fill(tmp_path / CANARY)

    for value in (f"./{legacy}", f'"{legacy}/"', f"{tmp_path}/{legacy}"):
        output = fix(tmp_path, f"{old}={value}\n", *args).stdout
        assert f"{new} keeps the earlier default path" in output
        assert f"recommended ./{target}" in output
        assert "migrate-layout.sh --dry-run" in output
        assert "--execute" in output
        assert legacy not in output

    for value in (f"./{CANARY}", f"/{CANARY}/x", f"${{{CANARY}}}/x"):
        output = fix(tmp_path, f"{old}={value}\n", *args).stdout
        assert f"{new} keeps your existing custom path" in output
        assert f"recommended default is ./{target}" in output
        assert "migrate-layout.sh" not in output
        assert CANARY not in output

    assert " keeps " not in fix(tmp_path, f"{old}=./{target}/\n", *args).stdout
    home = f"QDASH_HOME=./site\n{old}=./site/{target}\n"
    assert " keeps " not in fix(tmp_path, home, *args).stdout
    assert (tmp_path / legacy / "file").exists()
    assert not (tmp_path / target).exists()


def test_a_fix_dry_run_changes_nothing(tmp_path: Path) -> None:
    env = f"UI_PORT={CANARY}\nCLIENT_URL=http://{CANARY}:$UI_PORT\nSLACK_APP_TOKEN={CANARY}\n"
    (tmp_path / ".env").write_text(CLEAN + env)
    before = (tmp_path / ".env").stat()

    for args in (["--fix", "--dry-run"], ["--dry-run", "--fix"]):
        result = run(tmp_path, *args)
        assert (result.returncode, result.stderr) == (0, "")
        assert result.stdout.splitlines() == [
            "Planned fixes for .env (dry run, nothing was changed):",
            "  line 4: rename UI_PORT to QDASH_PORT",
            "  line 5: refer to QDASH_PORT instead of UI_PORT in CLIENT_URL",
            "  line 6: remove SLACK_APP_TOKEN, which is no longer read",
            "Run again without --dry-run to apply the fixes.",
        ]
    after = (tmp_path / ".env").stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert (tmp_path / ".env").read_text() == CLEAN + env
    assert list(tmp_path.iterdir()) == [tmp_path / ".env"]


@pytest.mark.parametrize("mode", [0o600, 0o640])
def test_fix_keeps_the_mode_and_every_earlier_backup(tmp_path: Path, mode: int) -> None:
    (tmp_path / ".env").write_text(CLEAN)
    (tmp_path / ".env").chmod(mode)
    (tmp_path / ".env.bak").write_text("earlier")

    for port in (1, 2):
        result = fix(tmp_path, f"UI_PORT={port}\n")
        assert re.search(r"\(backup: \.env\.bak\.\d{14}[.\d]*\)", result.stdout)

    assert (tmp_path / ".env.bak").read_text() == "earlier"
    backups = list(tmp_path.glob(".env.bak.*"))
    assert {path.read_text() for path in backups} == {f"{CLEAN}UI_PORT={port}\n" for port in (1, 2)}
    assert {path.stat().st_mode & 0o777 for path in [tmp_path / ".env", *backups]} == {mode}


@pytest.mark.parametrize(
    ("env", "reason"),
    [
        (f"\ufeffUI_PORT=80\nKEY={CANARY}\n".encode(), "byte order mark"),
        (f"UI_PORT=80\nKEY=\0{CANARY}\n".encode(), "not plain text"),
        (f"MONGO_PORT: {CANARY}\n", ".env line 4 writes MONGO_PORT in the NAME: value form"),
        ("UI_PORT=1\nCLIENT_URL: $UI_PORT\n", "line 5 writes CLIENT_URL in the NAME: value"),
        (f'UI_PORT="80\n{CANARY}"\n', "line 4 gives UI_PORT a quoted value that spans lines"),
        (f"SLACK_APP_TOKEN='x\n{CANARY}\n'\n", "line 4 gives SLACK_APP_TOKEN a quoted value"),
        (f"UI_PORT=80\nKEY='{CANARY}\n", "never closes"),
        (f"UI_PORT=80\nKEY='{CANARY}\\'\n'\n", "line 5 has a quoted value whose end is ambiguous"),
        (f'UI_PORT=80\nKEY="{CANARY}\n\\\\"\n', "line 6 has a quoted value whose end is ambiguous"),
        (f'UI_PORT=80\nKEY="a" {CANARY}\n', "line 5 has a quoted value whose end is ambiguous"),
    ],
)
def test_fix_refuses_syntax_it_cannot_rewrite(
    tmp_path: Path, env: str | bytes, reason: str
) -> None:
    assert reason in refused(tmp_path, env)


def test_fix_keeps_other_values_that_span_lines(tmp_path: Path) -> None:
    key = f'KEY="{CANARY}\nUI_PORT=1\nMONGO_PORT=2"\n'

    assert fixed(tmp_path, f"{key}UI_PORT=80\n") == f"{key}QDASH_PORT=80\n"


def test_fix_refuses_an_unclear_choice_of_env_files(tmp_path: Path) -> None:
    env = "UI_PORT=80\n"
    (tmp_path / CANARY).write_text(CLEAN)
    assert "several files" in refused(tmp_path, env, COMPOSE_ENV_FILES=f".env,{CANARY}")
    for value in ("true", "1", "yes"):
        assert "COMPOSE_DISABLE_ENV_FILE" in refused(tmp_path, env, COMPOSE_DISABLE_ENV_FILE=value)

    shell_env = {"COMPOSE_ENV_FILES": f".env,{CANARY}", "COMPOSE_DISABLE_ENV_FILE": "true"}
    result = fix(tmp_path, env, "--env-file", ".env", shell_env=shell_env)
    assert "Fixed .env (backup: .env.bak)" in result.stdout
    assert (tmp_path / ".env").read_text() == f"{CLEAN}QDASH_PORT=80\n"


def test_fix_rewrites_the_selected_env_file_only(tmp_path: Path) -> None:
    text = f"{CLEAN}UI_PORT=80\nCONFIG_PATH=./qubex-config\n"
    expected = f"{CLEAN}QDASH_PORT=80\nQUBEX_CONFIG_PATH=./qubex-config\n"
    fill(tmp_path / "conf", "site env", text)
    fill(tmp_path / "conf", CANARY, text)

    result = fix(tmp_path, "UI_PORT=1\n", "--env-file", "conf/site env")
    assert "Fixed conf/site env (backup: conf/site env.bak)" in result.stdout
    # The migration would not touch this file.
    assert "migrate-layout.sh reads and updates only .env" in result.stdout
    assert (tmp_path / "conf/site env").read_text() == expected
    assert (tmp_path / "conf/site env.bak").read_text() == text

    result = fix(tmp_path, "UI_PORT=1\n", shell_env={"COMPOSE_ENV_FILES": f"conf/{CANARY}"})
    assert "Fixed COMPOSE_ENV_FILES entry 1 (backup: the same path with .bak" in result.stdout
    assert (tmp_path / "conf" / CANARY).read_text() == expected
    assert (tmp_path / "conf" / f"{CANARY}.bak").read_text() == text
    assert CANARY not in result.stdout + result.stderr
    assert (tmp_path / ".env").read_text() == f"{CLEAN}UI_PORT=1\n"


def test_fix_needs_an_env_file(tmp_path: Path) -> None:
    for args in (["--fix"], ["--fix", "--dry-run"]):
        result = run(tmp_path, *args)
        assert result.returncode == 1
        assert "[ERROR] [general] .env is not a file" in result.stdout
    assert list(tmp_path.iterdir()) == []


def test_fix_refuses_a_symlink(tmp_path: Path) -> None:
    fill(tmp_path / "conf", "env", f"{CLEAN}UI_PORT=80\n")
    (tmp_path / ".env").symlink_to("conf/env")

    result = run(tmp_path, "--fix")

    assert (result.returncode, result.stdout) == (1, "")
    assert ".env is a symlink" in result.stderr
    assert (tmp_path / ".env").is_symlink()


@non_root
@pytest.mark.parametrize("locked", ["file", "directory"])
def test_fix_refuses_what_it_cannot_write(tmp_path: Path, locked: str) -> None:
    project = tmp_path / "project"
    fill(project, ".env", f"{CLEAN}UI_PORT=80\n")
    path = project / ".env" if locked == "file" else project
    path.chmod(0o500)
    try:
        result = run(project, "--fix")
    finally:
        path.chmod(0o700)

    assert (result.returncode, result.stdout) == (1, "")
    assert "not writable" in result.stderr or "not a writable" in result.stderr
    assert (project / ".env").read_text() == f"{CLEAN}UI_PORT=80\n"
    assert list(project.iterdir()) == [project / ".env"]


@pytest.mark.parametrize("command", ["cp", "mktemp", "mv"])
def test_a_failed_fix_leaves_the_env_file_alone(tmp_path: Path, command: str) -> None:
    fill(tmp_path / "bin", command, f"#!/bin/sh\necho {CANARY} >&2\nexit 1\n")
    (tmp_path / "bin" / command).chmod(0o755)

    path = f"{tmp_path / 'bin'}:{os.environ['PATH']}"

    result = fix(tmp_path, "UI_PORT=80\n", shell_env={"PATH": path})

    assert (result.returncode, result.stdout) == (1, "")
    assert "--fix changed nothing" in result.stderr
    assert CANARY not in result.stderr
    assert (tmp_path / ".env").read_text() == f"{CLEAN}UI_PORT=80\n"
    assert not (tmp_path / ".env.bak").exists()


@pytest.mark.parametrize("options", ["xtrace", "verbose:xtrace"])
def test_a_traced_fix_prints_no_value(tmp_path: Path, options: str) -> None:
    env = f"UI_PORT={CANARY}\nCLIENT_URL={CANARY}$UI_PORT\nMONGO_PORT={CANARY}\nKEY={CANARY}\n"

    result = fix(tmp_path, env, shell_env={"SHELLOPTS": options, "GITHUB_TOKEN": CANARY})

    assert result.returncode == 0
    assert f"QDASH_PORT={CANARY}\n" in (tmp_path / ".env").read_text()
    assert CANARY not in result.stdout + result.stderr


HEADER = "# Added from .env.example by check-upgrade.sh --fix\n"
CF_TEMPLATES = """\
# QDASH_CF_ISSUER=https://your-team.cloudflareaccess.com
# QDASH_CF_WEB_AUD=
# QDASH_CF_MCP_AUD=
"""


def test_fix_appends_the_missing_templates_as_comments(tmp_path: Path) -> None:
    (tmp_path / ".env.example").write_text(
        "# Prose about QDASH_HOME, unset by default: http://localhost:$QDASH_PORT.\n"
        'ENV="other"\n'
        "OPENAI_API_KEY=\n"
        f"{CF_TEMPLATES}"
        f"  export NEW_TOKEN='{CANARY} $x' # note\r\n"
        "#DEFAULT_THEME=light\n"
        "NEW_TOKEN=again\n"
        "GITHUB_USER=\n"
        "LAST=1"
    )
    env = f"OPENAI_API_KEY={CANARY}\n  #export DEFAULT_THEME = dark\n# GITHUB_USER: x\n"
    added = f"\n{HEADER}{CF_TEMPLATES}# export NEW_TOKEN='{CANARY} $x' # note\n# LAST=1\n"
    actions = [
        f"  append commented template for {name} from .env.example"
        for name in (
            "QDASH_CF_ISSUER",
            "QDASH_CF_WEB_AUD",
            "QDASH_CF_MCP_AUD",
            "NEW_TOKEN",
            "LAST",
        )
    ]

    preview = fix(tmp_path, env, "--dry-run")

    assert (preview.returncode, preview.stderr) == (0, "")
    assert preview.stdout.splitlines() == [
        "Planned fixes for .env (dry run, nothing was changed):",
        *actions,
        "Run again without --dry-run to apply the fixes.",
    ]
    assert (tmp_path / ".env").read_text() == CLEAN + env
    assert not (tmp_path / ".env.bak").exists()

    result = fix(tmp_path, env)

    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout.splitlines() == [
        "Fixed .env (backup: .env.bak):",
        *actions,
        "",
        "Remaining findings:",
        READY,
    ]
    assert (tmp_path / ".env").read_text() == CLEAN + env + added
    assert (tmp_path / ".env.bak").read_text() == CLEAN + env


@pytest.mark.parametrize("example", [".env.example", "deploy/.env.example"])
def test_a_second_fix_finds_every_template(tmp_path: Path, example: str) -> None:
    shutil.copy(ROOT / example, tmp_path / ".env.example")

    first = fixed(tmp_path, "UI_PORT=80\n")

    assert first.startswith(f"QDASH_PORT=80\n\n{HEADER}")
    assert CF_TEMPLATES in first
    assert all(line.startswith("# ") for line in first.splitlines()[2:])
    assert "# QDASH_PORT=" not in first
    names = re.findall(r"^#? ?([A-Z_]+)=", (ROOT / example).read_text(), re.MULTILINE)
    present = re.findall(r"^(?:# )?([A-Z_]+)=", CLEAN + first, re.MULTILINE)
    assert sorted(present) == sorted(names)

    (tmp_path / ".env.bak").unlink()
    result = fix(tmp_path, first)
    assert "No automatic fix applies to .env; it was not changed." in result.stdout
    assert (tmp_path / ".env").read_text() == CLEAN + first
    assert not (tmp_path / ".env.bak").exists()


@pytest.mark.parametrize(("old", "new"), RENAMED.items())
def test_fix_adds_no_template_for_either_name_of_a_rename(
    tmp_path: Path, old: str, new: str
) -> None:
    # An outdated example may still hold the earlier name.
    (tmp_path / ".env.example").write_text(f"{new}=1\n{old}=1\n# MONGO_PORT=1\n")
    expected = f"{new}={CANARY}\n"

    result = fix(tmp_path, f"{old}={CANARY}\nMONGO_PORT=1\n")

    assert "commented template" not in result.stdout
    assert (tmp_path / ".env").read_text() == CLEAN + expected
    assert fixed(tmp_path, expected) == expected


@pytest.mark.parametrize(
    ("end", "separator"), [("A=1", "\n\n"), ("A=1\n", "\n"), ("A=1\n\n", ""), ("A=1\r\n", "\n")]
)
def test_templates_start_after_one_blank_line(tmp_path: Path, end: str, separator: str) -> None:
    (tmp_path / ".env.example").write_text("NEW=1\n")

    fix(tmp_path, end)

    added = f"{separator}{HEADER}# NEW=1\n"
    assert (tmp_path / ".env").read_bytes() == (CLEAN + end + added).encode()


def test_a_comment_inside_a_quoted_value_is_not_a_template(tmp_path: Path) -> None:
    (tmp_path / ".env.example").write_text("NEW=1\n")
    env = f'NOTE="{CANARY}\n# NEW=2\n"\n'

    assert fixed(tmp_path, env) == f"{env}\n{HEADER}# NEW=1\n"


def test_templates_go_to_the_selected_env_file(tmp_path: Path) -> None:
    (tmp_path / ".env.example").write_text("NEW=1\n")
    fill(tmp_path / "conf", "site.env", CLEAN)

    result = fix(tmp_path, "", "--env-file", "conf/site.env")

    assert "Fixed conf/site.env (backup: conf/site.env.bak)" in result.stdout
    assert (tmp_path / "conf/site.env").read_text() == f"{CLEAN}\n{HEADER}# NEW=1\n"
    assert (tmp_path / ".env").read_text() == CLEAN


def test_fix_adds_no_template_for_an_outdated_name(tmp_path: Path) -> None:
    # Earlier examples also held model settings that the check does not report.
    models = ["OLLAMA_MODEL", "OLLAMA_URL", "VLLM_MODEL"]
    names = [*OUTDATED, "CONFIG_PATH", "CALIBTASKS_PATH", *models]
    (tmp_path / ".env.example").write_text(
        "".join(f"{name}=x\n# {name}=y\n" for name in names) + "NEW=1\n"
    )

    assert fixed(tmp_path, "") == f"\n{HEADER}# NEW=1\n"


def test_templates_use_the_assignment_syntax_of_compose(tmp_path: Path) -> None:
    (tmp_path / ".env.example").write_text(
        "\ufeffFIRST=1\nSPACED = abc\n# OPTION = x\nCOLON: xyz\n  export BOTH : 'a b' # c\n"
        '# Note: prose\n# Note: "more" prose\n'
    )
    added = "# FIRST=1\n# SPACED = abc\n# OPTION = x\n# COLON: xyz\n# export BOTH : 'a b' # c\n"

    assert fixed(tmp_path, "") == f"\n{HEADER}{added}"
    assert fixed(tmp_path, added) == added


# Base64 of a private key, whose padding makes a line of it look like an assignment.
SENTINEL = "QUJDREVGR0hJSktMTU5PUA"


def templates(project: Path, example: str) -> str:
    """The output of --fix for ``example``, which holds the sentinel only inside quoted values."""
    (project / ".env.example").write_text(example)
    preview = fix(project, "", "--dry-run")
    result = fix(project, "")
    for output in (preview, result):
        assert (output.returncode, output.stderr) == (0, "")
        assert SENTINEL not in output.stdout
    assert SENTINEL not in (project / ".env").read_text()
    return result.stdout


@pytest.mark.parametrize("quote", ['"', "'"])
@pytest.mark.parametrize(
    "value",
    [
        "PRIVATE_KEY={q}prefix\n{s}==\nend{q}\n",
        "\ufeffPRIVATE_KEY={q}prefix\r\n{s}==\r\nend{q} # note\r\n",
        "export PRIVATE_KEY : {q}\n{s}==\n{q}\n",
        "# PRIVATE_KEY={q}prefix\n# {s}==\n# end{q}\n",
        "# PRIVATE_KEY={q}prefix\n{s}==\nend{q}\n",
        "# PRIVATE_KEY: {q}prefix\n# {s}==\n# end{q}\n",
        "PRIVATE_KEY={q}a\\{q}\n{s}==\n{q}\n",
        # Skipping a variable the env file has must not skip its quotes.
        "ENV={q}prefix\n{s}==\nend{q}\n",
    ],
)
def test_a_template_that_spans_lines_is_skipped(tmp_path: Path, value: str, quote: str) -> None:
    output = templates(tmp_path, value.format(q=quote, s=SENTINEL) + "NEW=1\n")

    assert (tmp_path / ".env").read_text() == f"{CLEAN}\n{HEADER}# NEW=1\n"
    assert "Notes:" not in output


@pytest.mark.parametrize(
    "value",
    [
        f"KEY='prefix\n{SENTINEL}==\n",
        f"KEY='prefix\n{SENTINEL}==\nit's open\n{SENTINEL}==\n",
        f"KEY='a' 'prefix\n{SENTINEL}==\nend'\n",
    ],
)
def test_an_unclear_quote_in_the_example_ends_the_comparison(tmp_path: Path, value: str) -> None:
    output = templates(tmp_path, f"NEW=1\n{value}LATER=1\n")

    assert (tmp_path / ".env").read_text() == f"{CLEAN}\n{HEADER}# NEW=1\n"
    assert ".env.example from line 2 on were not compared" in output


@pytest.mark.parametrize("target", ["other", ".env", "missing"])
def test_a_symlinked_example_is_not_read(tmp_path: Path, target: str) -> None:
    (tmp_path / "other").write_text(f"{SENTINEL}==\n")
    (tmp_path / ".env.example").symlink_to(target)

    for args in (["--dry-run"], []):
        result = fix(tmp_path, "", *args)
        assert (result.returncode, result.stderr) == (0, "")
        assert "No automatic fix applies to .env" in result.stdout
        assert SENTINEL not in result.stdout
    assert (tmp_path / ".env").read_text() == CLEAN


def test_a_check_without_fix_ignores_the_example(tmp_path: Path) -> None:
    (tmp_path / ".env.example").write_text("NEW=1\n")
    assert findings(tmp_path) == []
    assert (tmp_path / ".env").read_text() == CLEAN


@pytest.mark.parametrize(
    ("env", "reason"),
    [
        (f"\ufeffKEY={CANARY}\n".encode(), "byte order mark"),
        (f"KEY=\0{CANARY}\n".encode(), "not plain text"),
        (f"KEY='{CANARY}\n", "never closes"),
        (f'KEY="a" {CANARY}\n', "line 4 has a quoted value whose end is ambiguous"),
    ],
)
def test_fix_refuses_to_append_to_an_unclear_file(
    tmp_path: Path, env: str | bytes, reason: str
) -> None:
    (tmp_path / ".env.example").write_text("NEW=1\n")
    assert reason in refused(tmp_path, env)


def test_fix_refuses_to_append_through_a_symlink(tmp_path: Path) -> None:
    (tmp_path / ".env.example").write_text("NEW=1\n")
    fill(tmp_path / "conf", "env", CLEAN)
    (tmp_path / ".env").symlink_to("conf/env")

    for args in (["--fix", "--dry-run"], ["--fix"]):
        result = run(tmp_path, *args)
        assert (result.returncode, result.stdout) == (1, "")
        assert ".env is a symlink" in result.stderr
    assert (tmp_path / "conf/env").read_text() == CLEAN


def test_the_script_is_executable() -> None:
    assert os.access(SCRIPT, os.X_OK)
