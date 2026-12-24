"""Plugin failures reach logs and reports without the config values they may quote."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.plugins import (
    PluginConfigError,
    PluginImportError,
    PluginRegistrationError,
    collect_plugin_diagnostics,
    describe_error,
    discover_plugins_with_errors,
    emit_event,
    format_plugin_list,
    iter_hook_specs,
    load_plugin_config,
    register_plugin,
)
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    HookSpec,
    PluginCompatibilityError,
    PluginSpec,
    TaskCompletedEvent,
)
from qdash.plugin_sdk.compatibility import parse_semver

if TYPE_CHECKING:
    from tests.qdash.common.plugins.conftest import PluginEnv

# Stands in for a webhook URL or token in a plugin's config.
CONFIG_VALUE = "lab-config-value-7f3a"

PLUGIN = """
from pydantic import BaseModel, field_validator

from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, PluginSpec


class StrictConfig(BaseModel):
    timeout_seconds: int


class TokenConfig(BaseModel):
    token: str

    @field_validator("token")
    @classmethod
    def check_token(cls, value):
        raise ValueError(f"invalid token: {value}")


class ValidatedHook:
    def __init__(self, config):
        self.config = config

    def on_event(self, event):
        pass


def validating_factory():
    TokenConfig(token="lab-config-value-7f3a")


def leaky_schema(raw):
    raise ValueError(f"cannot use {raw}")


class ConfiguredHook:
    def __init__(self, config):
        raise RuntimeError(f"cannot connect with {config}")

    def on_event(self, event):
        pass


def leaky_factory():
    raise RuntimeError("token=lab-config-value-7f3a")


def importing_factory():
    raise ImportError("token=lab-config-value-7f3a")


def malformed_version_factory():
    return PluginSpec(
        id="leaky",
        name="leaky",
        version="1.0.0",
        sdk_api_version="https://lab-config-value-7f3a@lab.example/",
    )
