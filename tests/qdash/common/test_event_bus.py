"""The lifecycle event bus delivers events to plugin and in-process hooks, fail-open."""

from __future__ import annotations

import importlib
import sys
import textwrap
import threading
from importlib.metadata import EntryPoint, EntryPoints
from typing import TYPE_CHECKING, Any

import pytest

from qdash.api.services.forum import ForumService
from qdash.common.plugins import (
    EventBus,
    EventDispatchReport,
    PluginImportError,
    PluginTargetError,
    clear_event_bus,
    clear_plugin_registry_cache,
    discover_plugins_with_errors,
    emit_event,
    get_event_bus,
    register_plugin,
)
from qdash.common.plugins import events as events_module
from qdash.common.plugins import registry as plugin_registry
from qdash.config import get_settings
from qdash.datamodel.project import ProjectRole
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    ForumPostCreatedEvent,
    ForumReplyCreatedEvent,
    ForumStatusChangedEvent,
    HookSpec,
    PluginEvent,
    PluginSpec,
    TaskCompletedEvent,
    TaskFailedEvent,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from pymongo.database import Database

PACKAGE = "qdash_test_event_hooks"

_SOURCES = {
    "__init__": "",
    "record": """
        RECEIVED = []
        ORDER = []
        BUILT = []


        def on_task_failed(event):
            RECEIVED.append(("filtered", event))


        def everything(event):
            RECEIVED.append(("everything", event))


        def first(event):
            ORDER.append("first")


        def second(event):
            ORDER.append("second")


        class Listener:
            def __init__(self):
                BUILT.append(self)

            def on_event(self, event):
                RECEIVED.append(("listener-class", event))


        class _Instance:
            def on_event(self, event):
                RECEIVED.append(("listener-instance", event))


        LISTENER = _Instance()
        NOT_A_HOOK = 42
    """,
    "lazy": """
        RECEIVED = []


        def hook(event):
            RECEIVED.append(event)
    """,
    "broken": """
        def explode(event):
            raise RuntimeError("hook exploded")
    """,
    "specs": """
        from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, HookSpec, PluginSpec

        HEALTHY = PluginSpec(
            id="healthy-ep",
            name="Healthy",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            hooks=(HookSpec(name="all", target="qdash_test_event_hooks.record:everything"),),
        )
    """,
    "slow": """
        import threading

        ENTERED = threading.Event()
        RELEASE = threading.Event()
        BUILT = []


        class SlowListener:
            def __init__(self):
                BUILT.append(self)
                ENTERED.set()
                RELEASE.wait(10)

            def on_event(self, event):
                pass
    """,
}


def _hooks_module(name: str = "record") -> Any:
    return importlib.import_module(f"{PACKAGE}.{name}")


def _plugin(plugin_id: str, *hooks: HookSpec) -> PluginSpec:
    return PluginSpec(
        id=plugin_id,
        name=plugin_id,
        version="1",
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        hooks=hooks,
    )


def _hook(name: str, attribute: str, *events: str, module: str = "record") -> HookSpec:
    return HookSpec(name=name, target=f"{PACKAGE}.{module}:{attribute}", events=events)


