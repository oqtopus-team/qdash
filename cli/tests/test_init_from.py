from __future__ import annotations

import json
import shlex
import shutil

import pytest
from conftest import compose_ls

from qdash_cli.domain.env import parse_env, resolve_env
from qdash_cli.infra.git import changed_files, parse_porcelain
from qdash_cli.infra.runner import CommandResult, SubprocessRunner
from qdash_cli.infra.runtime import RuntimeContext

SOURCE_ENV = """\
ENV="dev"
DEFAULT_BACKEND="qubex_emulator"
UI_PORT=5800
CLIENT_URL=https://qdash.example.org
QDASH_ADMIN_USERNAME="admin"
QDASH_ADMIN_PASSWORD="passw0rd"
MONGO_VERSION=8.0.12
MONGO_INITDB_ROOT_USERNAME=root
MONGO_INITDB_ROOT_PASSWORD=example
POSTGRES_PASSWORD=prefect
TUNNEL_TOKEN=tunnel-secret
GITHUB_USER=lab
CONFIG_REPO_URL=https://github.com/example/qubex-config
KNOWLEDGE_REPO_URL=https://github.com/example/knowledge
MY_SITE_SETTING=kept
OPENAI_API_KEY=
"""


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def checkout(tmp_path):
    """A repository checkout run with its compose.yaml, with one changed and one new file."""
    source = tmp_path / "qdash"
    _write(source / ".env", SOURCE_ENV)
    _write(source / "config" / "app" / "workflow.yaml", "github:\n  enabled: true\n")
    _write(source / "config" / "domain" / "topologies" / "lab.yaml", "id: lab\n")
    _write(source / "config" / "caddy" / "Caddyfile", ":80\n")
    _write(source / "config" / "app" / "settings.yaml", "ui: {}\n")
    return source


def _git_status(harness, source, porcelain):
    harness.runner.programs.add("git")
    harness.runner.results[("git", "-C", str(source), "rev-parse")] = CommandResult(
        0, f"{source}\n"
    )
    harness.runner.results[("git", "-C", str(source), "status")] = CommandResult(0, porcelain)


def _env(directory):
    return parse_env((directory / ".env").read_text())


def test_init_from_keeps_settings_and_links_data_in_place(harness, checkout, tmp_path):
    porcelain = (
        " M config/app/workflow.yaml\0"
        "?? config/domain/topologies/lab.yaml\0"
        " M config/caddy/Caddyfile\0"
        " D config/agent/chat.yaml\0"
    )
    _git_status(harness, checkout, porcelain)
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    env = _env(target)
    assert env["ENV"] == "dev"
    assert env["DEFAULT_BACKEND"] == "qubex_emulator"
    assert env["UI_PORT"] == "5800"
    assert env["CLIENT_URL"] == "https://qdash.example.org"
    assert env["MONGO_VERSION"] == "8.0.12"
    assert env["QDASH_ADMIN_PASSWORD"] == "passw0rd"
    assert env["MONGO_INITDB_ROOT_PASSWORD"] == "example"
    assert env["POSTGRES_PASSWORD"] == "prefect"
    # Unset in the checkout: the repository compose.yaml's defaults initialized the data.
    assert env["POSTGRES_USER"] == "postgres"
    assert env["POSTGRES_DB"] == "prefect"
    assert env["TUNNEL_TOKEN"] == "tunnel-secret"
    assert env["GITHUB_USER"] == "lab"
    assert env["CONFIG_REPO_URL"] == "https://github.com/example/qubex-config"
    assert env["MY_SITE_SETTING"] == "kept"
    assert env["QDASH_VERSION"] == "latest"
    assert "KNOWLEDGE_REPO_URL" not in env
    assert env["MONGO_DATA_PATH"] == str(checkout / "mongo_data/data/db")
    assert env["POSTGRES_DATA_PATH"] == str(checkout / "postgres_data")
    assert env["CALIB_DATA_PATH"] == str(checkout / "calib_data")
    assert env["CONFIG_PATH"] == str(checkout / "config/qubex-config")
    assert "QDASH_CONFIG_OVERRIDE_PATH" not in env

    assert (target / "config/app/workflow.yaml").read_text() == "github:\n  enabled: true\n"
    assert (target / "config/domain/topologies/lab.yaml").read_text() == "id: lab\n"
    assert not (target / "config/caddy").exists()
    assert not (target / "config/app/settings.yaml").exists()
    # The data stays in the checkout; no empty data directories appear next to compose.yaml.
    assert not (target / "mongo_data").exists()

    assert f"Taken over from {checkout}" in harness.out
    assert f"MONGO_DATA_PATH={checkout / 'mongo_data/data/db'}" in harness.out
    assert "config/app/workflow.yaml" in harness.out
    assert "docker compose down" in harness.out
    assert "docker compose up -d --build" in harness.out
    assert "passw0rd" in harness.out


