"""Qubex input resolution on top of the SDK's resolve_database_inputs."""

from typing import Any

import pytest
from pydantic import ValidationError

from qdash.plugin_sdk import InputParameterModel, InputParameterSpec
from qdash_qubex.tasks._runtime.input_loading import (
    coupling_role_data_sources,
    populate_input_parameters,
    qubit_role_data_sources,
    resolve_available_inputs,
    resolve_stored_record,
)

FREQUENCY = InputParameterSpec.required_database(unit="GHz")
OPTIONAL_FREQUENCY = InputParameterSpec.database_optional(unit="GHz")


def _populate(
    declarations: dict[str, InputParameterSpec], sources: Any
) -> dict[str, InputParameterModel]:
    models = {name: declaration.create_model() for name, declaration in declarations.items()}
    populate_input_parameters(models, declarations, sources)
    return models


@pytest.mark.parametrize("role", ["control", "target"])
def test_qubit_role_reads_its_qubit_before_the_coupling(role: str) -> None:
    declaration = InputParameterSpec.required_database(
        qid_role=role, unit="GHz", fallback_parameter_names=("qubit_frequency",)
    )
    qubit = {"qubit_frequency": {"value": 5.0, "unit": "GHz"}}
    coupling = {"frequency": {"value": 5.5, "unit": "GHz"}}
    sources = coupling_role_data_sources(
        qubit if role == "control" else {}, qubit if role == "target" else {}, coupling
    )

    model = _populate({"frequency": declaration}, sources)["frequency"]

    # The canonical name on the coupling wins over a fallback name on the qubit.
    assert model.value == 5.5
    assert model.parameter_name == "frequency"
    assert model.qid_role == role


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ({"value": 5_000_000.0, "unit": "KHz"}, 5.0),
        ({"value": "5123.4", "unit": "MHz"}, 5.1234),
        ({"value": 5.0, "unit": "GHz", "error": "0.02"}, 5.0),
    ],
)
def test_stored_records_are_converted_through_the_sdk(
    stored: dict[str, Any], expected: float
) -> None:
    model = _populate({"frequency": FREQUENCY}, qubit_role_data_sources({"frequency": stored}))[
        "frequency"
    ]

    assert model.value == pytest.approx(expected)
    assert model.unit == "GHz"


@pytest.mark.parametrize(
    ("stored", "match"),
    [
        ({"value": 5.0}, "has no stored unit"),
        ({"value": 5.0, "unit": "ns"}, "does not convert"),
        ({"value": 5.0, "unit": "furlongs"}, "unknown unit"),
    ],
)
def test_required_input_with_unreadable_unit_raises(stored: dict[str, Any], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        _populate({"frequency": FREQUENCY}, qubit_role_data_sources({"frequency": stored}))


@pytest.mark.parametrize(
    "stored",
    [{"value": 5.0}, {"value": 5.0, "unit": "ns"}, {"value": "oops", "unit": "GHz"}],
)
def test_optional_input_with_malformed_record_is_ignored_with_a_warning(
    stored: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING"):
        model = _populate(
            {"frequency": OPTIONAL_FREQUENCY}, qubit_role_data_sources({"frequency": stored})
        )["frequency"]

    assert model.value is None
    assert "Ignoring optional input 'frequency' for role 'self'" in caplog.text


@pytest.mark.parametrize(
    "stored", [{}, {"frequency": {"value": None, "unit": "GHz"}}, {"frequency": 5.0}]
)
def test_required_input_without_a_stored_value_names_its_role(stored: dict[str, Any]) -> None:
    declaration = InputParameterSpec.required_database(qid_role="target", unit="GHz")

    with pytest.raises(
        ValueError,
        match="Required input parameter 'frequency' for role 'target' was not found",
    ):
        _populate({"frequency": declaration}, coupling_role_data_sources({}, stored, {}))


def test_resolve_available_inputs_skips_missing_and_invalid_inputs() -> None:
    declarations = {
        "stored": FREQUENCY,
        "missing": FREQUENCY,
        "bad_unit": FREQUENCY,
        "optional_bad": OPTIONAL_FREQUENCY,
    }
    calibration = {
        "stored": {"value": 5100.0, "unit": "MHz"},
        "bad_unit": {"value": 5.0, "unit": "ns"},
        "optional_bad": {"value": 5.0},
    }

    resolved = resolve_available_inputs(declarations, qubit_role_data_sources(calibration))

    assert list(resolved) == ["stored"]
    assert resolved["stored"].value == pytest.approx(5.1)


def test_resolve_stored_record_reads_one_record_under_any_name() -> None:
    model = resolve_stored_record(
        "resonator_frequency", OPTIONAL_FREQUENCY, {"value": 10200, "unit": "MHz"}
    )

    assert model is not None
    assert model.value == pytest.approx(10.2)
    assert model.parameter_name == "resonator_frequency"
    assert resolve_stored_record("frequency", FREQUENCY, {"value": None}) is None
    with pytest.raises(ValidationError):
        resolve_stored_record("frequency", FREQUENCY, {"value": "oops", "unit": "GHz"})
