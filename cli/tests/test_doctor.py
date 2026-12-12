from __future__ import annotations

import json
import os
import re

import pytest
from conftest import compose_ls

from qdash_cli.domain.env import update_env_text
from qdash_cli.infra.runner import CommandResult


def _set(installed, **values):
    path = installed / ".env"
    path.write_text(update_env_text(path.read_text(), values))


def _checks(harness, *argv):
    code = harness("doctor", "--json", *argv)
    return code, {check["name"]: check for check in json.loads(harness.out)["checks"]}


def test_doctor_passes_on_fresh_local_install(harness, installed):
    harness.runner.results[("docker", "info")] = CommandResult(0, "29.0.0\n")
    harness.runner.results[("docker", "compose", "version")] = CommandResult(0, "2.40.0\n")
    code, checks = _checks(harness, str(installed))
    assert code == 0
    assert {c["status"] for c in checks.values()} == {"ok"}
    assert checks["docker daemon"]["detail"] == "server 29.0.0"
    assert checks["MONGO_VERSION"]["detail"] == "9.0.8"
    assert "CONFIG_PATH" not in checks


def test_doctor_table_output(harness, installed):
    assert harness("doctor", str(installed)) == 0
    assert re.search(r"^OK +secrets +no change-me placeholders$", harness.out, re.MULTILINE)
    assert "All checks passed." in harness.out


def test_doctor_fails_on_change_me_without_leaking_secrets(harness, installed):
    _set(installed, POSTGRES_PASSWORD="change-me")
    code, checks = _checks(harness, str(installed))
    assert code == 1
    assert checks["secrets"]["status"] == "fail"
    assert "POSTGRES_PASSWORD" in checks["secrets"]["detail"]
    admin = [
        line
        for line in (installed / ".env").read_text().splitlines()
        if line.startswith("QDASH_ADMIN_PASSWORD=")
    ]
    assert admin[0].split("=", 1)[1] not in harness.out


def test_doctor_requires_tunnel_token(harness, installed):
    _set(installed, COMPOSE_PROFILES="tunnel")
    code, checks = _checks(harness, str(installed))
    assert code == 1
    assert checks["tunnel profile"]["status"] == "fail"


def test_doctor_requires_ai_setting_for_agent(harness, installed):
    _set(installed, COMPOSE_PROFILES="agent")
    assert _checks(harness, str(installed))[1]["agent profile"]["status"] == "fail"


def test_doctor_accepts_ai_setting_for_agent(harness, installed):
    _set(installed, COMPOSE_PROFILES="agent", ANTHROPIC_API_KEY="sk-test")
    assert _checks(harness, str(installed))[1]["agent profile"]["status"] == "ok"


def test_doctor_reports_missing_mongo_version_and_bad_port(harness, installed):
    _set(installed, MONGO_VERSION="", UI_PORT="http")
    code, checks = _checks(harness, str(installed))
    assert code == 1
    assert checks["MONGO_VERSION"]["status"] == "fail"
    assert checks["UI_PORT"]["status"] == "fail"


def test_doctor_busy_port_without_docker_daemon_warns_and_strict_fails(harness, installed):
    harness.runner.results[("docker", "info")] = CommandResult(1)
    harness.runtime.port_in_use = lambda port: port == 5714
    checks = _checks(harness, str(installed))[1]
    assert checks["UI_PORT"]["status"] == "warn"
    assert "owner is unknown" in checks["UI_PORT"]["detail"]
    assert ["docker", "compose", "ls", "--all", "--format", "json"] not in harness.runner.argvs()
    harness.reset()
    harness.runner.results[("docker", "info")] = CommandResult(0, "29\n")
    harness.runner.results[("docker", "compose", "ls")] = CommandResult(1)
    code, checks = _checks(harness, "--strict", str(installed))
    assert checks["UI_PORT"]["status"] == "warn"
    assert code == 1


