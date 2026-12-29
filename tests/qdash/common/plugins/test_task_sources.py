"""The shared order of a backend's plugin task sources."""

from __future__ import annotations

from qdash.common.plugins.task_sources import TaskSource, TaskSourceKind, order_task_sources
from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, BackendSpec, PluginSpec, TaskSpec


def _plugin(plugin_id: str) -> PluginSpec:
    return PluginSpec(plugin_id, plugin_id, "1", sdk_api_version=PLUGIN_SDK_API_VERSION)


OWNER, FIRST, SECOND = _plugin("owner"), _plugin("first"), _plugin("second")


def _backend(name: str, *modules: str, catalog: str | None = None) -> BackendSpec:
    return BackendSpec(name, "lab:Backend", task_modules=modules, task_catalog=catalog)


def test_own_then_configured_then_contributed_sources() -> None:
    sources = order_task_sources(
        "lab",
        backend_specs=[
            (FIRST, _backend("other", "other.tasks")),
            (OWNER, _backend("lab", "own.a", "own.b", "own.a", catalog="own:CATALOG")),
        ],
        configured_modules=["site.tasks", "own.a", "site.tasks"],
        task_specs=[
            (FIRST, TaskSpec("lab", ("first.tasks",), "first:CATALOG")),
            (FIRST, TaskSpec("other", ("other.more",))),
            (SECOND, TaskSpec("lab", ("second.tasks", "first.tasks"))),
        ],
    )

    configured = TaskSourceKind.CONFIGURED
    assert sources == (
        TaskSource(TaskSourceKind.OWN, ("own.a", "own.b"), "own:CATALOG", OWNER),
        TaskSource(configured, ("site.tasks",)),
        TaskSource(configured, ("own.a",)),
        TaskSource(configured, ("site.tasks",)),
        TaskSource(TaskSourceKind.CONTRIBUTED, ("first.tasks",), "first:CATALOG", FIRST),
        TaskSource(TaskSourceKind.CONTRIBUTED, ("second.tasks",), None, SECOND),
    )


def test_a_contributed_source_without_a_new_module_is_dropped() -> None:
    assert order_task_sources(
        "lab",
        backend_specs=[(OWNER, _backend("lab", "own.tasks"))],
        configured_modules=(),
        task_specs=[(FIRST, TaskSpec("lab", ("own.tasks",), "first:CATALOG"))],
    ) == (TaskSource(TaskSourceKind.OWN, ("own.tasks",), None, OWNER),)


def test_a_contributed_source_with_a_catalog_keeps_all_its_modules() -> None:
    first = TaskSpec("lab", ("shared.tasks",))
    second = TaskSpec("lab", ("shared.tasks", "second.tasks", "own.tasks"), "second:CATALOG")

    sources = order_task_sources(
        "lab",
        backend_specs=[(OWNER, _backend("lab", "own.tasks"))],
        configured_modules=(),
        task_specs=[(FIRST, first), (SECOND, second)],
    )

    assert sources[-1] == TaskSource(
        TaskSourceKind.CONTRIBUTED, second.modules, "second:CATALOG", SECOND
    )


def test_a_catalog_without_modules_is_still_an_own_source() -> None:
    assert order_task_sources(
        "lab",
        backend_specs=[(OWNER, _backend("lab", catalog="own:CATALOG"))],
        configured_modules=(),
        task_specs=(),
    ) == (TaskSource(TaskSourceKind.OWN, (), "own:CATALOG", OWNER),)