def test_init_from_resolves_relative_and_keeps_absolute_data_paths(harness, checkout, tmp_path):
    _write(
        checkout / ".env",
        SOURCE_ENV + "MONGO_DATA_PATH=../shared/mongo\nCALIB_DATA_PATH=/srv/calib\n",
    )
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    env = _env(target)
    assert env["MONGO_DATA_PATH"] == str(tmp_path / "shared/mongo")
    assert env["CALIB_DATA_PATH"] == "/srv/calib"


def test_init_from_explicit_options_win(harness, checkout, tmp_path):
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    argv = ["init", "--from", str(checkout), "--name", "lab", "--port", "6000"]
    argv += ["--profile", "agent", "--qdash-version", "1.2.3", str(target)]
    assert harness(*argv) == 0

    env = _env(target)
    assert env["ENV"] == "lab"
    assert env["UI_PORT"] == "6000"
    assert env["COMPOSE_PROFILES"] == "agent"
    assert env["QDASH_VERSION"] == "1.2.3"


def test_init_from_keeps_profiles_of_the_checkout(harness, checkout, tmp_path):
    _write(checkout / ".env", SOURCE_ENV + "COMPOSE_PROFILES=tunnel\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), "--json", str(target)) == 0

    assert _env(target)["COMPOSE_PROFILES"] == "tunnel"
    result = json.loads(harness.out)
    assert result["profiles"] == ["tunnel"]
    assert result["source"] == str(checkout)
    assert "passw0rd" not in harness.out


def test_init_from_copies_the_override_directory_of_the_checkout(harness, checkout, tmp_path):
    _write(checkout / "config.local" / "agent" / "chat.yaml", "chat_models: []\n")
    _write(checkout / "config.local" / "app" / "workflow.yaml", "github: {}\n")
    _git_status(harness, checkout, " M config/app/workflow.yaml\0")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    assert (target / "config/agent/chat.yaml").read_text() == "chat_models: []\n"
    # The override directory was layered over config/, so its copy wins.
    assert (target / "config/app/workflow.yaml").read_text() == "github: {}\n"
    assert "merge the two by hand" in harness.err


def test_init_from_keeps_an_override_directory_outside_the_checkout(harness, checkout, tmp_path):
    outside = tmp_path / "site-config"
    outside.mkdir()
    _write(checkout / ".env", SOURCE_ENV + f"QDASH_CONFIG_OVERRIDE_PATH={outside}\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    assert _env(target)["QDASH_CONFIG_OVERRIDE_PATH"] == str(outside)


def test_init_from_warns_without_git(harness, checkout, tmp_path):
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    assert "cannot tell which files under" in harness.err
    assert str(checkout / "config") in harness.err
    assert (target / "config").is_dir()
    assert not any((target / "config").iterdir())


def test_init_from_warns_when_the_agent_needs_a_profile(harness, checkout, tmp_path):
    _write(checkout / ".env", SOURCE_ENV + "ANTHROPIC_API_KEY=key\n")
    _git_status(harness, checkout, "")

    assert harness("init", "--from", str(checkout), str(tmp_path / "site")) == 0

    assert "--profile agent" in harness.err


def test_init_from_takes_over_the_checkout_project_name(harness, checkout, tmp_path):
    _git_status(harness, checkout, "")
    harness.runner.results[("docker", "compose", "ls")] = compose_ls(
        ("dev", "running(9)", checkout / "compose.yaml")
    )

    assert harness("init", "--from", str(checkout), str(tmp_path / "site")) == 0

    assert "still registered for" in harness.err


def test_init_from_refuses_a_name_of_another_installation(harness, checkout, tmp_path):
    _git_status(harness, checkout, "")
    harness.runner.results[("docker", "compose", "ls")] = compose_ls(
        ("dev", "running(9)", tmp_path / "elsewhere" / "compose.yaml")
    )

    assert harness("init", "--from", str(checkout), str(tmp_path / "site")) == 1

    assert "already exists" in harness.err


def test_init_from_requires_an_env(harness, tmp_path):
    source = tmp_path / "qdash"
    source.mkdir()

    assert harness("init", "--from", str(source), str(tmp_path / "site")) == 1

    assert ".env not found" in harness.err


def test_init_from_requires_a_directory(harness, tmp_path):
    assert harness("init", "--from", str(tmp_path / "missing"), str(tmp_path / "site")) == 1
    assert "is not a directory" in harness.err


def test_init_from_dry_run_writes_nothing(harness, checkout, tmp_path):
    _git_status(harness, checkout, " M config/app/workflow.yaml\0")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), "--dry-run", str(target)) == 0

    assert not target.exists()
    assert "config/app/workflow.yaml" in harness.out
    assert f"CONFIG_PATH={checkout / 'config/qubex-config'}" in harness.out


