"""Building task parameter specs from shared parameter definitions."""

import dataclasses

import pytest

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    ParameterDef,
    Unit,
    inputs,
    outputs,
)

frequency = ParameterDef(name="qubit_frequency", unit=Unit.GHz, description="Qubit frequency")
duration = ParameterDef(name="hpi_duration", unit=Unit.ns, description="HPI duration")
word = ParameterDef(name="capture_word", unit="word", description="Word", value_type="int")


def test_bare_definition_is_a_required_input_with_shared_metadata() -> None:
    assert inputs(frequency, word) == {
        "qubit_frequency": InputParameterSpec.required_database(
            unit=Unit.GHz, description="Qubit frequency"
        ),
        "capture_word": InputParameterSpec.required_database(
            unit="word", description="Word", value_type="int"
        ),
    }


def test_resolution_modifiers_carry_defaults_and_overrides() -> None:
    specs = inputs(
        frequency.or_default(0, fallback_parameter_names=("resonator_frequency",)),
        duration.optional(ui_group="Pulse", ui_group_collapsed=True),
    )

    assert specs["qubit_frequency"] == InputParameterSpec.database_or_default(
        default=0,
        unit=Unit.GHz,
        description="Qubit frequency",
        fallback_parameter_names=("resonator_frequency",),
    )
    assert specs["hpi_duration"] == InputParameterSpec.database_optional(
        unit=Unit.ns, description="HPI duration", ui_group="Pulse", ui_group_collapsed=True
    )


def test_keyword_inputs_read_the_definition_name_under_a_local_key() -> None:
    specs = inputs(
        duration.role("target"),
        control_hpi_duration=duration.role("control").required(
            parameter_aliases=("hpi_length",), user_override="forbidden"
        ),
        shots=InputParameterSpec.default_only(default=1024, unit=Unit.au),
    )

    assert list(specs) == ["hpi_duration", "control_hpi_duration", "shots"]
    assert specs["hpi_duration"].parameter_name == ""
    assert specs["hpi_duration"].qid_role == "target"
    control = specs["control_hpi_duration"]
    assert control.parameter_name == "hpi_duration"
    assert control.qid_role == "control"
    assert control.parameter_aliases == ("hpi_length",)
    assert control.user_override == "forbidden"
    assert control.resolution == "database_required"
    assert specs["shots"] == InputParameterSpec.default_only(default=1024, unit=Unit.au)


def test_modifiers_compose_without_changing_the_definition() -> None:
    ref = frequency.optional(less_than=10.0).role("control").with_description("Local")

    spec = inputs(ref)["qubit_frequency"]

    assert (spec.resolution, spec.qid_role, spec.description) == (
        "database_optional",
        "control",
        "Local",
    )
    assert spec.less_than == 10.0
    assert frequency == ParameterDef(
        name="qubit_frequency", unit=Unit.GHz, description="Qubit frequency"
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        frequency.name = "other"  # ty: ignore[invalid-assignment]


def test_outputs_publish_definitions_with_output_modifiers() -> None:
    specs = outputs(
        frequency.publish("qubit_frequency", "control_frequency"),
        duration.role("coupling").with_default(None).with_description("Measured"),
        custom=OutputParameterSpec(unit=Unit.au, description="Custom"),
    )

    assert specs == {
        "qubit_frequency": OutputParameterSpec(
            unit=Unit.GHz,
            description="Qubit frequency",
            publish_targets=("qubit_frequency", "control_frequency"),
        ),
        "hpi_duration": OutputParameterSpec(
            unit=Unit.ns, description="Measured", qid_role="coupling", default=None
        ),
        "custom": OutputParameterSpec(unit=Unit.au, description="Custom"),
    }


def test_duplicate_keys_are_rejected() -> None:
    with pytest.raises(ValueError, match="'qubit_frequency' is declared more than once"):
        inputs(frequency, frequency.role("control"))
    with pytest.raises(ValueError, match="'qubit_frequency' is declared more than once"):
        inputs(frequency, qubit_frequency=frequency.optional())
    with pytest.raises(ValueError, match="'hpi_duration' is declared more than once"):
        outputs(duration, duration.role("coupling"))


def test_modifiers_are_checked_against_the_spec_kind() -> None:
    with pytest.raises(TypeError, match="output-only modifier"):
        inputs(frequency.publish("control_frequency"))
    with pytest.raises(TypeError, match="input-only modifier"):
        outputs(frequency.optional())
    with pytest.raises(TypeError, match="Unsupported input overrides: unit"):
        frequency.required(unit=Unit.MHz)


def test_output_definitions_keep_their_own_name() -> None:
    with pytest.raises(ValueError, match="'renamed' must be published as 'qubit_frequency'"):
        outputs(renamed=frequency)


def test_input_role_is_validated_by_the_spec() -> None:
    with pytest.raises(ValueError, match="qid_role"):
        inputs(frequency.role("neighbor"))


def test_an_input_voids_the_outputs_unless_declared_otherwise() -> None:
    specs = inputs(frequency.required(invalidates_outputs=False), duration)

    assert specs["qubit_frequency"] == InputParameterSpec.required_database(
        unit=Unit.GHz, description="Qubit frequency", invalidates_outputs=False
    )
    assert specs["hpi_duration"].invalidates_outputs is True
