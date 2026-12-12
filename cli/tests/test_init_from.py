from __future__ import annotations

import json
import shlex
import shutil

import pytest
import yaml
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


def test_init_from_enables_the_profiles_the_checkout_ran_without(harness, checkout, tmp_path):
    _write(checkout / ".env", SOURCE_ENV + "ANTHROPIC_API_KEY=key\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    assert _env(target)["COMPOSE_PROFILES"] == "agent,tunnel"
    assert "enabled --profile agent" in harness.err
    assert "enabled --profile tunnel" in harness.err


def test_init_from_adds_auto_profiles_to_those_of_the_checkout(harness, checkout, tmp_path):
    _write(checkout / ".env", SOURCE_ENV + "COMPOSE_PROFILES=tunnel,site\nOPENAI_API_KEY=k\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), "--json", str(target)) == 0

    assert _env(target)["COMPOSE_PROFILES"] == "tunnel,site,agent"
    assert json.loads(harness.out)["profiles"] == ["agent", "tunnel"]


def test_init_from_enables_no_profile_without_their_settings(harness, checkout, tmp_path):
    _write(checkout / ".env", SOURCE_ENV.replace("TUNNEL_TOKEN=tunnel-secret\n", ""))
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    assert not _env(target).get("COMPOSE_PROFILES")
    assert "enabled --profile" not in harness.err


def test_init_from_profile_option_disables_auto_profiles(harness, checkout, tmp_path):
    _write(checkout / ".env", SOURCE_ENV + "ANTHROPIC_API_KEY=key\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    argv = ["init", "--from", str(checkout), "--profile", "tunnel", str(target)]
    assert harness(*argv) == 0

    assert _env(target)["COMPOSE_PROFILES"] == "tunnel"
    assert "enabled --profile" not in harness.err
    assert "pass --profile agent to keep it" in harness.err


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


def test_init_from_translates_the_fake_backend(harness, checkout, tmp_path):
    _write(checkout / ".env", SOURCE_ENV.replace('"qubex_emulator"', "fake"))
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    assert _env(target)["DEFAULT_BACKEND"] == "qubex_emulator"
    assert "'fake'" in harness.err


def test_init_from_translates_a_fake_backend_of_plugins_yaml(harness, checkout, tmp_path):
    _write(checkout / ".env", SOURCE_ENV.replace('DEFAULT_BACKEND="qubex_emulator"\n', ""))
    _write(checkout / "config" / "app" / "plugins.yaml", "default_backend: fake\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    assert _env(target)["DEFAULT_BACKEND"] == "qubex_emulator"


def test_init_from_backend_option_skips_the_fake_translation(harness, checkout, tmp_path):
    _write(checkout / ".env", SOURCE_ENV.replace('"qubex_emulator"', "fake"))
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    argv = ["init", "--from", str(checkout), "--backend", "qubex_emulator", str(target)]
    assert harness(*argv) == 0

    assert "'fake'" not in harness.err


def test_init_from_renames_legacy_slack_settings(harness, checkout, tmp_path):
    source_env = SOURCE_ENV + (
        "SLACK_BOT_TOKEN=xoxb-legacy\n"
        "SLACK_CHANNEL_ID=C-legacy\n"
        "QDASH_SLACK_CHANNEL_ID=C-current\n"
        "SLACK_AGENT_CHANNEL_ID=C-agent-legacy\n"
        "QDASH_SLACK_AGENT_CHANNEL_ID=\n"
        "SLACK_WEBHOOK_URL=\n"
        "SLACK_FORUM_CHANNEL_ID=C-forum\n"
        "SLACK_AGENT_NOTIFICATION=\n"
    )
    _write(checkout / ".env", source_env)
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    env = _env(target)
    assert env["QDASH_SLACK_BOT_TOKEN"] == "xoxb-legacy"
    # The checkout's setting under the new name wins over the legacy one.
    assert env["QDASH_SLACK_CHANNEL_ID"] == "C-current"
    # Declared empty is a choice too: the legacy channel is not revived.
    assert not env.get("QDASH_SLACK_AGENT_CHANNEL_ID")
    assert "C-agent-legacy" not in (target / ".env").read_text()
    assert not env.get("QDASH_SLACK_WEBHOOK_URL")
    assert not any(key.startswith("SLACK_") for key in env)
    assert "SLACK_BOT_TOKEN to QDASH_SLACK_BOT_TOKEN" in harness.err
    assert "SLACK_CHANNEL_ID to" not in harness.err
    assert "SLACK_AGENT_CHANNEL_ID to" not in harness.err
    assert "dropped SLACK_FORUM_CHANNEL_ID:" in harness.err
    assert "SLACK_AGENT_NOTIFICATION" not in harness.err
    assert "xoxb-legacy" not in harness.err


def test_init_from_copies_a_legacy_backend_yaml_as_plugins_yaml(harness, checkout, tmp_path):
    _write(checkout / ".env", SOURCE_ENV.replace('DEFAULT_BACKEND="qubex_emulator"\n', ""))
    _write(checkout / "config" / "app" / "backend.yaml", "default_backend: qubex_emulator\n")
    _git_status(harness, checkout, "?? config/app/backend.yaml\0")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    plugins = target / "config/app/plugins.yaml"
    assert plugins.read_text() == "default_backend: qubex_emulator\n"
    assert not (target / "config/app/backend.yaml").exists()
    assert _env(target)["DEFAULT_BACKEND"] == "qubex_emulator"
    assert "copied as config/app/plugins.yaml" in harness.err


def test_init_from_keeps_plugins_yaml_over_a_legacy_backend_yaml(harness, checkout, tmp_path):
    _write(checkout / "config.local" / "app" / "backend.yaml", "old: true\n")
    _write(checkout / "config.local" / "app" / "plugins.yaml", "new: true\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    assert (target / "config/app/plugins.yaml").read_text() == "new: true\n"
    assert "copied as config/app/plugins.yaml" not in harness.err


def _override(directory):
    return yaml.safe_load((directory / "compose.override.yaml").read_text())


def _bind(source, target, *, exists=True):
    return {
        "type": "bind",
        "source": str(source),
        "target": target,
        "read_only": True,
        # An existing path must not be created; a missing one must be, explicitly.
        "bind": {"create_host_path": not exists},
    }


QUEL_TARGET = "/root/.config/quelware-client"
FLOWS_TARGET = "/app/qdash/workflow/user_flows"


def test_init_from_writes_no_override_without_host_mounts(harness, checkout, tmp_path):
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    assert not (target / "compose.override.yaml").exists()


def test_init_from_mounts_quelware_credentials_for_qubex(harness, checkout, tmp_path):
    home = tmp_path / "home"
    (home / ".config" / "quelware-client").mkdir(parents=True)
    harness.runtime.environ = {"HOME": str(home)}
    _write(checkout / ".env", SOURCE_ENV.replace('"qubex_emulator"', "qubex"))
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    mount = _bind(home / ".config/quelware-client", QUEL_TARGET)
    assert _override(target) == {"services": {"user-flow-worker": {"volumes": [mount]}}}
    assert (target / "compose.override.yaml").read_text().startswith("# Written by")
    assert f"Created {target / 'compose.override.yaml'}" in harness.out


def test_init_from_skips_missing_default_quelware_credentials(harness, checkout, tmp_path):
    harness.runtime.environ = {"HOME": str(tmp_path / "home")}
    _write(checkout / ".env", SOURCE_ENV.replace('"qubex_emulator"', "qubex"))
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    assert not (target / "compose.override.yaml").exists()


def test_init_from_mounts_a_configured_quelware_path(harness, checkout, tmp_path):
    _write(checkout / ".env", SOURCE_ENV + "QUELWARE_CLIENT_PATH=./quel\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    volumes = _override(target)["services"]["user-flow-worker"]["volumes"]
    # A missing path is left for Compose to create, as the checkout's compose.yaml did.
    assert volumes == [_bind(checkout / "quel", QUEL_TARGET, exists=False)]
    assert "QUELWARE_CLIENT_PATH" not in _env(target)


def test_init_from_mounts_legacy_user_flows_into_the_api(harness, checkout, tmp_path):
    flows = checkout / "src/qdash/workflow/user_flows"
    _write(flows / "__init__.py", "")
    _write(flows / "project-1" / "my_flow.py", "flow = 1\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    mount = _bind(flows, FLOWS_TARGET)
    assert _override(target) == {"services": {"api": {"volumes": [mount]}}}
    assert "imports the saved flows into MongoDB" in harness.err


def test_init_from_ignores_user_flows_with_only_package_markers(harness, checkout, tmp_path):
    _write(checkout / "src/qdash/workflow/user_flows/__init__.py", "")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    assert not (target / "compose.override.yaml").exists()


def test_init_from_dry_run_lists_the_override_and_writes_nothing(harness, checkout, tmp_path):
    _write(checkout / ".env", SOURCE_ENV + "QUELWARE_CLIENT_PATH=/srv/quel\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    argv = ["init", "--from", str(checkout), "--dry-run", "--json", str(target)]
    assert harness(*argv) == 0

    plan = json.loads(harness.out)
    assert str(target / "compose.override.yaml") in plan["files_to_write"]
    assert "tunnel-secret" not in harness.out
    assert not target.exists()


def test_init_from_refuses_to_overwrite_a_compose_override(harness, checkout, tmp_path):
    _write(checkout / ".env", SOURCE_ENV + "QUELWARE_CLIENT_PATH=/srv/quel\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"
    _write(target / "compose.override.yaml", "services: {}\n")

    assert harness("init", "--from", str(checkout), str(target)) == 1

    assert "compose.override.yaml already exists" in harness.err
    assert (target / "compose.override.yaml").read_text() == "services: {}\n"
    assert not (target / ".env").exists()

    assert harness("init", "--from", str(checkout), "--force", str(target)) == 0

    volumes = _override(target)["services"]["user-flow-worker"]["volumes"]
    assert volumes == [_bind("/srv/quel", QUEL_TARGET, exists=False)]


def test_init_from_renames_backend_yaml_per_configuration_layer(harness, checkout, tmp_path):
    _write(checkout / "config" / "app" / "plugins.yaml", "layer: config\n")
    _write(checkout / "config.local" / "app" / "backend.yaml", "layer: override\n")
    _git_status(harness, checkout, " M config/app/plugins.yaml\0")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    # The override layer's legacy file is renamed on its own and still wins.
    assert (target / "config/app/plugins.yaml").read_text() == "layer: override\n"
    assert not (target / "config/app/backend.yaml").exists()
    assert "copied as config/app/plugins.yaml" in harness.err
    assert "merge the two by hand" in harness.err


def test_init_from_writes_mount_paths_with_colons_and_dollars_literally(
    harness, checkout, tmp_path
):
    quel = tmp_path / "quel:$HOME"
    quel.mkdir()
    _write(checkout / ".env", SOURCE_ENV + f"QUELWARE_CLIENT_PATH='{quel}'\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    volume = _override(target)["services"]["user-flow-worker"]["volumes"][0]
    assert volume == _bind(str(quel).replace("$", "$$"), QUEL_TARGET)
    # Compose reads $$ back as a literal $.
    assert volume["source"].replace("$$", "$") == str(quel)


@pytest.mark.parametrize("dangling", [True, False], ids=["dangling", "existing"])
def test_init_from_refuses_a_compose_override_symlink(harness, checkout, tmp_path, dangling):
    outside = tmp_path / "outside.yaml"
    if not dangling:
        outside.write_text("keep: me\n")
    _write(checkout / ".env", SOURCE_ENV + "QUELWARE_CLIENT_PATH=/srv/quel\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"
    target.mkdir()
    (target / "compose.override.yaml").symlink_to(outside)

    assert harness("init", "--from", str(checkout), "--force", str(target)) == 1

    assert "symbolic link" in harness.err
    assert outside.exists() is not dangling
    if not dangling:
        assert outside.read_text() == "keep: me\n"
    assert not (target / ".env").exists()


def test_init_from_refuses_a_compose_override_directory(harness, checkout, tmp_path):
    _write(checkout / ".env", SOURCE_ENV + "QUELWARE_CLIENT_PATH=/srv/quel\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"
    (target / "compose.override.yaml").mkdir(parents=True)

    assert harness("init", "--from", str(checkout), "--force", str(target)) == 1

    assert "is a directory" in harness.err
    assert not (target / ".env").exists()


def test_init_from_skips_a_backend_yaml_next_to_an_unchanged_plugins_yaml(
    harness, checkout, tmp_path
):
    _write(checkout / ".env", SOURCE_ENV.replace('DEFAULT_BACKEND="qubex_emulator"\n', ""))
    _write(checkout / "config" / "app" / "plugins.yaml", "default_backend: qubex\n")
    _write(checkout / "config" / "app" / "backend.yaml", "default_backend: fake\n")
    _git_status(harness, checkout, "?? config/app/backend.yaml\0")
    target = tmp_path / "site"

    assert harness("init", "--from", str(checkout), str(target)) == 0

    # The loader ignored backend.yaml next to plugins.yaml, so it stays ignored.
    assert not (target / "config/app/plugins.yaml").exists()
    assert not (target / "config/app/backend.yaml").exists()
    assert _env(target)["DEFAULT_BACKEND"] == "qubex"
    assert "skipped" in harness.err
    assert "copied as config/app/plugins.yaml" not in harness.err


def _generated_override_then(harness, checkout, tmp_path):
    """Run init --from a checkout that needs host mounts, then make it need none."""
    _write(checkout / ".env", SOURCE_ENV + "QUELWARE_CLIENT_PATH=/srv/quel\n")
    _git_status(harness, checkout, "")
    target = tmp_path / "site"
    assert harness("init", "--from", str(checkout), str(target)) == 0
    assert (target / "compose.override.yaml").exists()
    _write(checkout / ".env", SOURCE_ENV)
    return target


def test_init_from_force_removes_an_override_generated_for_another_checkout(
    harness, checkout, tmp_path
):
    target = _generated_override_then(harness, checkout, tmp_path)

    argv = ["init", "--from", str(checkout), "--force", "--dry-run", str(target)]
    assert harness(*argv) == 0
    assert f"[dry-run] remove {target / 'compose.override.yaml'}" in harness.out
    assert (target / "compose.override.yaml").exists()

    assert harness("init", "--from", str(checkout), "--force", str(target)) == 0

    assert not (target / "compose.override.yaml").exists()


def test_init_from_refuses_a_generated_override_without_force(harness, checkout, tmp_path):
    target = _generated_override_then(harness, checkout, tmp_path)
    before = (target / "compose.override.yaml").read_text()
    # Leave only the override, so the refusal comes from it and not from compose.yaml.
    (target / "compose.yaml").unlink()
    (target / ".env").unlink()

    assert harness("init", "--from", str(checkout), str(target)) == 1

    assert "earlier init --from" in harness.err
    assert (target / "compose.override.yaml").read_text() == before
    assert not (target / ".env").exists()


def test_init_from_keeps_a_handwritten_override_it_does_not_need(harness, checkout, tmp_path):
    _git_status(harness, checkout, "")
    target = tmp_path / "site"
    _write(target / "compose.override.yaml", "services:\n  api:\n    environment: {}\n")

    assert harness("init", "--from", str(checkout), "--force", str(target)) == 0

    assert (target / "compose.override.yaml").read_text() == (
        "services:\n  api:\n    environment: {}\n"
    )


def test_init_from_never_removes_a_linked_override_it_does_not_need(harness, checkout, tmp_path):
    target = _generated_override_then(harness, checkout, tmp_path)
    outside = tmp_path / "outside.yaml"
    (target / "compose.override.yaml").rename(outside)
    (target / "compose.override.yaml").symlink_to(outside)

    assert harness("init", "--from", str(checkout), "--force", str(target)) == 0

    assert (target / "compose.override.yaml").is_symlink()
    assert outside.read_text().startswith("# Written by")