def test_doctor_warns_on_readable_env(harness, installed):
    (installed / ".env").chmod(0o644)
    assert _checks(harness, str(installed))[1][".env permissions"]["status"] == "warn"


def test_doctor_checks_qubex_config(harness, installed):
    _set(installed, DEFAULT_BACKEND="qubex")
    assert _checks(harness, str(installed))[1]["CONFIG_PATH"]["status"] == "warn"
    (installed / "qubex-config" / "system.yaml").write_text("{}")
    harness.reset()
    assert _checks(harness, str(installed))[1]["CONFIG_PATH"]["status"] == "ok"
    _set(installed, CONFIG_PATH="./missing")
    harness.reset()
    assert _checks(harness, str(installed))[1]["CONFIG_PATH"]["status"] == "fail"


def test_doctor_without_docker(harness, tmp_path):
    harness.runner.programs.clear()
    code, checks = _checks(harness, str(tmp_path))
    assert code == 1
    assert checks["docker"]["status"] == "fail"
    assert checks["compose.yaml"]["status"] == "fail"
    assert checks[".env"]["status"] == "fail"
    assert harness.runner.calls == []


def test_doctor_reports_unreachable_daemon(harness, installed):
    harness.runner.results[("docker", "info")] = CommandResult(1, stderr="Cannot connect")
    assert _checks(harness, str(installed))[1]["docker daemon"]["status"] == "fail"


def test_doctor_runs_compose_config(harness, installed):
    harness.runner.results[("docker", "compose", "config")] = CommandResult(
        1, stderr='WARN x\nunexpected character "s3cret" in variable name\n'
    )
    code, checks = _checks(harness, str(installed))
    assert code == 1
    # Compose's own message can quote .env text such as a secret, so it is not repeated.
    assert checks["compose config"]["detail"] == (
        "compose.yaml or .env failed validation; run 'docker compose config' locally to inspect"
    )
    assert "s3cret" not in harness.out
    assert ["docker", "compose", "-p", "site", "config", "--quiet"] in harness.runner.raw_argvs()


def test_doctor_env_name_ok(harness, installed):
    checks = _checks(harness, str(installed))[1]
    assert checks["ENV"] == {"name": "ENV", "status": "ok", "detail": "Compose project 'site'"}


def test_doctor_rejects_invalid_env_name(harness, installed):
    _set(installed, ENV="My Lab")
    code, checks = _checks(harness, str(installed))
    assert code == 1
    assert checks["ENV"]["status"] == "fail"
    assert "not a valid Compose project name" in checks["ENV"]["detail"]


def test_doctor_empty_env_uses_compose_default(harness, installed):
    _set(installed, ENV="")
    assert _checks(harness, str(installed))[1]["ENV"]["detail"] == "Compose project 'qdash'"


def test_doctor_fails_when_env_name_is_registered_elsewhere(harness, installed, tmp_path):
    other = tmp_path / "other" / "compose.yaml"
    harness.runner.results[("docker", "compose", "ls")] = compose_ls(("site", "exited(3)", other))
    code, checks = _checks(harness, str(installed))
    assert code == 1
    assert checks["ENV"]["detail"] == (
        f"Compose project 'site' is already registered at {other.parent}; set a unique ENV in .env"
    )


def test_doctor_accepts_own_registered_project(harness, installed):
    harness.runner.results[("docker", "compose", "ls")] = compose_ls(
        ("site", "running(9)", installed / "compose.yaml")
    )
    assert _checks(harness, str(installed))[1]["ENV"]["status"] == "ok"


def _running_here(harness, installed, port_output=None):
    harness.runtime.port_in_use = lambda port: port == 5714
    harness.runner.results[("docker", "compose", "ls")] = compose_ls(
        ("site", "running(9)", installed / "compose.yaml")
    )
    if port_output is not None:
        harness.runner.results[("docker", "compose", "port")] = port_output


