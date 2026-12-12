"""Fail-closed before-hooks deny when they cannot decide; unfinished closes are reported."""

from __future__ import annotations

import importlib
import logging
from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.plugins import (
    EventBus,
    emit_event,
    register_plugin,
    run_before_hooks,
    shutdown_event_bus,
)
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BeforeEvent,
    BeforeHookSpec,
    BeforeTaskEvent,
    HookSpec,
    InterceptDecision,
    PluginSpec,
    TaskCompletedEvent,
)

if TYPE_CHECKING:
    from tests.qdash.common.plugins.conftest import PluginEnv

GATES = """
from pydantic import BaseModel

from qdash.plugin_sdk import InterceptDecision


class GateConfig(BaseModel):
    limit: int = 1


class ConfiguredGate:
    def __init__(self, config):
        self.config = config

    def on_before(self, event):
        return None


def explode(event):
    raise RuntimeError("token=secret-gate-value")


def wrong_type(event):
    return "allow"


def allow(event):
    return InterceptDecision(overrides={"shots": 1})


class SlowClose:
    def on_event(self, event):
        pass

    def close(self, timeout=None):
        return False


class QuickClose:
    def on_event(self, event):
        pass

    def close(self, timeout=None):
        return True
"""

TASK = BeforeTaskEvent(task_name="CheckT1", qid="0")


def _gates(plugin_env: PluginEnv) -> Any:
    return importlib.import_module(plugin_env.module("gates", GATES))


def _ref(plugin_env: PluginEnv, attribute: str) -> str:
    return f"{plugin_env.package_dir.name}.gates:{attribute}"


def _register(plugin_env: PluginEnv, target: str, *, fail_closed: bool, **specs: Any) -> None:
    register_plugin(
        PluginSpec(
            id="my-lab",
            name="my-lab",
            version="1.0.0",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            before_hooks=(
                BeforeHookSpec(
                    name="allow", target=_ref(plugin_env, "allow"), fail_closed=fail_closed
                ),
                BeforeHookSpec(name="gate", target=target, fail_closed=fail_closed),
            ),
            **specs,
        )
    )


FAILURES = ["missing_module", "missing_attribute", "explode", "wrong_type", "bad_config"]


def _failing_target(plugin_env: PluginEnv, failure: str) -> tuple[str, dict[str, Any]]:
    if failure == "missing_module":
        return f"{plugin_env.package_dir.name}.nowhere:gate", {}
    if failure == "missing_attribute":
        return _ref(plugin_env, "no_such_gate"), {}
    if failure == "bad_config":
        plugin_env.plugins_yaml("plugins: {my-lab: {config: {limit: not-a-number}}}\n")
        return _ref(plugin_env, "ConfiguredGate"), {"config_schema": _ref(plugin_env, "GateConfig")}
    return _ref(plugin_env, failure), {}


@pytest.mark.parametrize("failure", FAILURES)
def test_a_fail_open_before_hook_that_cannot_decide_allows(
    plugin_env: PluginEnv, failure: str
) -> None:
    _gates(plugin_env)
    target, specs = _failing_target(plugin_env, failure)
    _register(plugin_env, target, fail_closed=False, **specs)

    decision = run_before_hooks(TASK)

    assert decision == InterceptDecision(allow=True, overrides={"shots": 1})


@pytest.mark.parametrize("failure", FAILURES)
def test_a_fail_closed_before_hook_that_cannot_decide_denies(
    plugin_env: PluginEnv, failure: str, caplog: pytest.LogCaptureFixture
) -> None:
    _gates(plugin_env)
    target, specs = _failing_target(plugin_env, failure)
    _register(plugin_env, target, fail_closed=True, **specs)

    with caplog.at_level(logging.WARNING, logger="qdash.common.plugins.events"):
        decision = run_before_hooks(TASK)

    assert decision.allow is False
    assert "before-hook 'gate'" in decision.reason
    assert "fail-closed" in decision.reason
    assert decision.overrides == {"shots": 1}
    assert "secret-gate-value" not in decision.reason
    assert "secret-gate-value" not in caplog.text
    assert "not-a-number" not in decision.reason


def test_a_fail_closed_before_hook_that_decides_is_obeyed(plugin_env: PluginEnv) -> None:
    _gates(plugin_env)
    _register(plugin_env, _ref(plugin_env, "allow"), fail_closed=True)

    assert run_before_hooks(TASK).allow is True


def test_a_close_that_does_not_finish_is_warned_about(
    plugin_env: PluginEnv, caplog: pytest.LogCaptureFixture
) -> None:
    _gates(plugin_env)
    register_plugin(
        PluginSpec(
            id="my-lab",
            name="my-lab",
            version="1.0.0",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            hooks=(
                HookSpec(name="slow", target=_ref(plugin_env, "SlowClose")),
                HookSpec(name="quick", target=_ref(plugin_env, "QuickClose")),
            ),
        )
    )
    emit_event(TaskCompletedEvent())

    with caplog.at_level(logging.WARNING, logger="qdash.common.plugins.events"):
        shutdown_event_bus(timeout=0.25)

    warnings = [record.getMessage() for record in caplog.records]
    assert len(warnings) == 1
    assert "my-lab hook slow" in warnings[0]
    assert "SlowClose" in warnings[0]
    assert "did not finish closing within 0.25 seconds" in warnings[0]


def _explode_in_process(event: BeforeEvent) -> InterceptDecision:
    msg = "token=secret-in-process"
    raise RuntimeError(msg)


def _malformed_in_process(event: BeforeEvent) -> Any:
    return "allow"


@pytest.mark.parametrize("handler", [_explode_in_process, _malformed_in_process])
def test_in_process_fail_closed_before_hook_denies(handler: Any) -> None:
    bus = EventBus()
    bus.register_before_hook("gate", handler, fail_closed=True)

    decision = bus.run_before_hooks(BeforeTaskEvent(task_name="CheckT1", qid="0"))

    assert not decision.allow
    assert "in-process before-hook 'gate'" in decision.reason
    assert "fail-closed" in decision.reason
    assert "secret-in-process" not in decision.reason


@pytest.mark.parametrize("handler", [_explode_in_process, _malformed_in_process])
def test_in_process_before_hook_fails_open_by_default(handler: Any) -> None:
    bus = EventBus()
    bus.register_before_hook("gate", handler)
    bus.register_before_hook("later", lambda _: InterceptDecision(overrides={"run": {"shots": 2}}))

    decision = bus.run_before_hooks(BeforeTaskEvent(task_name="CheckT1", qid="0"))

    assert decision.allow
    assert decision.overrides == {"run": {"shots": 2}}


def test_in_process_fail_closed_keeps_earlier_overrides_and_must_be_a_bool() -> None:
    bus = EventBus()
    bus.register_before_hook("first", lambda _: InterceptDecision(overrides={"repeat": 2}))
    bus.register_before_hook("gate", _explode_in_process, fail_closed=True)

    decision = bus.run_before_hooks(BeforeTaskEvent(task_name="CheckT1", qid="0"))

    assert (decision.allow, decision.overrides) == (False, {"repeat": 2})
    with pytest.raises(TypeError, match="fail_closed must be a bool"):
        bus.register_before_hook("bad", _explode_in_process, fail_closed="yes")  # ty: ignore[invalid-argument-type]