def test_init_from_skips_prompts_on_a_terminal(harness, checkout, tmp_path):
    _git_status(harness, checkout, "")
    harness.is_tty = True

    assert harness("init", "--from", str(checkout), str(tmp_path / "site")) == 0

    assert "Compose project name" not in harness.err


def test_parse_porcelain_lists_changed_and_new_paths():
    output = (
        " M config/app/workflow.yaml\0"
        "?? config/agent/profiles/lab/chat.yaml\0"
        "R  config/new.yaml\0config/old.yaml\0"
        " D config/removed.yaml\0"
        "AM config/added.yaml\0"
    )
    assert parse_porcelain(output) == [
        "config/app/workflow.yaml",
        "config/agent/profiles/lab/chat.yaml",
        "config/new.yaml",
        "config/added.yaml",
    ]


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_changed_files_reads_a_real_git_checkout(tmp_path):
    repo = tmp_path / "repo"
    _write(repo / "config" / "app" / "workflow.yaml", "a: 1\n")
    _write(repo / "config" / "app" / "settings.yaml", "b: 1\n")
    _write(repo / "README.md", "readme\n")
    runner = SubprocessRunner()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for argv in (
        ["git", "init", "-q", str(repo)],
        [*git, "add", "."],
        [*git, "commit", "-qm", "i"],
    ):
        assert runner.run(argv).ok
    _write(repo / "config" / "app" / "workflow.yaml", "a: 2\n")
    _write(repo / "config" / "agent" / "chat.yaml", "chat_models: []\n")
    _write(repo / "README.md", "changed\n")

    runtime = RuntimeContext(runner=runner)
    found = changed_files(runtime, repo, "config")

    assert found is not None
    assert sorted(found) == sorted(
        [
            repo.resolve() / "config/agent/chat.yaml",
            repo.resolve() / "config/app/workflow.yaml",
        ]
    )


def test_changed_files_is_none_outside_a_git_checkout(runtime, tmp_path):
    runtime.runner.programs.add("git")
    runtime.runner.results[("git", "-C", str(tmp_path), "rev-parse")] = CommandResult(128)
    assert changed_files(runtime, tmp_path, "config") is None


def _symlinked_target(tmp_path, link, pointing_to):
    target = tmp_path / "site"
    (target / "config").mkdir(parents=True)
    link_path = target / "config" / link
    link_path.parent.mkdir(parents=True, exist_ok=True)
    link_path.symlink_to(pointing_to)
    return target


def test_init_from_refuses_a_symlinked_directory_out_of_config(harness, checkout, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "settings.yaml").write_text("keep: me\n")
    _git_status(harness, checkout, " M config/app/settings.yaml\0")
    target = _symlinked_target(tmp_path, "app", outside)

    assert harness("init", "--from", str(checkout), str(target)) == 1

    assert "outside" in harness.err
    assert "symbolic link" in harness.err
    assert (outside / "settings.yaml").read_text() == "keep: me\n"
    assert not (target / "compose.yaml").exists()
    assert not (target / ".env").exists()