@pytest.mark.parametrize(
    "published", ["0.0.0.0:5714\n", "[::]:5714\n", "0.0.0.0:5714\n[::]:5714\n"]
)
def test_doctor_port_used_by_this_running_installation(harness, installed, published):
    _running_here(harness, installed, CommandResult(0, published))
    code, checks = _checks(harness, "--strict", str(installed))
    assert code == 0
    assert checks["UI_PORT"] == {
        "name": "UI_PORT",
        "status": "ok",
        "detail": "port 5714 is in use by this installation",
    }
    assert ["docker", "compose", "port", "caddy", "80"] in harness.runner.argvs()


def test_doctor_port_used_by_something_else(harness, installed, tmp_path):
    harness.runtime.port_in_use = lambda port: port == 5714
    harness.runner.results[("docker", "compose", "ls")] = compose_ls(
        ("site", "exited(9)", installed / "compose.yaml"),
        ("other", "running(9)", tmp_path / "other" / "compose.yaml"),
    )
    code, checks = _checks(harness, str(installed))
    assert code == 1
    assert checks["UI_PORT"]["status"] == "fail"
    assert "in use by another process or installation" in checks["UI_PORT"]["detail"]


@pytest.mark.parametrize("published", ["0.0.0.0:8080\n", "", "\n"])
def test_doctor_running_installation_publishing_another_port_fails(harness, installed, published):
    _running_here(harness, installed, CommandResult(0, published))
    code, checks = _checks(harness, str(installed))
    assert code == 1
    assert checks["UI_PORT"]["status"] == "fail"
    assert "in use by another process or installation" in checks["UI_PORT"]["detail"]


def test_doctor_running_installation_port_unconfirmed_warns(harness, installed):
    _running_here(harness, installed, CommandResult(1, stderr="no container found"))
    checks = _checks(harness, str(installed))[1]
    assert checks["UI_PORT"]["status"] == "warn"
    assert "could not confirm" in checks["UI_PORT"]["detail"]


def test_doctor_env_registered_without_config_files_warns(harness, installed):
    harness.runner.results[("docker", "compose", "ls")] = CommandResult(
        0, json.dumps([{"Name": "site", "Status": "running(1)", "ConfigFiles": ""}])
    )
    code, checks = _checks(harness, str(installed))
    assert code == 0
    assert checks["ENV"]["status"] == "warn"
    assert "cannot tell whether it is this installation" in checks["ENV"]["detail"]


def test_doctor_malformed_compose_ls_does_not_claim_ownership(harness, installed):
    harness.runtime.port_in_use = lambda port: port == 5714
    harness.runner.results[("docker", "compose", "ls")] = CommandResult(0, "not json")
    checks = _checks(harness, str(installed))[1]
    assert checks["ENV"]["status"] == "ok"
    assert checks["UI_PORT"]["status"] == "warn"


def _override(installed, relative, text):
    path = installed / "config" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_doctor_accepts_valid_config_overrides(harness, installed):
    _override(installed, "app/settings.yaml", "ui:\n  theme: dark\n")
    _override(installed, "domain/topologies/lab.yml", "id: lab\n")
    _override(installed, "app/workflow.yaml", "")
    _, checks = _checks(harness, str(installed))
    assert checks["config overrides"]["status"] == "ok"
    assert "(3 YAML file(s))" in checks["config overrides"]["detail"]


def test_doctor_warns_when_the_override_dir_is_missing(harness, installed):
    (installed / "config").rmdir()
    code, checks = _checks(harness, str(installed))
    assert code == 0
    assert checks["config overrides"]["status"] == "warn"
    assert "owned by root" in checks["config overrides"]["detail"]


def test_doctor_follows_qdash_config_override_path(harness, installed, tmp_path):
    custom = tmp_path / "site-config"
    custom.mkdir()
    _set(installed, QDASH_CONFIG_OVERRIDE_PATH=str(custom))
    _, checks = _checks(harness, str(installed))
    assert checks["config overrides"]["detail"].startswith(str(custom))


