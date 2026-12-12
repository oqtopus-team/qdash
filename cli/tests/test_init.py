from __future__ import annotations

import json
import stat

import pytest
from conftest import compose_ls

from qdash_cli.domain.env import parse_env
from qdash_cli.infra.github import (
    LATEST_RELEASE_URL,
    RELEASE_COMPOSE_URL_TEMPLATE,
)
from qdash_cli.infra.runner import CommandResult
from qdash_cli.infra.templates import compose_template

RELEASE_COMPOSE = compose_template() + "# from the release\n"


def _mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_init_local_writes_files_with_generated_secrets(harness, tmp_path):
    target = tmp_path / "site"
    assert harness("init", "--local", str(target)) == 0
    assert (target / "compose.yaml").read_text() == compose_template()
    assert _mode(target / ".env") == 0o600
    env = parse_env((target / ".env").read_text())
    assert env["ENV"] == "site"
    assert env["DEFAULT_BACKEND"] == "qubex_emulator"
    assert env["UI_PORT"] == "5714"
    assert env["MONGO_VERSION"] == "9.0.8"
    assert "change-me" not in (target / ".env").read_text()
    secrets = {
        env[k] for k in ("QDASH_ADMIN_PASSWORD", "MONGO_INITDB_ROOT_PASSWORD", "POSTGRES_PASSWORD")
    }
    assert len(secrets) == 3
    for name in ("mongo_data/data/db", "postgres_data", "calib_data", "qubex-config", "config"):
        assert (target / name).is_dir()
    assert f"password: {env['QDASH_ADMIN_PASSWORD']}" in harness.out
    assert f"qdash doctor {target}" in harness.out
    assert f"qdash up {target}" in harness.out


def test_init_keeps_comments_of_env_example(harness, tmp_path):
    assert harness("init", "--local", str(tmp_path)) == 0
    text = (tmp_path / ".env").read_text()
    assert "# MongoDB image tag; required." in text
    assert "# CONFIG_PATH=./qubex-config" in text


def test_init_refuses_to_overwrite(harness, installed):
    before = (installed / ".env").read_text()
    assert harness("init", "--local", str(installed)) == 1
    assert "already exists" in harness.err
    assert "--force" in harness.err
    assert (installed / ".env").read_text() == before


def test_init_force_overwrites_and_tightens_mode(harness, installed):
    before = parse_env((installed / ".env").read_text())
    (installed / ".env").chmod(0o644)
    assert harness("init", "--local", "--force", str(installed)) == 0
    after = parse_env((installed / ".env").read_text())
    assert after["QDASH_ADMIN_PASSWORD"] != before["QDASH_ADMIN_PASSWORD"]
    assert _mode(installed / ".env") == 0o600


def test_init_options_and_profiles(harness, tmp_path):
    code = harness(
        "init",
        "--yes",
        "--backend",
        "qubex",
        "--port",
        "8080",
        "--client-url",
        "https://qdash.example.com",
        "--qdash-version",
        "1.2.3",
        "--profile",
        "tunnel",
        "--profile",
        "agent",
        "--profile",
        "tunnel",
        str(tmp_path),
    )
    assert code == 0
    env = parse_env((tmp_path / ".env").read_text())
    assert env["DEFAULT_BACKEND"] == "qubex"
    assert env["UI_PORT"] == "8080"
    assert env["CLIENT_URL"] == "https://qdash.example.com"
    assert env["QDASH_VERSION"] == "1.2.3"
    assert env["COMPOSE_PROFILES"] == "agent,tunnel"
    assert "TUNNEL_TOKEN" in harness.out
    assert "qubex-config" in harness.out


def test_init_rejects_bad_port(harness, tmp_path):
    assert harness("init", "--yes", "--port", "70000", str(tmp_path)) == 1
    assert "invalid port" in harness.err
    assert not (tmp_path / ".env").exists()


def test_init_rejects_unknown_profile(harness, tmp_path):
    assert harness("init", "--profile", "gpu", str(tmp_path)) == 2


