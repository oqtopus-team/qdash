"""Plugins describe live task classes, including function-built ones, as catalog entries."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from pydantic import ValidationError

from qdash.plugin_sdk import (
    TASK_CATALOG_VERSION,
    BackendSpec,
    BaseTask,
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
    TaskCatalogEntry,
    TaskDocumentation,
    TaskSpec,
    Unit,
    build_plugin_task_catalog,
    calibration_task,
    make_task,
    task_catalog_entry_from_task,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

BACKEND = "catalog_lab"


@pytest.fixture(autouse=True)
def restore_registry() -> Iterator[None]:
    saved = {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}
    yield
    BaseTask.registry.clear()
    BaseTask.registry.update(saved)


def test_entry_from_task_matches_the_source_parser_format() -> None:
    class LabRabi(BaseTask):
        """Measure Rabi oscillations.

        Fits the amplitude.
        """

        name = "LabRabi"
        backend = BACKEND
        task_type = "qubit"
        input_spec: ClassVar = {
            "qubit_frequency": InputParameterSpec.required_database(
                unit=Unit.GHz, description="Qubit frequency", parameter_aliases=("f01",)
            ),
            "drive_amplitude": InputParameterSpec.database_or_default(default=0.1),
        }
        run_spec: ClassVar = {
            "shots": RunParameterSpec(value_type="int", default=1024, description="Shots"),
            "durations": RunParameterSpec(value_type="range", default=(0, 100, 10)),
        }
        output_spec: ClassVar = {"rabi_amplitude": OutputParameterSpec()}

    entry = task_catalog_entry_from_task(LabRabi, file_path="rabi.py")

    assert entry.to_catalog_dict() == {
        "name": "LabRabi",
        "class_name": "LabRabi",
        "task_type": "qubit",
        "description": "Measure Rabi oscillations.\n\nFits the amplitude.",
        "documentation": None,
        "file_path": "rabi.py",
        "input_parameters": {
            "qubit_frequency": {
                "resolution": "database_required",
                "user_override": "allowed",
                "default_value": None,
                "unit": "GHz",
                "description": "Qubit frequency",
                "parameter_aliases": ["f01"],
            },
            "drive_amplitude": {
                "resolution": "database_or_default",
                "user_override": "allowed",
                "default_value": 0.1,
            },
        },
        "run_parameters": {
            "shots": {"value_type": "int", "description": "Shots", "value": 1024},
            "durations": {"value_type": "range", "value": [0, 100, 10]},
        },
        "output_parameters": ["rabi_amplitude"],
    }


def test_documentation_describes_a_generated_task() -> None:
    echo = make_task(
        lambda backend, qid: None,
        name="LabEcho",
        backend=BACKEND,
        task_type="coupling",
        documentation=TaskDocumentation(description="Echo.", prerequisites=("LabRabi",)),
    )

    entry = task_catalog_entry_from_task(echo)

    assert (entry.class_name, entry.task_type, entry.description) == (
        "LabEcho",
        "coupling",
        "Echo.",
    )
    assert entry.to_catalog_dict()["documentation"] == {
        "description": "Echo.",
        "when_to_use": "",
        "prerequisites": ["LabRabi"],
        "evaluation_guidance": "",
    }


def test_function_docstring_describes_a_decorated_task() -> None:
    @calibration_task(name="LabT1", backend=BACKEND, output_spec={"t1": OutputParameterSpec()})
    def lab_t1(backend: object, qid: str) -> None:
        """Measure T1."""

    entry = task_catalog_entry_from_task(lab_t1)

    assert (entry.name, entry.class_name, entry.description) == ("LabT1", "lab_t1", "Measure T1.")
    assert entry.output_parameters == ["t1"]


def test_entry_defaults_its_description_to_the_documentation() -> None:
    entry = TaskCatalogEntry.model_validate(
        {"name": "Manual", "class_name": "Manual", "documentation": {"description": "Doc."}}
    )

    assert entry.description == "Doc."
    with pytest.raises(ValidationError):
        TaskCatalogEntry.model_validate({"name": "Manual", "class_name": "Manual", "category": "x"})


def test_build_catalog_sorts_tasks_and_is_json_ready() -> None:
    generated = [
        make_task(lambda b, q: None, name=f"Gen{index}", backend=BACKEND, module=__name__)
        for index in (2, 0, 1)
    ]
    manual = TaskCatalogEntry(name="Alpha", class_name="Alpha", task_type="system")

    catalog = build_plugin_task_catalog(BACKEND, [*generated, manual])

    assert catalog["version"] == TASK_CATALOG_VERSION == 1
    assert list(catalog["backends"]) == [BACKEND]
    assert [task["name"] for task in catalog["backends"][BACKEND]] == [
        "Alpha",
        "Gen0",
        "Gen1",
        "Gen2",
    ]
    assert json.loads(json.dumps(catalog)) == catalog
    assert build_plugin_task_catalog(BACKEND, list(reversed([*generated, manual]))) == catalog


def test_build_catalog_rejects_mismatches() -> None:
    other = make_task(lambda b, q: None, name="Other", backend="elsewhere", module=__name__)
    entry = TaskCatalogEntry(name="Twice", class_name="Twice")

    with pytest.raises(ValueError, match="elsewhere"):
        build_plugin_task_catalog(BACKEND, [other])
    with pytest.raises(ValueError, match="twice"):
        build_plugin_task_catalog(BACKEND, [entry, entry])
    not_a_task: Any = object()
    with pytest.raises(TypeError):
        build_plugin_task_catalog(BACKEND, [not_a_task])
    with pytest.raises(ValueError, match="non-empty"):
        build_plugin_task_catalog("", [])


def test_unnamed_task_classes_are_not_catalogued() -> None:
    class Intermediate(BaseTask):
        backend = BACKEND

    with pytest.raises(ValueError, match="no task name"):
        task_catalog_entry_from_task(Intermediate)
    not_a_task: Any = object
    with pytest.raises(TypeError):
        task_catalog_entry_from_task(not_a_task)


def test_specs_take_catalog_references_without_importing_them() -> None:
    backend = BackendSpec(
        name="catalog_lab",
        adapter="missing_package.backend:Backend",
        task_catalog="missing_package.catalog:CATALOG",
    )
    tasks = TaskSpec(
        backend="qubex", modules=("missing_package.tasks",), catalog="missing_package.c:build"
    )

    assert backend.task_catalog == "missing_package.catalog:CATALOG"
    assert tasks.catalog == "missing_package.c:build"
    with pytest.raises(ValueError, match="task catalog"):
        BackendSpec(name="catalog_lab", adapter="a.b:C", task_catalog="no-colon")
    with pytest.raises(ValueError, match="catalog"):
        TaskSpec(backend="qubex", modules=("a.b",), catalog="a.b:")
