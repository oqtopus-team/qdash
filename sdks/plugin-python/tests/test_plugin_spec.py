"""The unified ``PluginSpec`` contract and its contribution types."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from qdash.plugin_sdk import (
    BackendContribution,
    BackendManifest,
    HookContribution,
    PluginCompatibilityError,
    PluginSpec,
    SchedulerContribution,
    TaskContribution,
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


def test_full_spec_keeps_its_contributions() -> None:
    backend = BackendContribution(
        name="my_lab",
        adapter="my_lab.backend:MyLabBackend",
        manifest=BackendManifest(name="my_lab", sdk_api_version="1.0.0"),
        task_modules=("my_lab.tasks", "my_lab.extra_tasks"),
    )
    scheduler = SchedulerContribution(name="my-lab-1q", target="my_lab.scheduling:Scheduler")
    hook = HookContribution(name="notify", target="my_lab.hooks:notify", events=("run.done",))
    tasks = TaskContribution(backend="qubex", modules=("my_lab.qubex_tasks",))

    spec = _spec(
        description="Lab backend",
        backends=(backend,),
        tasks=(tasks,),
        schedulers=(scheduler,),
        hooks=(hook,),
    )

    assert spec.backends == (backend,)
    assert spec.tasks == (tasks,)
    assert spec.schedulers == (scheduler,)
    assert spec.hooks == (hook,)
    assert spec.description == "Lab backend"


def test_spec_and_contributions_are_immutable() -> None:
    spec = _spec()
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.id = "other"  # ty: ignore[invalid-assignment]
    backend = BackendContribution(name="my_lab", adapter="my_lab.backend:B")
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


def test_spec_rejects_a_list_of_contributions() -> None:
    backend = BackendContribution(name="my_lab", adapter="my_lab.backend:B")
    with pytest.raises(TypeError, match="backends must be a tuple"):
        _spec(backends=[backend])


def test_spec_rejects_a_contribution_of_another_type() -> None:
    hook = HookContribution(name="notify", target="my_lab.hooks:notify")
    with pytest.raises(TypeError, match="scheduler plugins must be a tuple"):
        _spec(schedulers=(hook,))


@pytest.mark.parametrize(
    ("field", "items", "kind"),
    [
        (
            "backends",
            (
                BackendContribution(name="my_lab", adapter="a.b:C"),
                BackendContribution(name="my_lab", adapter="a.b:D"),
            ),
            "backend",
        ),
        (
            "schedulers",
            (
                SchedulerContribution(name="my-lab-1q", target="a.b:C"),
                SchedulerContribution(name="my-lab-1q", target="a.b:D"),
            ),
            "scheduler plugin",
        ),
        (
            "hooks",
            (
                HookContribution(name="notify", target="a.b:c"),
                HookContribution(name="notify", target="a.b:d"),
            ),
            "hook",
        ),
        (
            "tasks",
            (
                TaskContribution(backend="qubex", modules=("a.b",)),
                TaskContribution(backend="qubex", modules=("a.c",)),
            ),
            "tasks for backend",
        ),
    ],
)
def test_spec_rejects_duplicate_contribution_names(
    field: str, items: tuple[object, ...], kind: str
) -> None:
    with pytest.raises(ValueError, match=f"contributes {kind} "):
        _spec(**{field: items})


@pytest.mark.parametrize("name", ["", "My_lab", "my-lab", "1lab", "my lab", None])
def test_backend_rejects_a_malformed_name(name: object) -> None:
    with pytest.raises(ValueError, match="backend name"):
        BackendContribution(name=name, adapter="a.b:C")  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    "adapter", ["", "my_lab.backend", ":C", "my_lab.backend:", "my lab:C", "a.class:B", "a:b:c"]
)
def test_backend_rejects_a_malformed_adapter(adapter: str) -> None:
    with pytest.raises(ValueError, match="malformed"):
        BackendContribution(name="my_lab", adapter=adapter)


def test_backend_rejects_the_manifest_of_another_backend() -> None:
    with pytest.raises(ValueError, match="carries the manifest of backend 'other'"):
        BackendContribution(name="my_lab", adapter="a.b:C", manifest=BackendManifest(name="other"))


def test_backend_rejects_a_manifest_of_another_type() -> None:
    with pytest.raises(TypeError, match="not a BackendManifest"):
        BackendContribution(
            name="my_lab",
            adapter="a.b:C",
            manifest={"name": "my_lab"},  # ty: ignore[invalid-argument-type]
        )


@pytest.mark.parametrize("module", ["", "my_lab.tasks:Task", "my lab.tasks", "my_lab..tasks"])
def test_backend_rejects_a_malformed_task_module(module: str) -> None:
    with pytest.raises(ValueError, match="task module"):
        BackendContribution(name="my_lab", adapter="a.b:C", task_modules=(module,))


def test_backend_rejects_a_task_module_list() -> None:
    with pytest.raises(TypeError, match="task_modules must be a tuple"):
        BackendContribution(
            name="my_lab",
            adapter="a.b:C",
            task_modules=["my_lab.tasks"],  # ty: ignore[invalid-argument-type]
        )


@pytest.mark.parametrize("name", ["", "My-lab", "my--lab", "-lab", None])
def test_scheduler_rejects_a_malformed_name(name: object) -> None:
    with pytest.raises(ValueError, match="scheduler plugin name"):
        SchedulerContribution(name=name, target="a.b:C")  # ty: ignore[invalid-argument-type]


def test_scheduler_rejects_a_malformed_target() -> None:
    with pytest.raises(ValueError, match="malformed"):
        SchedulerContribution(name="my-lab-1q", target="my_lab.scheduling")


@pytest.mark.parametrize("name", ["", "Notify", "notify slack", None])
def test_hook_rejects_a_malformed_name(name: object) -> None:
    with pytest.raises(ValueError, match="hook name"):
        HookContribution(name=name, target="a.b:c")  # ty: ignore[invalid-argument-type]


def test_hook_rejects_a_malformed_target() -> None:
    with pytest.raises(ValueError, match="malformed"):
        HookContribution(name="notify", target="a.b")


@pytest.mark.parametrize("events", [("",), ("  ",), (1,)])
def test_hook_rejects_a_malformed_event(events: tuple[object, ...]) -> None:
    with pytest.raises(ValueError, match="event"):
        HookContribution(
            name="notify",
            target="a.b:c",
            events=events,  # ty: ignore[invalid-argument-type]
        )


def test_hook_rejects_an_event_list() -> None:
    with pytest.raises(TypeError, match="events must be a tuple"):
        HookContribution(
            name="notify",
            target="a.b:c",
            events=["run.done"],  # ty: ignore[invalid-argument-type]
        )


@pytest.mark.parametrize("backend", ["", "Qubex", "my-lab", None])
def test_tasks_reject_a_malformed_backend_name(backend: object) -> None:
    with pytest.raises(ValueError, match="task backend name"):
        TaskContribution(backend=backend, modules=("my_lab.tasks",))  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize("module", ["", "my_lab.tasks:register", "my lab.tasks", "my_lab..tasks"])
def test_tasks_reject_a_malformed_module(module: str) -> None:
    with pytest.raises(ValueError, match="is malformed"):
        TaskContribution(backend="qubex", modules=(module,))


def test_tasks_require_a_tuple_of_distinct_modules() -> None:
    with pytest.raises(TypeError, match="must be a tuple"):
        TaskContribution(backend="qubex", modules=["my_lab.tasks"])  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="at least one module"):
        TaskContribution(backend="qubex", modules=())
    with pytest.raises(ValueError, match="more than once"):
        TaskContribution(backend="qubex", modules=("my_lab.tasks", "my_lab.tasks"))


def test_spec_rejects_tasks_for_its_own_backend() -> None:
    backend = BackendContribution(name="my_lab", adapter="a.b:C")
    tasks = TaskContribution(backend="my_lab", modules=("my_lab.tasks",))

    with pytest.raises(ValueError, match=r"BackendContribution\.task_modules"):
        _spec(backends=(backend,), tasks=(tasks,))