def test_init_interactive_prompts(harness, tmp_path):
    harness.is_tty = True
    harness.input = "lab\nbogus\nqubex_emulator\n0\n9000\n\n2.0.0\nroot-admin\nagent\n"
    assert harness("init", str(tmp_path)) == 0
    env = parse_env((tmp_path / ".env").read_text())
    assert env["ENV"] == "lab"
    assert env["DEFAULT_BACKEND"] == "qubex_emulator"
    assert env["UI_PORT"] == "9000"
    assert env["CLIENT_URL"] == "http://localhost:${UI_PORT}"
    assert env["QDASH_VERSION"] == "2.0.0"
    assert env["QDASH_ADMIN_USERNAME"] == "root-admin"
    assert env["COMPOSE_PROFILES"] == "agent"
    assert "choose one of" in harness.err
    assert "between 1 and 65535" in harness.err


def test_init_skips_prompts_without_tty(harness, tmp_path):
    assert harness("init", str(tmp_path)) == 0
    assert parse_env((tmp_path / ".env").read_text())["DEFAULT_BACKEND"] == "qubex"


def test_init_name_option_and_env_alias(harness, tmp_path):
    assert harness("init", "--local", "--name", "lab-a", str(tmp_path / "a")) == 0
    assert parse_env((tmp_path / "a" / ".env").read_text())["ENV"] == "lab-a"
    assert harness("init", "--local", "--env", "lab-b", str(tmp_path / "b")) == 0
    assert parse_env((tmp_path / "b" / ".env").read_text())["ENV"] == "lab-b"
    assert "Compose project (ENV): lab-b" in harness.out


def test_init_rejects_invalid_name(harness, tmp_path):
    assert harness("init", "--local", "--name", "Lab A", str(tmp_path)) == 1
    assert "invalid --name 'Lab A'" in harness.err
    assert not (tmp_path / ".env").exists()


def test_init_derives_name_from_directory(harness, tmp_path):
    assert harness("init", "--local", str(tmp_path / "QDash Lab.2")) == 0
    assert parse_env((tmp_path / "QDash Lab.2" / ".env").read_text())["ENV"] == "qdash-lab-2"


def test_init_falls_back_when_directory_name_is_unusable(harness, tmp_path):
    assert harness("init", "--local", str(tmp_path / "..." / "___")) == 0
    assert parse_env((tmp_path / "..." / "___" / ".env").read_text())["ENV"] == "qdash-local"


