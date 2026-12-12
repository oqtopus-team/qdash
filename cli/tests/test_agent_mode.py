"""``--json`` and ``--non-interactive``: one JSON document on stdout, structured errors on
stderr, no secrets, and no prompt ever waiting on stdin."""

from __future__ import annotations

import json

import pytest

from qdash_cli.domain.env import parse_env
from qdash_cli.infra.runner import CommandResult

LATEST = "https://api.github.com/repos/oqtopus-team/qdash/releases/latest"


def _doc(harness):
    return json.loads(harness.out)


def _password(path):
    return parse_env((path / ".env").read_text())["QDASH_ADMIN_PASSWORD"]


def test_init_json_names_the_env_instead_of_the_password(harness, tmp_path):
    target = tmp_path / "site"
    assert harness("init", "--local", "--json", str(target)) == 0
    document = _doc(harness)
    assert document["env_name"] == "site"
    assert "admin_password" not in document
    assert document["admin_password_stored_in"] == str(target / ".env")
    assert _password(target) not in harness.out + harness.err


def test_init_dry_run_writes_nothing(harness, tmp_path):
    target = tmp_path / "site"
    assert harness("init", "--local", "--dry-run", str(target)) == 0
    assert not target.exists()
    assert f"[dry-run] write {target / '.env'} (mode 600)" in harness.out
    assert "Passwords are generated" in harness.out


def test_init_dry_run_json_is_a_secret_free_plan(harness, tmp_path):
    target = tmp_path / "site"
    assert harness("init", "--local", "--dry-run", "--json", "--port", "9000", str(target)) == 0
    assert not target.exists()
    plan = _doc(harness)
    assert plan["ui_port"] == 9000
    assert plan["port_was_auto_selected"] is False
    assert plan["files_to_write"] == [str(target / "compose.yaml"), str(target / ".env")]
    assert str(target / "mongo_data" / "data" / "db") in plan["directories_to_create"]
    assert "password" not in harness.out.lower()


def test_init_dry_run_reports_preserved_keys_without_values(harness, installed):
    (installed / "mongo_data" / "data" / "db" / "WiredTiger").write_text("data")
    secret = parse_env((installed / ".env").read_text())["MONGO_INITDB_ROOT_PASSWORD"]
    assert harness("init", "--local", "--force", "--dry-run", "--json", str(installed)) == 0
    plan = _doc(harness)
    assert "MONGO_INITDB_ROOT_PASSWORD" in plan["preserved_keys"]
    assert secret not in harness.out


def test_json_error_is_a_document_on_stderr(harness, installed):
    assert harness("init", "--local", "--json", str(installed)) == 1
    assert harness.out == ""
    error = json.loads(harness.err)
    assert error["exit_code"] == 1
    assert "already exists" in error["error"]


@pytest.mark.parametrize(
    "argv",
    [
        ("doctor", "--json"),
        ("up", "--json"),
        ("down", "--json"),
        ("backup", "--json"),
        ("backup", "--dry-run", "--json"),
        ("upgrade", "--to", "1.2.3", "--json"),
        ("upgrade", "--to", "1.2.3", "--dry-run", "--json"),
    ],
)
def test_every_command_prints_only_json(harness, installed, argv):
    assert harness(*argv, str(installed)) == 0
    document = _doc(harness)
    assert isinstance(document, dict)
    assert "Dumping" not in harness.out
    assert "Waiting" not in harness.out


def test_ls_json_is_an_array(harness, installed):
    assert harness("ls", "--json") == 0
    assert _doc(harness) == []


def test_up_json_reports_failure_and_exit_status(harness, installed):
    harness.runner.results[("docker", "compose", "up")] = CommandResult(17)
    assert harness("up", "--json", str(installed)) == 17
    document = _doc(harness)
    assert document["exit_code"] == 17
    assert "exit status 17" in document["failure"]["reason"]


def test_status_json_parses_compose_ps(harness, installed):
    ps = [
        {
            "Name": "site-api-1",
            "Service": "api",
            "State": "running",
            "Health": "healthy",
            "Status": "Up 2 minutes (healthy)",
            "Publishers": [{"PublishedPort": 0, "TargetPort": 5715}],
        },
        {
            "Name": "site-caddy-1",
            "Service": "caddy",
            "State": "running",
            "Health": "",
            "Status": "Up 2 minutes",
            "Publishers": [{"PublishedPort": 5714}, {"PublishedPort": 5714}],
        },
    ]
    # NDJSON, as current Compose releases print it.
    harness.runner.results[("docker", "compose", "ps")] = CommandResult(
        0, "\n".join(json.dumps(entry) for entry in ps)
    )
    assert harness("status", "--json", str(installed)) == 0
    document = _doc(harness)
    assert document["project"] == "site"
    assert [s["service"] for s in document["services"]] == ["api", "caddy"]
    assert document["services"][0]["published_ports"] == []
    assert document["services"][1]["published_ports"] == [5714]
    assert ["docker", "compose", "-p", "site", "ps", "--all", "--format", "json"] in (
        harness.runner.raw_argvs()
    )
    assert all(call.kind == "run" for call in harness.runner.calls)