@pytest.fixture(autouse=True)
def isolated_bus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Give each test the hook package, no installed plugins, and an empty bus."""
    package = tmp_path / PACKAGE
    package.mkdir()
    for module, source in _SOURCES.items():
        (package / f"{module}.py").write_text(textwrap.dedent(source), encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    monkeypatch.setattr(plugin_registry, "entry_points", lambda **_: EntryPoints(()))
    clear_plugin_registry_cache()
    clear_event_bus()
    yield
    clear_event_bus()
    clear_plugin_registry_cache()
    for name in [name for name in sys.modules if name.split(".")[0] == PACKAGE]:
        del sys.modules[name]


def test_a_plugin_hook_is_imported_only_when_a_subscribed_event_is_emitted() -> None:
    register_plugin(_plugin("lazy-lab", _hook("on-failure", "hook", "task.failed", module="lazy")))

    report = emit_event(TaskCompletedEvent(task_name="CheckT1"))

    assert report.invoked == 0
    assert f"{PACKAGE}.lazy" not in sys.modules

    failed = TaskFailedEvent(task_name="CheckT1", error="boom")
    report = emit_event(failed)

    assert (report.event_type, report.invoked, report.errors) == ("task.failed", 1, ())
    assert [failed] == _hooks_module("lazy").RECEIVED


@pytest.mark.parametrize("events", [(), ("*",)])
def test_an_unfiltered_hook_receives_every_event(events: tuple[str, ...]) -> None:
    register_plugin(_plugin("lab", _hook("all", "everything", *events)))
    completed = TaskCompletedEvent(task_name="CheckT1")
    posted = ForumPostCreatedEvent(post_id="p1")

    emit_event(completed)
    emit_event(posted)

    assert [("everything", completed), ("everything", posted)] == _hooks_module().RECEIVED


def test_a_filtered_hook_receives_only_its_events() -> None:
    register_plugin(_plugin("lab", _hook("failures", "on_task_failed", "task.failed")))
    failed = TaskFailedEvent(error="boom")

    emit_event(TaskCompletedEvent())
    emit_event(ForumPostCreatedEvent())
    emit_event(failed)

    assert [("filtered", failed)] == _hooks_module().RECEIVED


def test_object_hooks_receive_events_through_on_event() -> None:
    register_plugin(
        _plugin(
            "lab",
            _hook("by-class", "Listener"),
            _hook("by-instance", "LISTENER"),
        )
    )
    first = TaskCompletedEvent(qid="0")
    second = TaskCompletedEvent(qid="1")

    emit_event(first)
    emit_event(second)

    module = _hooks_module()
    assert [
        ("listener-class", first),
        ("listener-instance", first),
        ("listener-class", second),
        ("listener-instance", second),
    ] == module.RECEIVED
    assert len(module.BUILT) == 1, "a class target is instantiated once and cached"


def test_plugin_hooks_run_by_plugin_id_and_hook_name_before_in_process_hooks() -> None:
    order: list[str] = []
    get_event_bus().register_hook("in-process", lambda event: order.append("in-process"))
    register_plugin(_plugin("zeta", _hook("a-hook", "second")))
    register_plugin(_plugin("alpha", _hook("z-hook", "second"), _hook("a-hook", "first")))

    emit_event(TaskCompletedEvent())

    assert _hooks_module().ORDER == ["first", "second", "second"]
    assert order == ["in-process"]


def test_failing_hooks_are_recorded_and_the_rest_still_run(
    caplog: pytest.LogCaptureFixture,
) -> None:
    received: list[PluginEvent] = []

    def raises(event: PluginEvent) -> None:
        raise ValueError("bad")

    get_event_bus().register_hook("in-process-raises", raises)
    get_event_bus().register_hook("in-process-ok", received.append)
    register_plugin(
        _plugin(
            "lab",
            _hook("a-raises", "explode", module="broken"),
            _hook("b-unimportable", "hook", module="missing"),
            _hook("c-not-a-hook", "NOT_A_HOOK"),
            _hook("d-ok", "everything"),
        )
    )
    event = TaskCompletedEvent(task_name="CheckT1")

    report = emit_event(event)

    assert report.invoked == 6
    assert [(e.hook_name, type(e.error)) for e in report.errors] == [
        ("a-raises", RuntimeError),
        ("b-unimportable", ModuleNotFoundError),
        ("c-not-a-hook", PluginTargetError),
        ("in-process-raises", ValueError),
    ]
    assert report.errors[0].origin.startswith("qdash.plugins plugin 'lab'")
    assert report.errors[3].origin == "in-process hook"
    assert [("everything", event)] == _hooks_module().RECEIVED
    assert received == [event]
    # The log names the failure and where it was raised, never its message.
    assert "RuntimeError at broken.py:3 in explode" in caplog.text
    assert "hook exploded" not in caplog.text


def test_a_plugin_discovery_failure_still_runs_in_process_hooks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_discovery() -> tuple[object, ...]:
        raise ImportError("broken plugin")

    monkeypatch.setattr(events_module, "discover_plugins_with_errors", broken_discovery)
    received: list[PluginEvent] = []
    get_event_bus().register_hook("ok", received.append)

    report = emit_event(TaskCompletedEvent())

    assert [(e.hook_name, type(e.error)) for e in report.errors] == [("<discovery>", ImportError)]
    assert len(received) == 1


def test_in_process_hooks_register_unregister_and_clear() -> None:
    bus = EventBus()
    received: list[PluginEvent] = []
    bus.register_hook("failures", received.append, events=("task.failed",))

    with pytest.raises(ValueError, match="already registered"):
        bus.register_hook("failures", received.append)
    with pytest.raises(TypeError, match="neither callable"):
        bus.register_hook("bad", 42)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="tuple of event type names"):
        bus.register_hook("bad", received.append, events=["task.failed"])  # ty: ignore[invalid-argument-type]

    bus.emit(TaskCompletedEvent())
    bus.emit(TaskFailedEvent())
    assert [event.event_type for event in received] == ["task.failed"]

    bus.unregister_hook("failures")
    bus.unregister_hook("never-registered")
    assert bus.emit(TaskFailedEvent()).invoked == 0

    bus.register_hook("again", received.append)
    bus.clear()
    assert bus.emit(TaskFailedEvent()).invoked == 0


def test_clear_event_bus_resets_the_process_wide_bus() -> None:
    get_event_bus().register_hook("record", lambda event: None)
    assert emit_event(TaskCompletedEvent()).invoked == 1

    clear_event_bus()

    assert emit_event(TaskCompletedEvent()).invoked == 0


def test_creating_a_forum_post_emits_forum_post_created(init_db: Database[Any]) -> None:
    received: list[PluginEvent] = []
    get_event_bus().register_hook("forum", received.append, events=("forum.post.created",))
    service = ForumService()

    root = service.create_post(
        project_id="project-1",
        username="alice",
        category="qubit",
        title="T1 drift",
        content="Root content",
        parent_id=None,
    )

    assert received == [
        ForumPostCreatedEvent(
            url=f"{get_settings().public_url}/forum/{root.id}?project=project-1",
            project_id="project-1",
            post_id=str(root.id),
            title="T1 drift",
            content="Root content",
            author="alice",
            category="qubit",
        )
    ]


def test_replying_and_closing_a_thread_emit_their_forum_events(init_db: Database[Any]) -> None:
    received: list[PluginEvent] = []
    get_event_bus().register_hook(
        "forum",
        received.append,
        events=("forum.post.created", "forum.reply.created", "forum.status.changed"),
    )
    service = ForumService()
    root = service.create_post(
        project_id="project-1",
        username="alice",
        category="qubit",
        title="T1 drift",
        content="Root content",
        parent_id=None,
    )

    reply = service.create_post(
        project_id="project-1",
        username="bob",
        category="qubit",
        title=None,
        content="Recalibrated",
        parent_id=str(root.id),
    )
    service.close_post(
        project_id="project-1", post_id=str(root.id), username="alice", role=ProjectRole.OWNER
    )

    assert [type(event) for event in received] == [
        ForumPostCreatedEvent,
        ForumReplyCreatedEvent,
        ForumStatusChangedEvent,
    ]
    assert received[1] == ForumReplyCreatedEvent(
        url=f"{get_settings().public_url}/forum/{root.id}?project=project-1",
        project_id="project-1",
        post_id=str(reply.id),
        thread_id=str(root.id),
        title="T1 drift",
        content="Recalibrated",
        author="bob",
        category="qubit",
    )
    assert received[2] == ForumStatusChangedEvent(
        url=f"{get_settings().public_url}/forum/{root.id}?project=project-1",
        project_id="project-1",
        post_id=str(root.id),
        title="T1 drift",
        status="resolved",
        username="alice",
    )


def test_a_broken_plugin_does_not_block_the_hooks_of_healthy_plugins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    installed = EntryPoints(
        (
            EntryPoint(name="broken-ep", value="missing_package.plugin:P", group="qdash.plugins"),
            EntryPoint(name="healthy-ep", value=f"{PACKAGE}.specs:HEALTHY", group="qdash.plugins"),
        )
    )
    monkeypatch.setattr(plugin_registry, "entry_points", installed.select)
    clear_plugin_registry_cache()
    received: list[PluginEvent] = []
    register_plugin(_plugin("registered", _hook("all", "everything")))
    get_event_bus().register_hook("in-process", received.append)
    event = TaskCompletedEvent(task_name="CheckT1")

    report = emit_event(event)

    assert report.invoked == 3
    assert [(e.hook_name, type(e.error)) for e in report.errors] == [
        ("<plugin broken-ep>", PluginImportError)
    ]
    assert "missing_package.plugin:P" in report.errors[0].origin
    assert [("everything", event), ("everything", event)] == _hooks_module().RECEIVED
    assert received == [event]


def test_discover_plugins_with_errors_keeps_the_plugins_that_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    installed = EntryPoints(
        (
            EntryPoint(name="broken-ep", value="missing_package.plugin:P", group="qdash.plugins"),
            EntryPoint(name="healthy-ep", value=f"{PACKAGE}.specs:HEALTHY", group="qdash.plugins"),
        )
    )
    monkeypatch.setattr(plugin_registry, "entry_points", installed.select)
    clear_plugin_registry_cache()

    specs, errors = discover_plugins_with_errors()

    assert [spec.id for spec in specs] == ["healthy-ep"]
    assert [(error.plugin_id, type(error.error)) for error in errors] == [
        ("broken-ep", PluginImportError)
    ]


def _slow_plugin() -> Any:
    register_plugin(_plugin("slow-lab", _hook("slow", "SlowListener", module="slow")))
    return _hooks_module("slow")


def test_concurrent_emits_build_a_hook_once() -> None:
    slow = _slow_plugin()
    bus = EventBus()
    reports: list[EventDispatchReport] = []
    threads = [
        threading.Thread(target=lambda: reports.append(bus.emit(TaskCompletedEvent())))
        for _ in range(2)
    ]

    threads[0].start()
    assert slow.ENTERED.wait(5)
    threads[1].start()
    # The second emit must wait on the first load rather than build its own listener.
    threads[1].join(timeout=0.2)
    assert threads[1].is_alive()
    slow.RELEASE.set()
    for thread in threads:
        thread.join(timeout=5)

    assert len(slow.BUILT) == 1
    assert [(report.invoked, report.errors) for report in reports] == [(1, ()), (1, ())]


def test_clear_during_a_load_does_not_cache_the_stale_hook() -> None:
    slow = _slow_plugin()
    bus = EventBus()
    loading = threading.Thread(target=lambda: bus.emit(TaskCompletedEvent()))

    loading.start()
    assert slow.ENTERED.wait(5)
    bus.clear()
    slow.RELEASE.set()
    loading.join(timeout=5)

    assert bus.emit(TaskCompletedEvent()).errors == ()
    assert len(slow.BUILT) == 2, "the load clear() overtook must not be reused"
    bus.emit(TaskCompletedEvent())
    assert len(slow.BUILT) == 2, "the fresh load is cached"
