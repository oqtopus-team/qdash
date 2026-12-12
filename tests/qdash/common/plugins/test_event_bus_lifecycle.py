"""Hook config injection, before-hook decisions, exporters, and closing hooks on shutdown."""

from __future__ import annotations

import importlib
import logging
from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.plugins import (
    EventBus,
    PluginInterceptionError,
    emit_event,
    get_event_bus,
    register_plugin,
    require_allowed,
    run_before_hooks,
    shutdown_event_bus,
)
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BeforeEvent,
    BeforeExecutionEvent,
    BeforeHookSpec,
    BeforeTaskEvent,
    ExporterSpec,
    HookSpec,
    InterceptDecision,
    PluginSpec,
    TaskCompletedEvent,
    TaskFailedEvent,
)

if TYPE_CHECKING:
    from tests.qdash.common.plugins.conftest import PluginEnv

HOOKS = """
from dataclasses import dataclass

from pydantic import BaseModel

from qdash.plugin_sdk import InterceptDecision

RECEIVED = []
CLOSED = []


class LabModel(BaseModel):
    channel: str = "default"


@dataclass
class LabData:
    channel: str = "default"


def parse(raw):
    return ("parsed", dict(raw))


class ConfiguredHook:
    def __init__(self, config):
        self.config = config

    def on_event(self, event):
        RECEIVED.append(("configured", self.config))


class PlainHook:
    def on_event(self, event):
        RECEIVED.append(("plain", event.event_type))

    def close(self, timeout=None):
        CLOSED.append(("plain", timeout))


class NoTimeoutClose:
    def on_event(self, event):
        RECEIVED.append(("no-timeout", event.event_type))

    def close(self):
        CLOSED.append(("no-timeout", None))


class BrokenClose:
    def on_event(self, event):
        RECEIVED.append(("broken-close", event.event_type))

    def close(self, timeout=None):
        raise RuntimeError("cannot close")


def exporter(event):
    RECEIVED.append(("exporter", event.event_type))


def allow_with_shots(event):
    return InterceptDecision(overrides={"shots": 1024, "who": "first"})


def allow_silently(event):
    return None


def override_who(event):
    return InterceptDecision(overrides={"who": "second"})


def deny(event):
    return InterceptDecision(allow=False, reason=f"maintenance blocks {event.event_type}")


def deny_without_reason(event):
    return InterceptDecision(allow=False)


def explode(event):
    raise RuntimeError("gate broke")


def wrong_type(event):
    return False


class Gate:
    def __init__(self, config):
        self.blocked = set(config.get("blocked", []))

    def on_before(self, event):
        if getattr(event, "task_name", "") in self.blocked:
            return InterceptDecision(allow=False, reason=f"{event.task_name} is blocked")
        return None
"""


def _hooks(plugin_env: PluginEnv) -> Any:
    return importlib.import_module(plugin_env.module("hooks", HOOKS))


def _plugin(plugin_id: str = "my-lab", **specs: Any) -> PluginSpec:
    return PluginSpec(
        id=plugin_id,
        name=plugin_id,
        version="1.0.0",
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        **specs,
    )


def _ref(plugin_env: PluginEnv, attribute: str) -> str:
    return f"{plugin_env.package_dir.name}.hooks:{attribute}"


@pytest.mark.parametrize(
    ("schema", "expected"),
    [
        (None, {"channel": "C42"}),
        ("LabModel", "LabModel(channel='C42')"),
        ("LabData", "LabData(channel='C42')"),
        ("parse", ("parsed", {"channel": "C42"})),
    ],
)
def test_a_hook_class_taking_config_receives_the_plugins_yaml_config(
    plugin_env: PluginEnv, schema: str | None, expected: object
) -> None:
    hooks = _hooks(plugin_env)
    plugin_env.plugins_yaml("plugins: {my-lab: {config: {channel: C42}}}\n")
    register_plugin(
        _plugin(
            hooks=(HookSpec(name="configured", target=_ref(plugin_env, "ConfiguredHook")),),
            config_schema=None if schema is None else _ref(plugin_env, schema),
        )
    )

    report = emit_event(TaskCompletedEvent())

    assert report.errors == ()
    [(name, config)] = hooks.RECEIVED
    assert name == "configured"
    assert (config if isinstance(config, (dict, tuple)) else repr(config)) == expected


