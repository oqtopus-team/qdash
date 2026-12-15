"""Task parameters may declare a custom unit label besides the canonical ``Unit`` values."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from qdash.plugin_sdk import (
    BaseTask,
    InputParameterSpec,
    OutputParameterSpec,
    ParameterDef,
    ParameterSpec,
    RunParameterSpec,
    Unit,
    build_plugin_task_catalog,
    calibration_task,
    convert_unit,
    inputs,
    is_frequency_unit,
    is_time_unit,
    normalize_unit_label,
    outputs,
    unit_family,
)
from qdash.plugin_sdk.units import MAX_UNIT_LABEL_LENGTH, scaled_unit

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

BACKEND = "unit_lab"
CUSTOM_UNITS = ("V", "mV", "dBm", "mW", "MHz/V", "cycles", "Ω")
INVALID_UNITS: tuple[object, ...] = (
    "m\nV",
    "dB\x00m",
    "a\u2028b",
    # Control characters at either end must not be trimmed away before the check.
    "\n",
    "\t",
    "\u2028",
    "\u2029",
    "\r",
    "\x7f",
    "GHz\t",
    "\nGHz",
    "dBm\n",
    "\tdBm",
    "x" * (MAX_UNIT_LABEL_LENGTH + 1),
    "KHz",
    "ghz",
    3,
    None,
    1.5,
)

SPEC_FACTORIES: dict[str, Callable[[object], ParameterSpec]] = {
    "ParameterSpec": lambda unit: ParameterSpec.model_validate({"unit": unit}),
    "InputParameterSpec": lambda unit: InputParameterSpec.model_validate(
        {
            "unit": unit,
            "resolution": "database_required",
            "user_override": "allowed",
            "default": None,
        }
    ),
    "OutputParameterSpec": lambda unit: OutputParameterSpec.model_validate({"unit": unit}),
    "RunParameterSpec": lambda unit: RunParameterSpec.model_validate({"unit": unit}),
}


@pytest.fixture(autouse=True)
def restore_registry() -> Iterator[None]:
    saved = {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}
    yield
    BaseTask.registry.clear()
    BaseTask.registry.update(saved)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (Unit.GHz, Unit.GHz),
        ("GHz", Unit.GHz),
        ("us", Unit.us),
        ("µs", Unit.us),
        (" μs ", Unit.us),
        (" GHz ", Unit.GHz),
        ("", Unit.none),
        ("   ", Unit.none),
        ("a.u.", Unit.au),
    ],
)
def test_a_known_spelling_becomes_its_canonical_unit(raw: Unit | str, expected: Unit) -> None:
    normalized = normalize_unit_label(raw)

    assert normalized is expected


@pytest.mark.parametrize("raw", CUSTOM_UNITS)
def test_a_custom_label_is_kept_as_a_plain_string(raw: str) -> None:
    normalized = normalize_unit_label(f" {raw} ")

    assert normalized == raw
    assert not isinstance(normalized, Unit)


def test_a_label_of_the_maximum_length_is_accepted() -> None:
    label = "x" * MAX_UNIT_LABEL_LENGTH

    assert normalize_unit_label(label) == label


@pytest.mark.parametrize("raw", INVALID_UNITS)
def test_an_invalid_label_is_rejected(raw: Any) -> None:
    with pytest.raises(ValueError, match=r"[Uu]nit"):
        normalize_unit_label(raw)


@pytest.mark.parametrize("raw", CUSTOM_UNITS)
def test_custom_labels_are_outside_the_converted_families(raw: str) -> None:
    assert not is_frequency_unit(raw)
    assert not is_time_unit(raw)
    assert unit_family(raw) is None
    assert scaled_unit(raw) is None
    with pytest.raises(ValueError, match="Unknown unit"):
        convert_unit(1.0, raw, Unit.GHz)


@pytest.mark.parametrize("factory", SPEC_FACTORIES.values(), ids=SPEC_FACTORIES.keys())
def test_every_spec_takes_a_custom_unit(factory: Callable[[object], ParameterSpec]) -> None:
    custom = factory("dBm")
    alias = factory("us")

    assert custom.unit == "dBm"
    assert alias.unit is Unit.us
    assert custom.model_dump(mode="json")["unit"] == "dBm"
    assert alias.model_dump(mode="json")["unit"] == "μs"
    assert factory("").unit is Unit.none


@pytest.mark.parametrize("factory", SPEC_FACTORIES.values(), ids=SPEC_FACTORIES.keys())
@pytest.mark.parametrize("raw", INVALID_UNITS)
def test_every_spec_rejects_an_invalid_unit(
    factory: Callable[[object], ParameterSpec], raw: object
) -> None:
    with pytest.raises(ValidationError, match=r"[Uu]nit"):
        factory(raw)


def test_a_spec_without_a_unit_keeps_the_empty_unit() -> None:
    assert OutputParameterSpec().unit is Unit.none


def test_runtime_models_carry_the_custom_unit() -> None:
    run = RunParameterSpec(unit="mV", default=1.0).create_model()
    output = OutputParameterSpec(unit="dBm").create_model()
    required = InputParameterSpec.required_database(unit="MHz/V").create_model()

    assert (run.unit, output.unit, required.unit) == ("mV", "dBm", "MHz/V")


def test_a_parameter_def_normalizes_its_unit() -> None:
    power = ParameterDef("drive_power", "dBm", "Drive power")
    duration = ParameterDef("pulse_duration", "us", "Pulse duration")

    assert power.unit == "dBm"
    assert duration.unit is Unit.us
    assert inputs(power)["drive_power"].unit == "dBm"
    assert outputs(duration)["pulse_duration"].unit is Unit.us


@pytest.mark.parametrize("raw", INVALID_UNITS)
def test_a_parameter_def_rejects_an_invalid_unit(raw: Any) -> None:
    with pytest.raises(ValueError, match=r"[Uu]nit"):
        ParameterDef("bad", raw, "Bad unit")


def test_a_function_task_publishes_custom_units_in_its_catalog() -> None:
    bias = ParameterDef("flux_bias", "mV", "Flux bias")

    @calibration_task(
        name="FluxSweep",
        backend=BACKEND,
        input_spec=inputs(bias.or_default(0.0)),
        run_spec={"power": RunParameterSpec(unit="dBm", value_type="float", default=-20.0)},
        output_spec={"tunability": OutputParameterSpec(unit="MHz/V", description="Slope")},
    )
    def flux_sweep(backend: object, qid: str) -> dict[str, object]:
        return {"tunability": 12.5}

    catalog = build_plugin_task_catalog(BACKEND, [flux_sweep])
    (task,) = json.loads(json.dumps(catalog))["backends"][BACKEND]

    assert flux_sweep.output_spec["tunability"].unit == "MHz/V"
    assert task["input_parameters"]["flux_bias"]["unit"] == "mV"
    assert task["run_parameters"]["power"]["unit"] == "dBm"