def test_status_json_fails_on_unreadable_output(harness, installed):
    harness.runner.results[("docker", "compose", "ps")] = CommandResult(0, "NAME IMAGE\n")
    assert harness("status", "--json", str(installed)) == 1
    assert "not JSON" in json.loads(harness.err)["error"]


def test_json_mode_never_prompts_on_a_terminal(harness, tmp_path):
    harness.is_tty = True
    assert harness("init", "--json", str(tmp_path / "site")) == 0
    assert _doc(harness)["backend"] == "qubex"
    assert harness.err == ""


@pytest.mark.parametrize("flag", ["--non-interactive", "--yes"])
def test_init_non_interactive_never_prompts_on_a_terminal(harness, tmp_path, flag):
    harness.is_tty = True
    # Answers on stdin that a prompt would consume and turn into another backend.
    harness.input = "lab\nqubex_emulator\n"
    assert harness("init", flag, str(tmp_path / "site")) == 0
    env = parse_env((tmp_path / "site" / ".env").read_text())
    assert env["DEFAULT_BACKEND"] == "qubex"
    assert env["ENV"] == "site"
    assert "Compose project name (ENV" not in harness.out + harness.err


def test_init_interactive_with_closed_stdin_fails_instead_of_hanging(harness, tmp_path):
    harness.is_tty = True
    assert harness("init", str(tmp_path / "site")) == 1
    assert "--non-interactive" in harness.err


def test_upgrade_discovers_the_latest_release(harness, installed, web):
    web.documents[LATEST] = {"tag_name": "v1.4.0"}
    assert harness("upgrade", "--non-interactive", "--json", "--no-wait", str(installed)) == 0
    document = _doc(harness)
    assert document["plan"]["target_version"] == "1.4.0"
    assert document["plan"]["target_discovered"] is True
    assert parse_env((installed / ".env").read_text())["QDASH_VERSION"] == "1.4.0"


def test_upgrade_discovered_release_asks_first_and_decline_changes_nothing(harness, installed, web):
    web.documents[LATEST] = {"tag_name": "v1.4.0"}
    harness.is_tty = True
    harness.input = "n\n"
    before = (installed / ".env").read_text()
    assert harness("upgrade", str(installed)) == 0
    assert "to the latest release 1.4.0?" in harness.err
    assert "Upgrade cancelled" in harness.out
    assert (installed / ".env").read_text() == before
    assert harness.runner.calls == []


def test_upgrade_discovered_release_proceeds_on_yes(harness, installed, web):
    web.documents[LATEST] = {"tag_name": "1.4.0"}
    harness.is_tty = True
    harness.input = "y\n"
    assert harness("upgrade", "--skip-backup", "--no-wait", str(installed)) == 0
    assert parse_env((installed / ".env").read_text())["QDASH_VERSION"] == "1.4.0"
    assert "Upgraded QDash from latest to 1.4.0." in harness.out


@pytest.mark.parametrize("flag", ["--non-interactive", "--yes"])
def test_upgrade_non_interactive_does_not_ask(harness, installed, web, flag):
    web.documents[LATEST] = {"tag_name": "v1.4.0"}
    harness.is_tty = True
    assert harness("upgrade", flag, "--skip-backup", "--no-wait", str(installed)) == 0
    assert "?" not in harness.err


def test_upgrade_explicit_to_does_not_ask_or_query_github(harness, installed, web):
    web.requests.clear()
    harness.is_tty = True
    assert harness("upgrade", "--to", "1.2.3", "--skip-backup", "--no-wait", str(installed)) == 0
    assert LATEST not in web.requests


@pytest.mark.parametrize("document", [{"tag_name": "v"}, {"message": "Not Found"}, ["x"]])
def test_upgrade_rejects_a_release_without_a_usable_tag(harness, installed, web, document):
    web.documents[LATEST] = document
    assert harness("upgrade", "--json", str(installed)) == 1
    assert "--to <VERSION>" in json.loads(harness.err)["error"]


def test_upgrade_rejects_a_release_tag_that_is_not_an_image_tag(harness, installed, web):
    web.documents[LATEST] = {"tag_name": "v1.4.0 beta"}
    assert harness("upgrade", str(installed)) == 1
    assert "not an image tag" in harness.err