def test_a_config_the_schema_rejects_fails_only_that_hook(plugin_env: PluginEnv) -> None:
    hooks = _hooks(plugin_env)
    plugin_env.plugins_yaml("plugins: {my-lab: {config: {channel: [not, a, string]}}}\n")
    register_plugin(
        _plugin(
            hooks=(
                HookSpec(name="configured", target=_ref(plugin_env, "ConfiguredHook")),
                HookSpec(name="plain", target=_ref(plugin_env, "PlainHook")),
            ),
            config_schema=_ref(plugin_env, "LabModel"),
        )
    )

    report = emit_event(TaskCompletedEvent())

    assert [error.hook_name for error in report.errors] == ["configured"]
    assert hooks.RECEIVED == [("plain", "task.completed")]


def test_a_disabled_plugin_receives_no_events(plugin_env: PluginEnv) -> None:
    hooks = _hooks(plugin_env)
    plugin_env.plugins_yaml("plugins: {my-lab: {enabled: false}}\n")
    register_plugin(_plugin(hooks=(HookSpec(name="plain", target=_ref(plugin_env, "PlainHook")),)))

    assert emit_event(TaskCompletedEvent()).invoked == 0
    assert hooks.RECEIVED == []


def test_exporters_receive_events_after_the_hooks(plugin_env: PluginEnv) -> None:
    hooks = _hooks(plugin_env)
    register_plugin(
        _plugin(
            "a-lab",
            exporters=(
                ExporterSpec(
                    name="export", target=_ref(plugin_env, "exporter"), events=("task.failed",)
                ),
            ),
        )
    )
    register_plugin(
        _plugin("b-lab", hooks=(HookSpec(name="plain", target=_ref(plugin_env, "PlainHook")),))
    )

    emit_event(TaskCompletedEvent())
    report = emit_event(TaskFailedEvent())

    assert report.invoked == 2
    assert hooks.RECEIVED == [
        ("plain", "task.completed"),
        ("plain", "task.failed"),
        ("exporter", "task.failed"),
    ]


def test_close_closes_each_loaded_hook_once_and_forgets_it(
    plugin_env: PluginEnv, caplog: pytest.LogCaptureFixture
) -> None:
    hooks = _hooks(plugin_env)
    register_plugin(
        _plugin(
            hooks=(
                HookSpec(name="broken-close", target=_ref(plugin_env, "BrokenClose")),
                HookSpec(name="no-timeout", target=_ref(plugin_env, "NoTimeoutClose")),
                HookSpec(name="plain", target=_ref(plugin_env, "PlainHook")),
                HookSpec(name="function", target=_ref(plugin_env, "exporter")),
            )
        )
    )
    bus = get_event_bus()
    in_process: list[object] = []
    bus.register_hook("in-process", in_process.append)
    emit_event(TaskCompletedEvent())

    with caplog.at_level(logging.WARNING, logger="qdash.common.plugins.events"):
        bus.close(timeout=1.5)
    bus.close(timeout=1.5)

    assert hooks.CLOSED == [("no-timeout", None), ("plain", 1.5)]
    assert "broken-close failed: RuntimeError at hooks.py" in caplog.text
    assert "cannot close" not in caplog.text
    # In-process hooks stay registered; plugin hooks are built afresh on the next event.
    emit_event(TaskCompletedEvent())
    assert len(in_process) == 2
    assert hooks.RECEIVED.count(("plain", "task.completed")) == 2


def test_shutdown_event_bus_closes_the_process_wide_bus(plugin_env: PluginEnv) -> None:
    hooks = _hooks(plugin_env)
    register_plugin(_plugin(hooks=(HookSpec(name="plain", target=_ref(plugin_env, "PlainHook")),)))
    emit_event(TaskCompletedEvent())

    shutdown_event_bus(timeout=0.25)

    assert hooks.CLOSED == [("plain", 0.25)]


def test_before_hooks_merge_the_overrides_of_every_hook_that_allows(
    plugin_env: PluginEnv,
) -> None:
    _hooks(plugin_env)
    register_plugin(
        _plugin(
            "a-lab",
            before_hooks=(
                BeforeHookSpec(name="shots", target=_ref(plugin_env, "allow_with_shots")),
                BeforeHookSpec(name="silent", target=_ref(plugin_env, "allow_silently")),
            ),
        )
    )
    register_plugin(
        _plugin(
            "b-lab",
            before_hooks=(BeforeHookSpec(name="who", target=_ref(plugin_env, "override_who")),),
        )
    )

    decision = run_before_hooks(BeforeExecutionEvent(execution_id="e1"))

    assert decision == InterceptDecision(allow=True, overrides={"shots": 1024, "who": "second"})


