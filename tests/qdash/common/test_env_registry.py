"""The canonical environment variable registry and its redaction helpers."""

from __future__ import annotations

import pytest

from qdash.common.env_registry import (
    ENV_REGISTRY,
    ENV_VARS,
    REDACTED,
    client_only_env_names,
    is_secret_env,
    legacy_env_names,
    redact_url,
    redact_value,
    worker_resource_defaults,
)


def test_names_are_unique() -> None:
    names = [spec.name for spec in ENV_REGISTRY]
    assert len(names) == len(set(names))
    assert set(ENV_VARS) == set(names)


def test_client_only_variables_are_owned_by_clients() -> None:
    client_only = client_only_env_names()
    assert {"QDASH_BASE_URL", "QDASH_API_TOKEN", "QDASH_PROJECT_ID"} <= client_only
    for name in client_only:
        assert "client" in ENV_VARS[name].owners
        assert not {"api", "worker", "runtime"} & set(ENV_VARS[name].owners)


def test_the_feedback_switch_is_on_by_default_wherever_it_is_read() -> None:
    spec = ENV_VARS["QDASH_MCP_FEEDBACK"]
    assert (spec.default, spec.kind, spec.secret) == ("1", "bool", False)
    assert set(spec.owners) == {"mcp", "agent-runtime", "api"}


def test_the_telemetry_switch_is_on_by_default_for_the_mcp_servers() -> None:
    spec = ENV_VARS["QDASH_MCP_TELEMETRY"]
    assert (spec.default, spec.kind, spec.secret) == ("1", "bool", False)
    assert set(spec.owners) == {"mcp", "agent-runtime"}


@pytest.mark.parametrize(
    "name",
    [
        "MONGO_INITDB_ROOT_PASSWORD",
        "QDASH_ADMIN_PASSWORD",
        "GITHUB_TOKEN",
        "OPENAI_API_KEY",
        "CF_ACCESS_CLIENT_SECRET",
        "QDASH_SLACK_WEBHOOK_URL",
        # Unregistered names are matched by pattern.
        "OPENAI_COMPATIBLE_API_KEY_MYLAB",
        "SOME_SERVICE_TOKEN",
        "AWS_SECRET_ACCESS_KEY",
        "my_password",
    ],
)
def test_secrets_are_detected(name: str) -> None:
    assert is_secret_env(name)
    assert redact_value(name, "plain-secret") == REDACTED


@pytest.mark.parametrize("name", ["MONGO_HOST", "UI_PORT", "QDASH_HOME", "TOKENIZER_MODE"])
def test_ordinary_names_are_not_secrets(name: str) -> None:
    assert not is_secret_env(name)


def test_blank_secret_stays_blank_and_unset_stays_unset() -> None:
    assert redact_value("GITHUB_TOKEN", "") == ""
    assert redact_value("GITHUB_TOKEN", None) is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("http://user:pw@prefect:4200/api", "http://***@prefect:4200/api"),
        ("https://host/hook?token=abc&x=1", "https://host/hook?token=***&x=***"),
        ("root:pw@db:27017", "***@db:27017"),
        ("http://127.0.0.1:4200/api", "http://127.0.0.1:4200/api"),
        ("plain", "plain"),
    ],
)
def test_url_credentials_are_hidden(value: str, expected: str) -> None:
    assert redact_url(value) == expected
    assert redact_value("PREFECT_API_URL", value) == expected


def test_registered_paths_are_not_mistaken_for_urls() -> None:
    assert redact_value("QDASH_LOG_DIR", "/home/me@lab/logs") == "/home/me@lab/logs"


def test_worker_resource_defaults() -> None:
    assert worker_resource_defaults() == {
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
        "QDASH_MONGO_MAX_POOL_SIZE": "10",
    }


def test_legacy_variables_name_a_registered_replacement() -> None:
    legacy = legacy_env_names()
    assert legacy["CONFIG_PATH"] == "QUBEX_CONFIG_PATH"
    assert legacy["UI_PORT"] == "QDASH_PORT"
    assert legacy["QDASH_CONFIG_OVERRIDE_PATH"] == "QDASH_CONFIG_OVERRIDE_DIR"
    for name, replacement in legacy.items():
        assert replacement in ENV_VARS, name
        assert ENV_VARS[replacement].replaced_by is None, name


def test_the_qubex_tree_variable_shares_its_legacy_owners() -> None:
    canonical, legacy = ENV_VARS["QUBEX_CONFIG_PATH"], ENV_VARS["CONFIG_PATH"]
    assert canonical.category == legacy.category == "paths"
    assert canonical.kind == legacy.kind == "path"
    assert canonical.owners == legacy.owners == ("worker", "runtime", "compose", "plugin")