def test_doctor_checks_the_override_dir_a_shell_export_names(harness, installed, tmp_path):
    exported = tmp_path / "exported-config"
    exported.mkdir()
    harness.runtime.environ = {"QDASH_CONFIG_OVERRIDE_PATH": str(exported)}
    _, checks = _checks(harness, str(installed))
    assert checks["config overrides"]["detail"].startswith(str(exported))


def test_doctor_fails_on_invalid_override_yaml_without_quoting_it(harness, installed):
    _override(installed, "agent/chat.yaml", "chat_models: [\n  api_key: s3cret-value\n")
    code, checks = _checks(harness, str(installed))
    assert code == 1
    detail = checks["config overrides"]["detail"]
    assert checks["config overrides"]["status"] == "fail"
    assert detail.startswith("agent/chat.yaml: invalid YAML at line ")
    assert "s3cret-value" not in harness.out


@pytest.mark.parametrize(
    "relative",
    [
        "app/plugins.yaml",
        "app/settings.yaml",
        "app/workflow.yaml",
        "domain/metrics.yaml",
        "agent/config.yaml",
        "agent/chat.yaml",
        "agent/evaluation.yaml",
        "agent/classifier.yaml",
    ],
)
def test_doctor_fails_on_a_non_mapping_settings_override(harness, installed, relative):
    _override(installed, relative, "- qubex\n")
    code, checks = _checks(harness, str(installed))
    assert code == 1
    assert (
        f"{relative}: must hold a mapping of settings, not a list"
        in (checks["config overrides"]["detail"])
    )


def test_doctor_allows_a_list_root_in_other_override_files(harness, installed):
    _override(installed, "agent/notes.yaml", "- one\n")
    _, checks = _checks(harness, str(installed))
    assert checks["config overrides"]["status"] == "ok"


def test_doctor_fails_on_an_invalid_yaml_value_without_quoting_it(harness, installed):
    # PyYAML raises ValueError, not YAMLError, for a date it cannot build.
    _override(installed, "app/settings.yaml", "token: s3cret-value\nsince: 2026-99-99\n")
    code, checks = _checks(harness, str(installed))
    assert code == 1
    assert checks["config overrides"]["status"] == "fail"
    assert checks["config overrides"]["detail"] == "app/settings.yaml: invalid YAML value"
    assert "s3cret-value" not in harness.out


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read a directory without permissions")
def test_doctor_fails_when_an_override_directory_cannot_be_read(harness, installed):
    _override(installed, "agent/chat.yaml", "- not a mapping\n")
    locked = installed / "config" / "agent"
    locked.chmod(0)
    try:
        code, checks = _checks(harness, str(installed))
    finally:
        locked.chmod(0o755)
    assert code == 1
    assert checks["config overrides"]["status"] == "fail"
    assert checks["config overrides"]["detail"].startswith(f"cannot read {locked}")


def test_doctor_fails_on_a_legacy_backend_yaml_override(harness, installed):
    _override(installed, "app/backend.yaml", "default_backend: qubex\n")
    code, checks = _checks(harness, str(installed))
    assert code == 1
    assert "rename it to app/plugins.yaml" in checks["config overrides"]["detail"]
    _override(installed, "app/plugins.yaml", "default_backend: qubex\n")
    harness.reset()
    _, checks = _checks(harness, str(installed))
    assert checks["config overrides"]["status"] == "ok"


def test_doctor_warns_about_copilot_config_path(harness, installed):
    _set(installed, COPILOT_CONFIG_PATH="/app/config/copilot/config.yaml")
    code, checks = _checks(harness, str(installed))
    assert code == 0
    assert checks["COPILOT_CONFIG_PATH"]["status"] == "warn"
    assert "AGENT_CONFIG_PATH" in checks["COPILOT_CONFIG_PATH"]["detail"]
