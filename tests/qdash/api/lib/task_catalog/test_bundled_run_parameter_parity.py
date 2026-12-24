"""The static catalog publishes every bundled Qubex task's run parameters as it runs them.

The API serves the bundled tasks from the statically generated catalog, and checks run
overrides against its ``value_type``. A drift from the runtime ``run_spec`` would let an
override through that the task then rejects or misreads, so every bundled task is compared.
"""

from functools import cache
from pathlib import Path
from typing import Any

import pytest

from qdash.api.lib.task_catalog import (
    TaskCatalog,
    build_task_catalog,
    bundled_task_directories,
    task_inheritance,
)
from qdash.plugin_sdk import BaseTask, RunParameterSpec

ROOT = Path(__file__).resolve().parents[5]
BUNDLED_MODULES = {
    "qubex": "qdash_qubex.tasks.",
    "qubex_emulator": "qdash_qubex_emulator.tasks.",
}
# The static catalog leaves out a field equal to its declaration default.
_FIELD_DEFAULTS = {
    "unit": RunParameterSpec.model_fields["unit"].default,
    "description": RunParameterSpec.model_fields["description"].default,
}


@cache
def _static_catalog() -> TaskCatalog:
    import qdash_qubex.tasks  # noqa: F401 - registers the qubex tasks
    import qdash_qubex_emulator.tasks  # noqa: F401 - registers the emulator tasks

    return build_task_catalog(ROOT / "src/qdash/workflow/calibtasks", bundled_task_directories())


def _runtime_class(backend: str, name: str) -> type[BaseTask]:
    """The class that runs ``name`` on ``backend``, following task inheritance."""
    prefix = BUNDLED_MODULES[backend]
    cls = BaseTask.registry.get(backend, {}).get(name)
    if cls is not None and cls.__module__.startswith(prefix):
        return cls
    parent = task_inheritance().get(backend)
    if parent is None:
        pytest.fail(f"{backend}.{name} is in the static catalog but not registered")
    return _runtime_class(parent, name)


def _bundled_tasks() -> list[tuple[str, str]]:
    catalog = _static_catalog()
    return [
        (backend, str(task["name"]))
        for backend in BUNDLED_MODULES
        for task in catalog["backends"][backend]
    ]


def test_every_registered_bundled_task_is_in_the_static_catalog() -> None:
    catalog = _static_catalog()
    for backend, prefix in BUNDLED_MODULES.items():
        static = {task["name"] for task in catalog["backends"][backend]}
        registered = {
            name
            for name, cls in BaseTask.registry.get(backend, {}).items()
            if cls.__module__.startswith(prefix)
        }
        assert registered
        assert registered <= static, backend


@pytest.mark.parametrize(("backend", "name"), _bundled_tasks())
def test_static_run_parameters_match_the_runtime_run_spec(backend: str, name: str) -> None:
    [entry] = [task for task in _static_catalog()["backends"][backend] if task["name"] == name]
    static = entry["run_parameters"]
    assert isinstance(static, dict)
    run_spec = _runtime_class(backend, name).run_spec

    assert list(static) == list(run_spec)
    for key, spec in run_spec.items():
        metadata: dict[str, Any] = static[key]
        # value_type is always published: the API type-checks run overrides against it.
        assert metadata.get("value_type") == spec.value_type, key
        assert "value" in metadata, key
        assert metadata["value"] == spec.model_dump(mode="json")["default"], key
        for field, default in _FIELD_DEFAULTS.items():
            assert metadata.get(field, default) == getattr(spec, field), f"{key}.{field}"
