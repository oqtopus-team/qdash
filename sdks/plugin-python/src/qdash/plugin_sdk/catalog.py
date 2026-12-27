"""Describe a plugin's tasks to the QDash task catalog without source parsing.

QDash lists a backend's tasks by parsing the task sources, which cannot see a task class
built at run time, such as one generated per protocol of a third-party library. A plugin
publishes such tasks itself: it names a catalog in ``BackendSpec.task_catalog`` or
``TaskSpec.catalog``, built from :class:`TaskCatalogEntry` records.
:func:`task_catalog_entry_from_task` describes a live task class, and :func:`build_plugin_task_catalog` assembles a ``version: 1`` catalog document,
the format of the ``task_catalog.json`` files QDash generates for its bundled tasks::

    catalog = build_plugin_task_catalog("my_lab", [CheckLabRabi, *GENERATED_TASKS])
    Path("task_catalog.json").write_text(json.dumps(catalog, indent=2, sort_keys=True))

Shipping the written file and naming it in the spec keeps the QDash API from importing the
task modules and their dependencies.
"""

from __future__ import annotations

import inspect
from collections.abc import Mapping, Sequence
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field, model_validator

from qdash.plugin_sdk.parameters import InputParameterSpec, RunParameterSpec, TaskDocumentation
from qdash.plugin_sdk.task import BaseTask

__all__ = [
    "TASK_CATALOG_VERSION",
    "TaskCatalogEntry",
    "build_plugin_task_catalog",
    "task_catalog_entry_from_task",
]

TASK_CATALOG_VERSION: Final = 1
"""Schema version of the catalog documents :func:`build_plugin_task_catalog` returns."""

# Fields an input's catalog metadata always carries, as the source parser publishes them.
_INPUT_POLICY_FIELDS: Final = ("resolution", "user_override")


class TaskCatalogEntry(BaseModel):
    """One task as the QDash task catalog lists it.

    The fields match a task of a ``version: 1`` catalog document.

    Attributes:
        name: Task name.
        class_name: Name of the task class.
        task_type: ``"qubit"``, ``"coupling"``, ``"global"``, ``"system"``, or ``"mux"``.
        description: Short description. Defaults to ``documentation.description``.
        documentation: Structured guidance, when the task declares any.
        file_path: Where the task is defined, relative to the plugin's task package; empty
            for a generated task.
        input_parameters: Metadata of each calibration input, by name, such as
            ``{"resolution": "database_required", "user_override": "allowed",
            "default_value": None, "unit": "GHz"}``.
        run_parameters: Metadata of each run parameter, by name, with its default as
            ``value``.
        output_parameters: Names of the calibration values the task writes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    class_name: str = Field(min_length=1)
    task_type: str | None = None
    description: str | None = None
    documentation: TaskDocumentation | None = None
    file_path: str = ""
    input_parameters: dict[str, dict[str, Any]] = Field(default_factory=dict)
    run_parameters: dict[str, dict[str, Any]] = Field(default_factory=dict)
    output_parameters: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _describe_from_documentation(cls, data: Any) -> Any:
        """Default ``description`` to the documentation's, as the catalog generator does."""
        if not isinstance(data, Mapping) or data.get("description") is not None:
            return data
        documentation = data.get("documentation")
        if isinstance(documentation, TaskDocumentation):
            return {**data, "description": documentation.description}
        if isinstance(documentation, Mapping) and isinstance(documentation.get("description"), str):
            return {**data, "description": documentation["description"]}
        return data

    def to_catalog_dict(self) -> dict[str, Any]:
        """Return the entry as a JSON-ready task of a catalog document."""
        return self.model_dump(mode="json")


def _input_metadata(spec: InputParameterSpec) -> dict[str, Any]:
    metadata = spec.model_dump(mode="json", exclude_defaults=True)
    metadata.pop("default", None)
    for field in _INPUT_POLICY_FIELDS:
        metadata[field] = getattr(spec, field)
    metadata["default_value"] = spec.model_dump(mode="json", include={"default"})["default"]
    return metadata


def _run_metadata(spec: RunParameterSpec) -> dict[str, Any]:
    metadata = spec.model_dump(mode="json", exclude_defaults=True)
    metadata.pop("default", None)
    # Always present, even for the default "float": QDash checks run overrides against it,
    # and a missing value_type would let any override through.
    metadata["value_type"] = spec.value_type
    metadata["value"] = spec.model_dump(mode="json", include={"default"})["default"]
    return metadata


def task_catalog_entry_from_task(
    task_cls: type[BaseTask], *, file_path: str = ""
) -> TaskCatalogEntry:
    """Describe a task class, hand-written or built from a function, for the catalog.

    The description is ``documentation.description`` when the class declares documentation,
    otherwise its docstring.

    Raises:
        TypeError: ``task_cls`` is not a ``BaseTask`` subclass.
        ValueError: ``task_cls`` has no task name.
    """
    if not (isinstance(task_cls, type) and issubclass(task_cls, BaseTask)):
        msg = f"Expected a BaseTask subclass, got {task_cls!r}"
        raise TypeError(msg)
    if not task_cls.name:
        msg = f"{task_cls.__name__} has no task name; only named tasks are listed"
        raise ValueError(msg)
    documentation = task_cls.documentation
    docstring = task_cls.__dict__.get("__doc__")
    description = (
        documentation.description
        if documentation is not None
        else (inspect.cleandoc(docstring) if isinstance(docstring, str) else None)
    )
    return TaskCatalogEntry(
        name=task_cls.name,
        class_name=task_cls.__name__,
        task_type=getattr(task_cls, "task_type", None),
        description=description,
        documentation=documentation,
        file_path=file_path,
        input_parameters={
            name: _input_metadata(spec) for name, spec in task_cls.input_spec.items()
        },
        run_parameters={name: _run_metadata(spec) for name, spec in task_cls.run_spec.items()},
        output_parameters=list(task_cls.output_spec),
    )


def build_plugin_task_catalog(
    backend: str, tasks: Sequence[type[BaseTask] | TaskCatalogEntry]
) -> dict[str, Any]:
    """Return a ``version: 1`` catalog document listing ``tasks`` for ``backend``.

    Tasks are sorted by name, so the same tasks always give the same document.

    Raises:
        ValueError: ``backend`` is empty, a task class runs on another backend, or two
            tasks share a name.
        TypeError: An item is neither a task class nor a ``TaskCatalogEntry``.
    """
    if not isinstance(backend, str) or not backend:
        msg = f"Catalog backend must be a non-empty string, got {backend!r}"
        raise ValueError(msg)
    entries: dict[str, TaskCatalogEntry] = {}
    for task in tasks:
        if isinstance(task, TaskCatalogEntry):
            entry = task
        elif isinstance(task, type) and issubclass(task, BaseTask):
            if task.backend != backend:
                msg = f"Task {task.name!r} runs on backend {task.backend!r}, not {backend!r}"
                raise ValueError(msg)
            entry = task_catalog_entry_from_task(task)
        else:
            msg = f"Expected a BaseTask subclass or TaskCatalogEntry, got {task!r}"
            raise TypeError(msg)
        if entry.name in entries:
            msg = f"Catalog for backend {backend!r} lists task {entry.name!r} twice"
            raise ValueError(msg)
        entries[entry.name] = entry
    return {
        "version": TASK_CATALOG_VERSION,
        "backends": {backend: [entries[name].to_catalog_dict() for name in sorted(entries)]},
    }
