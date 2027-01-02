"""The unified ``PluginSpec`` contract and the specs it holds."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from qdash.plugin_sdk import (
    BackendManifest,
    BackendSpec,
    HookSpec,
    PluginCompatibilityError,
    PluginSpec,
    SchedulingPolicySpec,
    TargetPlannerSpec,
    TaskSpec,
)


def _spec(**overrides: Any) -> PluginSpec:
    fields: dict[str, Any] = {
        "id": "my-lab",
        "name": "My Lab",
        "version": "0.1.0",
        "sdk_api_version": "1.2.0",
    }
    fields.update(overrides)
    return PluginSpec(**fields)


def test_full_spec_keeps_its_specs() -> None:
    backend = BackendSpec(
        name="my_lab",
        adapter="my_lab.backend:MyLabBackend",
        manifest=BackendManifest(name="my_lab", sdk_api_version="1.0.0"),
        task_modules=("my_lab.tasks", "my_lab.extra_tasks"),
    )
    planner = TargetPlannerSpec(name="my-lab-cr", target="my_lab.planning:Planner")
    policy = SchedulingPolicySpec(name="my-lab-order", target="my_lab.policies:Order")
    hook = HookSpec(name="notify", target="my_lab.hooks:notify", events=("run.done",))
    tasks = TaskSpec(backend="qubex", modules=("my_lab.qubex_tasks",))

    spec = _spec(
        description="Lab backend",
        backends=(backend,),
        tasks=(tasks,),
        target_planners=(planner,),
        scheduling_policies=(policy,),
        hooks=(hook,),
    )

    assert spec.backends == (backend,)
    assert spec.tasks == (tasks,)
    assert spec.target_planners == (planner,)
    assert spec.scheduling_policies == (policy,)
    assert spec.hooks == (hook,)
    assert spec.description == "Lab backend"


def test_plugin_spec_and_its_specs_are_immutable() -> None:
    spec = _spec()
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.id = "other"  # ty: ignore[invalid-assignment]
    backend = BackendSpec(name="my_lab", adapter="my_lab.backend:B")
    with pytest.raises(dataclasses.FrozenInstanceError):
        backend.adapter = "x:y"  # ty: ignore[invalid-assignment]


@pytest.mark.parametrize("plugin_id", ["", "My-Lab", "my lab", "1lab", "my--lab", "my-lab-", None])
def test_spec_rejects_a_malformed_id(plugin_id: object) -> None:
    with pytest.raises(ValueError, match="plugin id"):
        _spec(id=plugin_id)


@pytest.mark.parametrize("field", ["name", "version"])
@pytest.mark.parametrize("value", ["", "  ", None])
def test_spec_requires_a_name_and_version(field: str, value: object) -> None:
    with pytest.raises(ValueError, match=field):
        _spec(**{field: value})


@pytest.mark.parametrize("version", [None, "1.2", "v1.2.0", "1.2.0-rc.1", ""])
def test_spec_requires_a_strict_sdk_api_version(version: object) -> None:
    with pytest.raises(PluginCompatibilityError):
        _spec(sdk_api_version=version)


def test_spec_rejects_a_list_of_specs() -> None:
    backend = BackendSpec(name="my_lab", adapter="my_lab.backend:B")
    with pytest.raises(TypeError, match="backends must be a tuple"):
        _spec(backends=[backend])


def test_spec_rejects_a_spec_of_another_type() -> None:
    hook = HookSpec(name="notify", target="my_lab.hooks:notify")
    with pytest.raises(TypeError, match="target planners must be a tuple"):
        _spec(target_planners=(hook,))


@pytest.mark.parametrize(
    ("field", "items", "kind"),
    [
        (
            "backends",
            (
                BackendSpec(name="my_lab", adapter="a.b:C"),
                BackendSpec(name="my_lab", adapter="a.b:D"),
            ),
            "backend",
        ),
        (
            "target_planners",
            (
                TargetPlannerSpec(name="my-lab-cr", target="a.b:C"),
                TargetPlannerSpec(name="my-lab-cr", target="a.b:D"),
            ),
            "target planner",
        ),
        (
            "scheduling_policies",
            (
                SchedulingPolicySpec(name="my-lab-order", target="a.b:C"),
                SchedulingPolicySpec(name="my-lab-order", target="a.b:D"),
            ),
            "scheduling policy",
        ),
        (
            "hooks",
            (
                HookSpec(name="notify", target="a.b:c"),
                HookSpec(name="notify", target="a.b:d"),
            ),
            "hook",
        ),
        (
            "tasks",
            (
                TaskSpec(backend="qubex", modules=("a.b",)),
                TaskSpec(backend="qubex", modules=("a.c",)),
            ),
            "tasks for backend",
        ),
    ],
)
def test_spec_rejects_duplicate_spec_names(
    field: str, items: tuple[object, ...], kind: str
) -> None:
    with pytest.raises(ValueError, match=f"contributes {kind} "):
        _spec(**{field: items})


@pytest.mark.parametrize("name", ["", "My_lab", "my-lab", "1lab", "my lab", None])
def test_backend_rejects_a_malformed_name(name: object) -> None:
    with pytest.raises(ValueError, match="backend name"):
        BackendSpec(name=name, adapter="a.b:C")  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    "adapter", ["", "my_lab.backend", ":C", "my_lab.backend:", "my lab:C", "a.class:B", "a:b:c"]
)
def test_backend_rejects_a_malformed_adapter(adapter: str) -> None:
    with pytest.raises(ValueError, match="malformed"):
        BackendSpec(name="my_lab", adapter=adapter)


def test_backend_rejects_the_manifest_of_another_backend() -> None:
    with pytest.raises(ValueError, match="carries the manifest of backend 'other'"):
        BackendSpec(name="my_lab", adapter="a.b:C", manifest=BackendManifest(name="other"))


def test_backend_rejects_a_manifest_of_another_type() -> None:
    with pytest.raises(TypeError, match="not a BackendManifest"):
        BackendSpec(
            name="my_lab",
            adapter="a.b:C",
            manifest={"name": "my_lab"},  # ty: ignore[invalid-argument-type]
        )


@pytest.mark.parametrize("module", ["", "my_lab.tasks:Task", "my lab.tasks", "my_lab..tasks"])
def test_backend_rejects_a_malformed_task_module(module: str) -> None:
    with pytest.raises(ValueError, match="task module"):
        BackendSpec(name="my_lab", adapter="a.b:C", task_modules=(module,))


def test_backend_rejects_a_task_module_list() -> None:
    with pytest.raises(TypeError, match="task_modules must be a tuple"):
        BackendSpec(
            name="my_lab",
            adapter="a.b:C",
            task_modules=["my_lab.tasks"],  # ty: ignore[invalid-argument-type]
        )


@pytest.mark.parametrize("name", ["", "My-lab", "my--lab", "-lab", None])
def test_target_planner_rejects_a_malformed_name(name: object) -> None:
    with pytest.raises(ValueError, match="target planner name"):
        TargetPlannerSpec(name=name, target="a.b:C")  # ty: ignore[invalid-argument-type]


def test_target_planner_rejects_a_malformed_target() -> None:
    with pytest.raises(ValueError, match="malformed"):
        TargetPlannerSpec(name="my-lab-cr", target="my_lab.planning")


@pytest.mark.parametrize("name", ["", "My-lab", "my--lab", "-lab", None])
def test_scheduling_policy_rejects_a_malformed_name(name: object) -> None:
    with pytest.raises(ValueError, match="scheduling policy name"):
        SchedulingPolicySpec(name=name, target="a.b:C")  # ty: ignore[invalid-argument-type]


def test_scheduling_policy_rejects_a_malformed_target() -> None:
    with pytest.raises(ValueError, match="malformed"):
        SchedulingPolicySpec(name="my-lab-order", target="my_lab.policies")


@pytest.mark.parametrize("name", ["", "Notify", "notify slack", None])
def test_hook_rejects_a_malformed_name(name: object) -> None:
    with pytest.raises(ValueError, match="hook name"):
        HookSpec(name=name, target="a.b:c")  # ty: ignore[invalid-argument-type]


def test_hook_rejects_a_malformed_target() -> None:
    with pytest.raises(ValueError, match="malformed"):
        HookSpec(name="notify", target="a.b")


@pytest.mark.parametrize("events", [("",), ("  ",), (1,)])
def test_hook_rejects_a_malformed_event(events: tuple[object, ...]) -> None:
    with pytest.raises(ValueError, match="event"):
        HookSpec(
            name="notify",
            target="a.b:c",
            events=events,  # ty: ignore[invalid-argument-type]
        )


def test_hook_rejects_an_event_list() -> None:
    with pytest.raises(TypeError, match="events must be a tuple"):
        HookSpec(
            name="notify",
            target="a.b:c",
            events=["run.done"],  # ty: ignore[invalid-argument-type]
        )


@pytest.mark.parametrize("backend", ["", "Qubex", "my-lab", None])
def test_tasks_reject_a_malformed_backend_name(backend: object) -> None:
    with pytest.raises(ValueError, match="task backend name"):
        TaskSpec(backend=backend, modules=("my_lab.tasks",))  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize("module", ["", "my_lab.tasks:register", "my lab.tasks", "my_lab..tasks"])
def test_tasks_reject_a_malformed_module(module: str) -> None:
    with pytest.raises(ValueError, match="is malformed"):
        TaskSpec(backend="qubex", modules=(module,))


def test_tasks_require_a_tuple_of_distinct_modules() -> None:
    with pytest.raises(TypeError, match="must be a tuple"):
        TaskSpec(backend="qubex", modules=["my_lab.tasks"])  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="at least one module"):
        TaskSpec(backend="qubex", modules=())
    with pytest.raises(ValueError, match="more than once"):
        TaskSpec(backend="qubex", modules=("my_lab.tasks", "my_lab.tasks"))


def test_spec_rejects_tasks_for_its_own_backend() -> None:
    backend = BackendSpec(name="my_lab", adapter="a.b:C")
    tasks = TaskSpec(backend="my_lab", modules=("my_lab.tasks",))

    with pytest.raises(ValueError, match=r"BackendSpec\.task_modules"):
        _spec(backends=(backend,), tasks=(tasks,))
