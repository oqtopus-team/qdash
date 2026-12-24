"""resolve_database_inputs and the optional batch support of BaseTask."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseTask,
    InputParameterSpec,
    ParameterDef,
    PostProcessResult,
    RunResult,
    Unit,
    inputs,
    resolve_database_inputs,
)

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseBackend

QUBIT_FREQUENCY = ParameterDef(name="qubit_frequency", unit=Unit.GHz, description="Frequency")
T1 = ParameterDef(name="t1", unit=Unit.us, description="T1 time")
SPEC = inputs(
    QUBIT_FREQUENCY.required(parameter_aliases=("legacy_qubit_frequency",)),
    T1.optional(),
)


def _models(spec: dict[str, InputParameterSpec]) -> dict[str, Any]:
    return {key: declaration.create_model() for key, declaration in spec.items()}


def test_stored_values_convert_to_the_declared_unit() -> None:
    stored = {
        "qubit_frequency": {"value": 5200.0, "error": 1.0, "unit": "MHz", "task_id": "t-1"},
        "t1": {"value": 40000.0, "unit": "ns", "execution_id": "e-1"},
    }

    resolved = resolve_database_inputs(SPEC, stored, _models(SPEC))

    frequency = resolved.inputs["qubit_frequency"]
    assert frequency.value == pytest.approx(5.2)
    assert frequency.error == pytest.approx(0.001)
    assert frequency.unit == Unit.GHz
    assert frequency.task_id == "t-1"
    assert resolved.inputs["t1"].value == pytest.approx(40.0)
    assert resolved.inputs["t1"].execution_id == "e-1"
    assert resolved.missing == ()
    resolved.raise_for_missing()


def test_an_alias_is_read_and_recorded_as_the_parameter_name() -> None:
    stored = {"legacy_qubit_frequency": {"value": 5.1, "unit": "GHz"}}

    resolved = resolve_database_inputs(SPEC, stored, _models(SPEC))

    assert resolved.inputs["qubit_frequency"].value == 5.1
    assert resolved.inputs["qubit_frequency"].parameter_name == "legacy_qubit_frequency"


def test_a_primary_record_without_a_value_falls_through_to_a_populated_alias() -> None:
    stored = {
        "qubit_frequency": {"value": None},
        "legacy_qubit_frequency": {"value": 5.0, "unit": "GHz"},
    }

    resolved = resolve_database_inputs(SPEC, stored, _models(SPEC))

    assert resolved.inputs["qubit_frequency"].value == 5.0
    assert resolved.inputs["qubit_frequency"].parameter_name == "legacy_qubit_frequency"
    assert resolved.missing == ()


def test_a_missing_required_input_keeps_the_stored_ones_then_raises() -> None:
    current = _models(SPEC)
    stored = {"t1": {"value": 45.0, "unit": "us"}}

    resolved = resolve_database_inputs(SPEC, stored, current)

    assert resolved.missing == ("qubit_frequency",)
    assert resolved.inputs["t1"].value == 45.0
    assert resolved.inputs["qubit_frequency"] is current["qubit_frequency"]
    assert current["t1"].value is None
    with pytest.raises(ValueError, match="'qubit_frequency' was not found"):
        resolved.raise_for_missing()


def test_a_measured_zero_is_a_value_and_none_is_missing() -> None:
    stored = {"qubit_frequency": {"value": 0.0, "unit": "GHz"}, "t1": {"value": None}}

    resolved = resolve_database_inputs(SPEC, stored, _models(SPEC))

    assert resolved.inputs["qubit_frequency"].value == 0.0
    assert resolved.inputs["t1"].value is None
    assert resolved.missing == ()


@pytest.mark.parametrize(
    ("unit", "message"),
    [("ns", "does not convert"), ("furlongs", "unknown unit")],
)
def test_an_unconvertible_stored_unit_fails(unit: str, message: str) -> None:
    stored = {"qubit_frequency": {"value": 5.0, "unit": unit}}

    with pytest.raises(ValueError, match=message):
        resolve_database_inputs(SPEC, stored, _models(SPEC))


def test_default_only_inputs_never_read_the_database() -> None:
    spec = inputs(shots=InputParameterSpec.default_only(default=10, unit=Unit.none))
    current = _models(spec)

    resolved = resolve_database_inputs(spec, {"shots": {"value": 99}}, current)

    assert resolved.inputs["shots"].value == 10


class _SingleQubitTask(BaseTask):
    """Implements only the required methods; an empty name keeps it out of the registry."""

    name = ""
    task_type = "qubit"

    @override
    def resolve_inputs(self, backend: BaseBackend, qid: str) -> None:
        pass

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result=None)

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return PostProcessResult(output_parameters={})


def test_batch_support_is_optional() -> None:
    assert not _SingleQubitTask.supports_batch_run()
    assert _SingleQubitTask().batch_runner is None


QUBIT_FREQUENCY_HZ = ParameterDef(name="qubit_frequency", unit=Unit.Hz, description="Frequency")
AMPLITUDE = ParameterDef(name="amplitude", unit=Unit.au, description="Amplitude")
SHOTS = ParameterDef(name="shots", unit=Unit.none, description="Shots")
VOLTAGE = ParameterDef(name="voltage", unit="mV", description="Voltage")
STRICT_SPEC = inputs(
    QUBIT_FREQUENCY_HZ.required(),
    AMPLITUDE.optional(),
    SHOTS.optional(),
    VOLTAGE.optional(),
)


def test_a_numeric_string_is_converted_like_the_number_it_parses_to() -> None:
    stored = {"qubit_frequency": {"value": "5.1", "error": "0.002", "unit": "GHz"}}

    resolved = resolve_database_inputs(STRICT_SPEC, stored, _models(STRICT_SPEC))

    frequency = resolved.inputs["qubit_frequency"]
    assert frequency.value == pytest.approx(5.1e9)
    assert frequency.error == pytest.approx(2e6)
    assert frequency.unit == Unit.Hz


def test_a_numeric_string_in_the_declared_unit_is_kept_as_its_number() -> None:
    stored = {"qubit_frequency": {"value": " 5100000000 ", "unit": "Hz"}}

    resolved = resolve_database_inputs(STRICT_SPEC, stored, _models(STRICT_SPEC))

    assert resolved.inputs["qubit_frequency"].value == pytest.approx(5.1e9)


def test_a_numeric_string_in_an_incompatible_unit_fails() -> None:
    stored = {"qubit_frequency": {"value": "5.1", "unit": "ns"}}

    with pytest.raises(ValueError, match="does not convert"):
        resolve_database_inputs(STRICT_SPEC, stored, _models(STRICT_SPEC))


@pytest.mark.parametrize("record", [{"value": 5.1}, {"value": 5.1, "unit": ""}, {"value": "5.1"}])
def test_a_frequency_without_a_stored_unit_is_not_relabelled(record: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="no stored unit"):
        resolve_database_inputs(STRICT_SPEC, {"qubit_frequency": record}, _models(STRICT_SPEC))


def test_a_value_without_a_stored_unit_is_not_relabelled_with_a_declared_label() -> None:
    stored = {"qubit_frequency": {"value": 5e9, "unit": "Hz"}, "amplitude": {"value": 0.3}}

    with pytest.raises(ValueError, match="'amplitude' has no stored unit"):
        resolve_database_inputs(STRICT_SPEC, stored, _models(STRICT_SPEC))


def test_a_dimensionless_input_accepts_a_value_without_a_stored_unit() -> None:
    stored = {
        "qubit_frequency": {"value": 5e9, "unit": "Hz"},
        "shots": {"value": 1024},
        "voltage": {"value": "1.5", "unit": "mV"},
    }

    resolved = resolve_database_inputs(STRICT_SPEC, stored, _models(STRICT_SPEC))

    assert resolved.inputs["shots"].value == 1024
    assert resolved.inputs["voltage"].value == pytest.approx(1.5)
    assert resolved.inputs["voltage"].unit == "mV"


@pytest.mark.parametrize(("key", "unit"), [("amplitude", "%"), ("voltage", "V"), ("shots", "ns")])
def test_a_label_that_is_not_the_declared_unit_fails(key: str, unit: str) -> None:
    stored = {"qubit_frequency": {"value": 5e9, "unit": "Hz"}, key: {"value": 1.0, "unit": unit}}

    with pytest.raises(ValueError, match="does not convert"):
        resolve_database_inputs(STRICT_SPEC, stored, _models(STRICT_SPEC))


def test_the_legacy_kilohertz_spelling_converts() -> None:
    stored = {"qubit_frequency": {"value": 5_100_000.0, "unit": "KHz"}}

    resolved = resolve_database_inputs(STRICT_SPEC, stored, _models(STRICT_SPEC))

    assert resolved.inputs["qubit_frequency"].value == pytest.approx(5.1e9)


def test_a_non_string_stored_unit_is_an_unknown_unit() -> None:
    stored = {"qubit_frequency": {"value": 5e9, "unit": 9}}

    with pytest.raises(ValueError, match="unknown unit '9'"):
        resolve_database_inputs(STRICT_SPEC, stored, _models(STRICT_SPEC))
