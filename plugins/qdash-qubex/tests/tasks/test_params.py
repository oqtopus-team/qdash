"""Guardrails keeping Qubex task declarations consistent with the parameter registry."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from qdash.api.lib.task_catalog import RABI_NORMALIZATION_INPUT_UNITS
from qdash.common.units import convert_unit
from qdash.plugin_sdk import CANONICAL_PARAMETERS, BaseTask, ParameterDef, Unit, unit_family
from qdash_qubex.tasks import params
from qdash_qubex.tasks.base import RABI_CONTEXT_PARAMETERS

ROOT = Path(__file__).resolve().parents[4]
METRICS_PATH = ROOT / "config/domain/metrics.yaml"
# QuEL-1 capture delay counts are backend-specific, so they are custom labels, not ``Unit`` members.
QUEL1_CUSTOM_UNITS = frozenset({"ndelay", "word"})
# Tests register their own Qubex task classes; only the packaged tasks are checked.
QUBEX_TASKS = sorted(
    (name, task)
    for name, task in BaseTask.registry["qubex"].items()
    if task.__module__.startswith("qdash_qubex.tasks.")
)


def _declared_parameters() -> dict[str, ParameterDef]:
    return {
        attribute: value
        for attribute, value in vars(params).items()
        if isinstance(value, ParameterDef)
    }


def _produced_parameters() -> set[str]:
    return {name for _, task in QUBEX_TASKS for name in task.output_spec}


def test_registry_definitions_are_complete_and_named_after_their_attribute() -> None:
    declared = _declared_parameters()

    assert dict(params.ALL_PARAMS) == {value.name: value for value in declared.values()}
    for attribute, definition in declared.items():
        assert definition.name == attribute
        if definition.unit in QUEL1_CUSTOM_UNITS:
            assert not isinstance(definition.unit, Unit), attribute
        else:
            assert isinstance(definition.unit, Unit), attribute
        assert definition.description.strip(), attribute
        assert definition.value_type in {"float", "int"}, attribute


def test_registry_reexports_the_canonical_definitions() -> None:
    declared = _declared_parameters()

    assert set(params.__all__) == {*declared, "ALL_PARAMS"}
    for name, canonical in CANONICAL_PARAMETERS.items():
        assert declared.get(name) is canonical, name


def test_every_qubex_task_declares_registry_units() -> None:
    assert len(QUBEX_TASKS) > 50
    mismatches: list[str] = []
    for task_name, task in QUBEX_TASKS:
        declared: list[tuple[str, str, Unit | str, str]] = [
            (key, key, spec.unit, spec.value_type) for key, spec in task.output_spec.items()
        ]
        declared += [
            (key, spec.parameter_name or key, spec.unit, spec.value_type)
            for key, spec in task.input_spec.items()
            if spec.resolution != "default_only"
        ]
        for key, name, unit, value_type in declared:
            definition = params.ALL_PARAMS.get(name)
            if definition is None:
                mismatches.append(f"{task_name}.{key}: {name} is not in the Qubex registry")
            elif (unit, value_type) != (definition.unit, definition.value_type):
                mismatches.append(
                    f"{task_name}.{key}: {unit!r}/{value_type} != "
                    f"{definition.unit!r}/{definition.value_type}"
                )
    assert mismatches == []


def test_registry_is_used_by_at_least_one_qubex_task() -> None:
    consumed = _produced_parameters() | {
        spec.parameter_name or key
        for _, task in QUBEX_TASKS
        for key, spec in task.input_spec.items()
    }
    assert set(params.ALL_PARAMS) - consumed == set()


def _metrics() -> dict[str, Any]:
    config = yaml.safe_load(METRICS_PATH.read_text(encoding="utf-8"))
    return {**config["qubit_metrics"], **config["coupling_metrics"]}


def test_metrics_display_qubex_outputs_in_their_storage_unit() -> None:
    produced = _produced_parameters()
    checked = 0
    for name, metric in _metrics().items():
        if name not in produced:
            continue
        storage = params.ALL_PARAMS[name].unit
        display, scale = str(metric["unit"]), metric.get("scale", 1)
        assert isinstance(scale, (int, float)), name
        checked += 1
        if unit_family(storage) is not None:
            assert convert_unit(1.0, storage, display) == pytest.approx(scale), name
        elif display == Unit.percent:
            assert (storage, scale) in {(Unit.au, 100), (Unit.none, 100)}, name
        else:
            assert (display, scale) == (str(storage), 1), name
    assert checked > 30


def test_static_rabi_normalization_units_match_the_registry() -> None:
    registry_units = {definition.name: definition.unit for definition in RABI_CONTEXT_PARAMETERS}
    assert registry_units == RABI_NORMALIZATION_INPUT_UNITS