def test_the_first_denial_stops_the_action_and_skips_later_hooks(plugin_env: PluginEnv) -> None:
    _hooks(plugin_env)
    asked: list[BeforeEvent] = []
    register_plugin(
        _plugin(
            before_hooks=(
                BeforeHookSpec(name="a-shots", target=_ref(plugin_env, "allow_with_shots")),
                BeforeHookSpec(name="b-deny", target=_ref(plugin_env, "deny")),
            )
        )
    )
    get_event_bus().register_before_hook("in-process", asked.append)

    decision = run_before_hooks(BeforeTaskEvent(task_name="CheckT1"))

    assert not decision.allow
    assert decision.reason == "maintenance blocks task.before_run"
    assert asked == []


def test_a_denial_without_reason_names_the_hook(plugin_env: PluginEnv) -> None:
    _hooks(plugin_env)
    register_plugin(
        _plugin(
            before_hooks=(
                BeforeHookSpec(name="gate", target=_ref(plugin_env, "deny_without_reason")),
            )
        )
    )

    decision = run_before_hooks(BeforeTaskEvent())

    assert not decision.allow
    assert "before-hook 'gate' did not allow task.before_run" in decision.reason


def test_failing_before_hooks_fail_open(
    plugin_env: PluginEnv, caplog: pytest.LogCaptureFixture
) -> None:
    _hooks(plugin_env)
    register_plugin(
        _plugin(
            before_hooks=(
                BeforeHookSpec(name="explode", target=_ref(plugin_env, "explode")),
                BeforeHookSpec(name="missing", target=f"{plugin_env.package_dir.name}.nope:gate"),
                BeforeHookSpec(name="wrong-type", target=_ref(plugin_env, "wrong_type")),
            )
        )
    )

    with caplog.at_level(logging.WARNING, logger="qdash.common.plugins.events"):
        decision = run_before_hooks(BeforeExecutionEvent())

    assert decision == InterceptDecision()
    assert "explode" in caplog.text
    assert "gate broke" not in caplog.text
    assert "not an InterceptDecision" in caplog.text


def test_before_hooks_subscribe_to_their_events_and_get_config(plugin_env: PluginEnv) -> None:
    _hooks(plugin_env)
    plugin_env.plugins_yaml("plugins: {my-lab: {config: {blocked: [CheckT1]}}}\n")
    register_plugin(
        _plugin(
            before_hooks=(
                BeforeHookSpec(
                    name="gate", target=_ref(plugin_env, "Gate"), events=("task.before_run",)
                ),
            )
        )
    )

    assert run_before_hooks(BeforeTaskEvent(task_name="CheckRabi")).allow
    assert run_before_hooks(BeforeExecutionEvent()).allow
    denied = run_before_hooks(BeforeTaskEvent(task_name="CheckT1"))
    assert denied.reason == "CheckT1 is blocked"


def test_after_hooks_never_receive_before_events_and_vice_versa(plugin_env: PluginEnv) -> None:
    hooks = _hooks(plugin_env)
    register_plugin(
        _plugin(
            hooks=(HookSpec(name="plain", target=_ref(plugin_env, "PlainHook")),),
            before_hooks=(BeforeHookSpec(name="deny", target=_ref(plugin_env, "deny")),),
        )
    )

    assert emit_event(TaskCompletedEvent()).invoked == 1
    assert not run_before_hooks(BeforeTaskEvent()).allow
    assert hooks.RECEIVED == [("plain", "task.completed")]


def test_in_process_before_hooks_run_after_plugin_hooks() -> None:
    bus = EventBus()
    seen: list[str] = []

    def gate(event: BeforeEvent) -> InterceptDecision:
        seen.append(event.event_type)
        return InterceptDecision(overrides={"from": "in-process"})

    bus.register_before_hook("gate", gate, events=("execution.before_start",))
    with pytest.raises(ValueError, match="already registered"):
        bus.register_before_hook("gate", gate)
    with pytest.raises(TypeError, match="on_before"):
        bus.register_before_hook("bad", object())  # ty: ignore[invalid-argument-type]

    assert bus.run_before_hooks(BeforeTaskEvent()) == InterceptDecision()
    assert bus.run_before_hooks(BeforeExecutionEvent()).overrides == {"from": "in-process"}
    bus.unregister_before_hook("gate")
    assert bus.run_before_hooks(BeforeExecutionEvent()) == InterceptDecision()
    assert seen == ["execution.before_start"]


def test_require_allowed_raises_with_the_denial(plugin_env: PluginEnv) -> None:
    bus = get_event_bus()
    event = BeforeTaskEvent(task_name="CheckT1")
    bus.register_before_hook("deny", lambda _: InterceptDecision(allow=False, reason="no"))

    with pytest.raises(PluginInterceptionError, match="no") as raised:
        require_allowed(event)

    assert raised.value.event is event
    assert raised.value.decision.reason == "no"