def test_init_from_dry_run_also_refuses_the_symlink(harness, checkout, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    _git_status(harness, checkout, " M config/app/settings.yaml\0")
    target = _symlinked_target(tmp_path, "app", outside)

    assert harness("init", "--from", str(checkout), "--dry-run", str(target)) == 1
    assert "symbolic link" in harness.err


def test_init_from_refuses_a_symlinked_config_root_outside_the_target(harness, checkout, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    _git_status(harness, checkout, " M config/app/settings.yaml\0")
    target = tmp_path / "site"
    target.mkdir()
    (target / "config").symlink_to(outside)

    assert harness("init", "--from", str(checkout), str(target)) == 1

    assert not (outside / "app").exists()
    assert not (target / ".env").exists()


def test_init_from_refuses_a_destination_file_that_is_a_symlink(harness, checkout, tmp_path):
    outside = tmp_path / "outside.yaml"
    outside.write_text("keep: me\n")
    _git_status(harness, checkout, " M config/app/settings.yaml\0")
    target = _symlinked_target(tmp_path, "app/settings.yaml", outside)

    assert harness("init", "--from", str(checkout), str(target)) == 1

    assert outside.read_text() == "keep: me\n"
    assert not (target / "compose.yaml").exists()


def test_init_from_allows_a_symlinked_directory_inside_config(harness, checkout, tmp_path):
    _git_status(harness, checkout, " M config/app/settings.yaml\0")
    target = tmp_path / "site"
    (target / "config" / "shared").mkdir(parents=True)
    (target / "config" / "app").symlink_to(target / "config" / "shared")

    assert harness("init", "--from", str(checkout), str(target)) == 0

    assert (target / "config" / "shared" / "settings.yaml").read_text() == "ui: {}\n"


def test_init_from_refuses_a_destination_that_is_a_directory(harness, checkout, tmp_path):
    outside = tmp_path / "outside.yaml"
    outside.write_text("keep: me\n")
    _git_status(harness, checkout, " M config/app/settings.yaml\0")
    target = _symlinked_target(tmp_path, "app/settings.yaml/settings.yaml", outside)

    assert harness("init", "--from", str(checkout), str(target)) == 1

    assert "is a directory" in harness.err
    assert outside.read_text() == "keep: me\n"
    assert not (target / "compose.yaml").exists()
    assert not (target / ".env").exists()


def test_init_from_refuses_a_parent_that_is_a_file(harness, checkout, tmp_path):
    _git_status(harness, checkout, " M config/app/settings.yaml\0")
    target = tmp_path / "site"
    (target / "config").mkdir(parents=True)
    (target / "config" / "app").write_text("a file\n")

    assert harness("init", "--from", str(checkout), str(target)) == 1

    assert "is not a directory" in harness.err
    assert (target / "config" / "app").read_text() == "a file\n"
    assert not (target / ".env").exists()


def test_init_from_keeps_the_backend_plugins_yaml_selects(harness, checkout, tmp_path):
    _write(checkout / ".env", SOURCE_ENV.replace('DEFAULT_BACKEND="qubex_emulator"\n', ""))
    _write(checkout / "config" / "app" / "plugins.yaml", "default_backend: qubex\n")
    _write(checkout / "config.local" / "app" / "plugins.yaml", "default_backend: qubex_emulator\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    # The override layer's plugins.yaml selected the backend the checkout ran.
    assert _env(target)["DEFAULT_BACKEND"] == "qubex_emulator"


def test_init_from_backend_option_wins_over_plugins_yaml(harness, checkout, tmp_path):
    _write(checkout / ".env", SOURCE_ENV.replace('DEFAULT_BACKEND="qubex_emulator"\n', ""))
    _write(checkout / "config" / "app" / "plugins.yaml", "default_backend: qubex_emulator\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), "--backend", "qubex", str(target)) == 0

    assert _env(target)["DEFAULT_BACKEND"] == "qubex"


def test_init_from_resolves_references_to_later_settings(harness, checkout, tmp_path):
    source_env = SOURCE_ENV.replace("MONGO_VERSION=8.0.12\n", "")
    source_env = "SITE_MONGO_TAG=8.0.12\nMONGO_VERSION=${SITE_MONGO_TAG}\n" + source_env
    source_env += "LITERAL='${NOT_EXPANDED}'\n"
    _write(checkout / ".env", source_env)
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    text = (target / ".env").read_text()
    # MONGO_VERSION sits at the template's position, above the appended SITE_MONGO_TAG, so
    # a reference would read as empty there; the resolved value does not depend on order.
    assert "MONGO_VERSION=8.0.12\n" in text
    assert _env(target)["SITE_MONGO_TAG"] == "8.0.12"
    assert "LITERAL='${NOT_EXPANDED}'\n" in text


def test_init_from_resolves_host_paths_with_the_shell_environment(harness, checkout, tmp_path):
    home = tmp_path / "home" / "alice"
    harness.runtime.environ = {"HOME": str(home), "CALIB_DATA_PATH": "/srv/exported-calib"}
    _write(
        checkout / ".env",
        SOURCE_ENV + "MONGO_DATA_PATH=${HOME}/qdash/db\nCALIB_DATA_PATH=./calib_data\n",
    )
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    env = _env(target)
    assert env["MONGO_DATA_PATH"] == str(home / "qdash/db")
    # Compose prefers the shell's export over .env.
    assert env["CALIB_DATA_PATH"] == "/srv/exported-calib"


def test_init_from_quotes_the_paths_of_the_stop_command(harness, tmp_path):
    source = tmp_path / "my qdash"
    _write(source / ".env", SOURCE_ENV)
    _git_status(harness, source, "")
    target = tmp_path / "new site"

    assert harness("init", "--from", str(source), str(target)) == 0

    assert f"(cd {shlex.quote(str(source))} && docker compose down)" in harness.out
    assert f"qdash up {shlex.quote(str(target))}" in harness.out


def test_init_from_refuses_a_config_link_to_the_installation_itself(harness, checkout, tmp_path):
    _write(checkout / "config.local" / ".env", "QDASH_ADMIN_PASSWORD=clobbered\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"
    target.mkdir()
    (target / "config").symlink_to(target)

    assert harness("init", "--from", str(checkout), str(target)) == 1

    assert "symbolic link" in harness.err
    assert not (target / ".env").exists()


def test_init_from_allows_a_config_link_inside_the_installation(harness, checkout, tmp_path):
    _git_status(harness, checkout, " M config/app/settings.yaml\0")
    target = tmp_path / "site"
    (target / "site-config").mkdir(parents=True)
    (target / "config").symlink_to(target / "site-config")

    assert harness("init", "--from", str(checkout), str(target)) == 0

    assert (target / "site-config" / "app" / "settings.yaml").read_text() == "ui: {}\n"


def test_init_from_resolves_paths_like_compose(harness, checkout, tmp_path):
    # The shell's export beats the .env assignment above the reference, and an unbraced
    # $NAME is a reference too.
    harness.runtime.environ = {"SITE_ROOT": "/shell"}
    source_env = SOURCE_ENV + "SITE_ROOT=/file\nMONGO_DATA_PATH=${SITE_ROOT}/db\n"
    source_env += "CALIB_DATA_PATH=$SITE_ROOT/calib\n"
    _write(checkout / ".env", source_env)
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    env = _env(target)
    assert env["MONGO_DATA_PATH"] == "/shell/db"
    assert env["CALIB_DATA_PATH"] == "/shell/calib"


def test_init_from_writes_a_literal_with_quotes_and_dollars_compose_reads_back(
    harness, checkout, tmp_path
):
    harness.runtime.environ = {"SITE_ROOT": "/shell"}
    source_env = SOURCE_ENV + 'SITE_NOTE="/review/o\'neil/$$SITE_ROOT/data"\n'
    source_env += "SITE_PRICE='$5'\n"
    _write(checkout / ".env", source_env)
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    written = resolve_env((target / ".env").read_text(), harness.runtime.environ)
    assert written["SITE_NOTE"] == "/review/o'neil/$SITE_ROOT/data"
    assert written["SITE_PRICE"] == "$5"