def test_init_in_current_directory_uses_default_name(harness, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert harness("init", "--yes") == 0
    assert parse_env((tmp_path / ".env").read_text())["ENV"] == "qdash"
    assert harness("init", "--local", "--force") == 0
    assert parse_env((tmp_path / ".env").read_text())["ENV"] == "qdash-local"


def test_init_picks_next_free_port(harness, tmp_path):
    busy = {5714, 5715}
    harness.runtime.port_in_use = lambda port: port in busy
    assert harness("init", "--local", str(tmp_path)) == 0
    assert parse_env((tmp_path / ".env").read_text())["UI_PORT"] == "5716"
    assert "Port 5714 was busy, so UI_PORT is 5716." in harness.out


def test_init_keeps_default_port_when_free(harness, tmp_path):
    assert harness("init", "--local", str(tmp_path)) == 0
    assert parse_env((tmp_path / ".env").read_text())["UI_PORT"] == "5714"
    assert "was busy" not in harness.out


def test_init_warns_when_every_scanned_port_is_busy(harness, tmp_path):
    harness.runtime.port_in_use = lambda _port: True
    assert harness("init", "--local", str(tmp_path)) == 0
    assert parse_env((tmp_path / ".env").read_text())["UI_PORT"] == "5714"
    assert "5714-5813 are all in use" in harness.err


def test_init_explicit_busy_port_warns_but_succeeds(harness, tmp_path):
    harness.runtime.port_in_use = lambda port: port == 8080
    assert harness("init", "--local", "--port", "8080", str(tmp_path)) == 0
    assert parse_env((tmp_path / ".env").read_text())["UI_PORT"] == "8080"
    assert "warning: port 8080 is in use" in harness.err


def test_init_fails_when_name_belongs_to_another_directory(harness, tmp_path):
    other = tmp_path / "other" / "compose.yaml"
    harness.runner.results[("docker", "compose", "ls")] = compose_ls(("site", "running(9)", other))
    target = tmp_path / "site"
    assert harness("init", "--local", str(target)) == 1
    assert f"Compose project 'site' already exists for {other.parent}" in harness.err
    assert "--name <unique-name>" in harness.err
    assert not (target / ".env").exists()
    assert harness("init", "--local", "--name", "site-2", str(target)) == 0


def test_init_force_allows_own_existing_project(harness, installed):
    harness.runner.results[("docker", "compose", "ls")] = compose_ls(
        ("site", "running(9)", installed / "compose.yaml")
    )
    assert harness("init", "--local", "--force", str(installed)) == 0


def test_init_skips_collision_check_without_docker(harness, tmp_path):
    harness.runner.programs.clear()
    assert harness("init", "--local", str(tmp_path)) == 0
    assert harness.runner.calls == []


def test_init_interactive_rejects_invalid_name(harness, tmp_path):
    harness.is_tty = True
    harness.input = "Bad Name\nlab\n\n\n\n\n\n\n"
    assert harness("init", str(tmp_path / "x")) == 0
    assert parse_env((tmp_path / "x" / ".env").read_text())["ENV"] == "lab"
    assert "lowercase letters" in harness.err


def test_init_refuses_name_registered_without_config_files(harness, tmp_path):
    harness.runner.results[("docker", "compose", "ls")] = CommandResult(
        0, json.dumps([{"Name": "site", "Status": "exited(1)", "ConfigFiles": ""}])
    )
    assert harness("init", "--local", str(tmp_path / "site")) == 1
    assert "Docker reports no Compose file for it" in harness.err
    assert "--name <unique-name>" in harness.err


def test_init_rejects_name_with_trailing_newline(harness, tmp_path):
    assert harness("init", "--local", "--name", "lab\n", str(tmp_path)) == 1
    assert "invalid --name" in harness.err


def test_init_pins_the_latest_release_and_its_compose(harness, web, tmp_path):
    web.documents[LATEST_RELEASE_URL] = {"tag_name": "v1.4.0"}
    web.texts[RELEASE_COMPOSE_URL_TEMPLATE.format(ref="v1.4.0")] = RELEASE_COMPOSE
    target = tmp_path / "site"
    assert harness("init", "--local", str(target)) == 0
    assert parse_env((target / ".env").read_text())["QDASH_VERSION"] == "1.4.0"
    assert (target / "compose.yaml").read_text() == RELEASE_COMPOSE
    assert "Image tag: 1.4.0" in harness.out


def test_init_offline_writes_latest_and_the_bundled_compose_with_warnings(harness, web, tmp_path):
    web.texts.clear()
    target = tmp_path / "site"
    assert harness("init", "--local", str(target)) == 0
    assert parse_env((target / ".env").read_text())["QDASH_VERSION"] == "latest"
    assert (target / "compose.yaml").read_text() == compose_template()
    assert LATEST_RELEASE_URL in web.requests
    assert "warning: cannot find the latest QDash release on GitHub" in harness.err
    assert "warning: cannot fetch compose.yaml for QDash latest from GitHub" in harness.err


def test_init_json_reports_both_offline_warnings(harness, web, tmp_path):
    web.texts.clear()
    assert harness("init", "--local", "--json", str(tmp_path / "site")) == 0
    warnings = json.loads(harness.out)["warnings"]
    assert any("cannot find the latest QDash release" in w for w in warnings)
    assert any("cannot fetch compose.yaml for QDash latest" in w for w in warnings)


def test_init_drops_a_leading_v_from_the_version(harness, web, tmp_path):
    web.requests.clear()
    target = tmp_path / "site"
    assert harness("init", "--local", "--qdash-version", "v1.2.3", str(target)) == 0
    assert parse_env((target / ".env").read_text())["QDASH_VERSION"] == "1.2.3"
    assert RELEASE_COMPOSE_URL_TEMPLATE.format(ref="v1.2.3") in web.requests
    assert "warning:" not in harness.err


def test_init_interactive_version_drops_a_leading_v(harness, tmp_path):
    harness.is_tty = True
    harness.input = "\n\n\n\nv1.2.3\n\n\n"
    target = tmp_path / "site"
    assert harness("init", str(target)) == 0
    assert parse_env((target / ".env").read_text())["QDASH_VERSION"] == "1.2.3"


def test_init_does_not_pin_a_release_tag_that_is_not_a_plain_version(harness, web, tmp_path):
    web.documents[LATEST_RELEASE_URL] = {"tag_name": "v1.4.0-rc1"}
    target = tmp_path / "site"
    assert harness("init", "--local", str(target)) == 0
    assert parse_env((target / ".env").read_text())["QDASH_VERSION"] == "latest"


def test_init_explicit_version_fetches_that_releases_compose(harness, web, tmp_path):
    web.texts[RELEASE_COMPOSE_URL_TEMPLATE.format(ref="v1.2.3")] = RELEASE_COMPOSE
    target = tmp_path / "site"
    assert harness("init", "--local", "--qdash-version", "1.2.3", str(target)) == 0
    assert (target / "compose.yaml").read_text() == RELEASE_COMPOSE
    assert LATEST_RELEASE_URL not in web.requests


def test_init_ignores_a_fetched_compose_that_is_not_qdashs(harness, web, tmp_path):
    web.texts[RELEASE_COMPOSE_URL_TEMPLATE.format(ref="v1.2.3")] = "services: {}\n"
    target = tmp_path / "site"
    assert harness("init", "--local", "--qdash-version", "1.2.3", str(target)) == 0
    assert (target / "compose.yaml").read_text() == compose_template()
    assert "warning: cannot fetch compose.yaml for QDash 1.2.3 from GitHub" in harness.err


def test_init_dry_run_json_shows_the_pinned_release(harness, web, tmp_path):
    web.documents[LATEST_RELEASE_URL] = {"tag_name": "v1.4.0"}
    target = tmp_path / "site"
    assert harness("init", "--local", "--dry-run", "--json", str(target)) == 0
    assert json.loads(harness.out)["qdash_version"] == "1.4.0"
    assert not target.exists()
    assert not any("compose.yaml" in url for url in web.requests)


@pytest.mark.parametrize("compose_online", [True, False])
def test_init_interactive_accepting_the_latest_fallback_warns(
    harness, web, tmp_path, compose_online
):
    if not compose_online:
        web.texts.clear()
    harness.is_tty = True
    harness.input = "\n\n\n\n\n\n\n"
    target = tmp_path / "site"
    assert harness("init", str(target)) == 0
    assert parse_env((target / ".env").read_text())["QDASH_VERSION"] == "latest"
    assert "warning: cannot find the latest QDash release on GitHub" in harness.err
    fetched_compose = "warning: cannot fetch compose.yaml" not in harness.err
    assert fetched_compose is compose_online


def test_init_interactive_accepting_a_found_release_does_not_warn(harness, web, tmp_path):
    web.documents[LATEST_RELEASE_URL] = {"tag_name": "v1.4.0"}
    web.texts[RELEASE_COMPOSE_URL_TEMPLATE.format(ref="v1.4.0")] = RELEASE_COMPOSE
    harness.is_tty = True
    harness.input = "\n\n\n\n\n\n\n"
    target = tmp_path / "site"
    assert harness("init", str(target)) == 0
    assert parse_env((target / ".env").read_text())["QDASH_VERSION"] == "1.4.0"
    assert "warning:" not in harness.err
    assert web.requests.count(LATEST_RELEASE_URL) == 1


def test_init_interactive_typed_version_does_not_warn(harness, tmp_path):
    harness.is_tty = True
    harness.input = "\n\n\n\n1.2.3\n\n\n"
    target = tmp_path / "site"
    assert harness("init", str(target)) == 0
    assert parse_env((target / ".env").read_text())["QDASH_VERSION"] == "1.2.3"
    assert "warning:" not in harness.err