"""


def _module(plugin_env: PluginEnv) -> str:
    return plugin_env.module("leaky", PLUGIN)


def _plugin(plugin_env: PluginEnv, **specs: Any) -> PluginSpec:
    return PluginSpec(
        id="leaky",
        name="leaky",
        version="1.0.0",
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        **specs,
    )


def _secret_config(plugin_env: PluginEnv) -> None:
    plugin_env.plugins_yaml(
        "plugins: {leaky: {config: "
        f"{{timeout_seconds: {CONFIG_VALUE}, token: {CONFIG_VALUE}}}}}}}\n"
    )


@pytest.mark.parametrize(
    ("schema", "problem"),
    [
        ("StrictConfig", "timeout_seconds: int_parsing"),
        ("TokenConfig", "token: value_error"),
        ("leaky_schema", "ValueError at leaky.py"),
    ],
)
def test_a_rejected_config_quotes_no_value_and_chains_no_cause(
    plugin_env: PluginEnv, schema: str, problem: str
) -> None:
    module = _module(plugin_env)
    _secret_config(plugin_env)
    spec = _plugin(plugin_env, config_schema=f"{module}:{schema}")

    with pytest.raises(PluginConfigError) as caught:
        load_plugin_config(spec)

    assert problem in str(caught.value)
    assert CONFIG_VALUE not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_a_hook_that_fails_to_build_logs_no_config_value(
    plugin_env: PluginEnv, caplog: pytest.LogCaptureFixture
) -> None:
    module = _module(plugin_env)
    _secret_config(plugin_env)
    register_plugin(
        _plugin(plugin_env, hooks=(HookSpec(name="hook", target=f"{module}:ConfiguredHook"),))
    )

    with caplog.at_level(logging.WARNING):
        report = emit_event(TaskCompletedEvent())

    assert [error.hook_name for error in report.errors] == ["hook"]
    assert "RuntimeError at leaky.py" in caplog.text
    assert CONFIG_VALUE not in caplog.text


def test_a_custom_validator_quoting_the_value_reaches_no_log(
    plugin_env: PluginEnv, caplog: pytest.LogCaptureFixture
) -> None:
    module = _module(plugin_env)
    _secret_config(plugin_env)
    register_plugin(
        _plugin(
            plugin_env,
            hooks=(HookSpec(name="hook", target=f"{module}:ValidatedHook"),),
            config_schema=f"{module}:TokenConfig",
        )
    )

    with caplog.at_level(logging.WARNING):
        report = emit_event(TaskCompletedEvent())

    [failure] = report.errors
    assert isinstance(failure.error, PluginConfigError)
    assert "token: value_error" in caplog.text
    assert CONFIG_VALUE not in caplog.text
    assert CONFIG_VALUE not in str(failure.error)


@pytest.mark.parametrize("factory", ["leaky_factory", "importing_factory", "validating_factory"])
def test_a_plugin_load_failure_quotes_no_value_anywhere(
    plugin_env: PluginEnv, caplog: pytest.LogCaptureFixture, factory: str
) -> None:
    module = _module(plugin_env)
    plugin_env.entry_points(leaky=f"{module}:{factory}")

    with caplog.at_level(logging.WARNING):
        _, [failure] = discover_plugins_with_errors()
        list(iter_hook_specs())
        report = collect_plugin_diagnostics()

    assert isinstance(failure.error, PluginImportError)
    assert failure.error.__cause__ is None
    [issue] = [issue for issue in report.issues if issue.code == "plugin_load_error"]
    assert "factory from the" in issue.message
    for text in (str(failure.error), issue.message, caplog.text):
        assert CONFIG_VALUE not in text


def test_a_malformed_contract_version_quotes_no_value_anywhere(
    plugin_env: PluginEnv, caplog: pytest.LogCaptureFixture
) -> None:
    module = _module(plugin_env)
    plugin_env.entry_points(leaky=f"{module}:malformed_version_factory")

    with caplog.at_level(logging.WARNING):
        _, [failure] = discover_plugins_with_errors()
        list(iter_hook_specs())
        report = collect_plugin_diagnostics()

    assert isinstance(failure.error, PluginCompatibilityError)
    assert failure.error.__cause__ is None
    [summary] = report.plugins
    assert (summary.status, summary.compatibility_status, summary.required_sdk_api_version) == (
        "incompatible",
        "incompatible",
        None,
    )
    [issue] = [issue for issue in report.issues if issue.code == "incompatible_plugin"]
    for text in (
        repr(summary),
        issue.message,
        format_plugin_list(report),
        describe_error(failure.error),
        caplog.text,
    ):
        assert CONFIG_VALUE not in text


def test_parse_semver_does_not_quote_the_version() -> None:
    with pytest.raises(PluginCompatibilityError) as caught:
        parse_semver(f"1.0.0-{CONFIG_VALUE}")

    assert CONFIG_VALUE not in describe_error(caught.value)


def test_a_plugin_module_that_fails_on_import_is_reported_without_its_message(
    plugin_env: PluginEnv,
) -> None:
    module = plugin_env.module("explodes", f"raise ValueError('{CONFIG_VALUE}')\n")
    plugin_env.entry_points(leaky=f"{module}:PLUGIN")

    report = collect_plugin_diagnostics()

    [issue] = [issue for issue in report.issues if issue.code == "plugin_load_error"]
    assert "ValueError at explodes.py:1" in issue.message
    assert CONFIG_VALUE not in issue.message


def _throw(error: Exception) -> None:
    raise error


def _raised(error: Exception) -> Exception:
    try:
        _throw(error)
    except Exception as caught:
        return caught
    return error


@pytest.mark.parametrize(
    ("error", "description"),
    [
        (PluginConfigError("Plugin 'x' config is invalid"), "PluginConfigError: Plugin 'x'"),
        (PluginRegistrationError("Plugin 'x' is taken"), "PluginRegistrationError: Plugin 'x'"),
        (PluginCompatibilityError("needs 2.0.0"), "PluginCompatibilityError: needs 2.0.0"),
        (ModuleNotFoundError(CONFIG_VALUE, name="lab.tasks"), "no module named 'lab.tasks'"),
        (
            ModuleNotFoundError(CONFIG_VALUE, name=f"https://{CONFIG_VALUE}"),
            "ModuleNotFoundError (message withheld)",
        ),
        (ValueError(CONFIG_VALUE), "ValueError (message withheld)"),
        (_raised(RuntimeError(CONFIG_VALUE)), "RuntimeError at test_secret_safety.py:"),
    ],
)
def test_describe_error_keeps_only_value_free_messages(error: Exception, description: str) -> None:
    described = describe_error(error)

    assert description in described
    assert CONFIG_VALUE not in described


def test_the_registry_error_types_keep_their_builtin_bases() -> None:
    assert issubclass(PluginImportError, ImportError)
    assert issubclass(PluginConfigError, ValueError)
    assert issubclass(PluginRegistrationError, ValueError)
