"""Tests for converting database inputs into the unit a task declares."""

from typing import Any, ClassVar

import pytest
from test_base import ConcreteQubexTask

from qdash.plugin_sdk import InputParameterModel, InputParameterSpec, Unit


class UnitAwareInputTask(ConcreteQubexTask):
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {
        "qubit_frequency": InputParameterSpec.required_database(unit=Unit.GHz),
        "t1": InputParameterSpec.database_or_default(default=100.0, unit=Unit.us),
        "anharmonicity": InputParameterSpec.database_optional(unit=Unit.GHz),
        "amplitude": InputParameterSpec.required_database(unit=Unit.au),
        "unitless": InputParameterSpec.required_database(),
    }


_BASE_SOURCE: dict[str, dict[str, Any]] = {
    "qubit_frequency": {"value": 5.0, "unit": "GHz"},
    "t1": {"value": 100.0, "unit": "μs"},
    "anharmonicity": {"value": -0.3, "unit": "GHz"},
    "amplitude": {"value": 0.1, "unit": "a.u."},
    "unitless": {"value": 7.0, "unit": ""},
}


def _resolve(**overrides: dict[str, Any]) -> dict[str, InputParameterModel]:
    task = UnitAwareInputTask()
    task._populate_parameters({"": [{**_BASE_SOURCE, **overrides}]})
    return task.input_parameters


@pytest.mark.parametrize(
    ("name", "stored", "expected_value", "expected_unit"),
    [
        ("qubit_frequency", {"value": 5123.4, "unit": "MHz"}, 5.1234, "GHz"),
        ("qubit_frequency", {"value": 5_000_000.0, "unit": "KHz"}, 5.0, "GHz"),
        ("t1", {"value": 25500.0, "unit": "ns"}, 25.5, "μs"),
        ("t1", {"value": 25.5, "unit": "us"}, 25.5, "μs"),
        ("anharmonicity", {"value": -300.0, "unit": "MHz"}, -0.3, "GHz"),
    ],
)
def test_compatible_database_units_convert_to_the_declared_unit(
    name: str, stored: dict[str, Any], expected_value: float, expected_unit: str
) -> None:
    parameter = _resolve(**{name: stored})[name]

    assert parameter.value == pytest.approx(expected_value)
    assert parameter.unit == expected_unit


def test_matching_units_are_unchanged() -> None:
    parameters = _resolve(t1={"value": 40.0, "unit": "μs"})

    assert parameters["qubit_frequency"].value == 5.0
    assert parameters["qubit_frequency"].unit == "GHz"
    assert parameters["t1"].value == 40.0
    assert parameters["t1"].unit == "μs"


@pytest.mark.parametrize(
    ("name", "stored"),
    [
        ("qubit_frequency", {"value": 5.0}),
        ("qubit_frequency", {"value": 5.0, "unit": ""}),
        ("t1", {"value": 40.0, "unit": "   "}),
        ("t1", {"value": 40.0, "unit": None}),
    ],
)
def test_frequency_and_time_values_without_a_stored_unit_fail(
    name: str, stored: dict[str, Any]
) -> None:
    with pytest.raises(ValueError, match=f"Input '{name}' has no stored unit"):
        _resolve(**{name: stored})


@pytest.mark.parametrize(
    "stored",
    [
        {"value": -0.35953},
        {"value": -0.35953, "unit": ""},
        {"value": -0.3, "unit": "a.u."},
        {"value": -0.3, "unit": "furlongs"},
    ],
)
def test_optional_input_with_unreadable_unit_stays_unset(
    stored: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING"):
        parameters = _resolve(anharmonicity=stored)

    assert parameters["anharmonicity"].value is None
    assert "Ignoring optional input 'anharmonicity'" in caplog.text
    assert parameters["qubit_frequency"].value == 5.0


@pytest.mark.parametrize("stored", [{"value": 7.0}, {"value": 7.0, "unit": ""}])
def test_unitless_declaration_accepts_a_value_without_unit(stored: dict[str, Any]) -> None:
    parameter = _resolve(unitless=stored)["unitless"]

    assert parameter.value == 7.0
    assert parameter.unit == ""


def test_non_scaled_declaration_reads_its_own_stored_unit() -> None:
    parameter = _resolve()["amplitude"]

    assert parameter.value == 0.1
    assert parameter.unit == "a.u."


@pytest.mark.parametrize(
    ("name", "stored", "message"),
    [
        ("amplitude", {"value": 0.2}, "has no stored unit"),
        ("amplitude", {"value": 0.2, "unit": ""}, "has no stored unit"),
        ("amplitude", {"value": 0.2, "unit": "mV"}, "does not convert"),
        ("unitless", {"value": 7.0, "unit": "MHz"}, "does not convert"),
    ],
)
def test_non_scaled_declaration_rejects_a_missing_or_different_stored_unit(
    name: str, stored: dict[str, Any], message: str
) -> None:
    # Only frequency and time scale; any other unit is read only in the unit it was stored in.
    with pytest.raises(ValueError, match=f"Input '{name}' .*{message}"):
        _resolve(**{name: stored})


def test_record_without_a_value_keeps_the_declared_default() -> None:
    parameter = _resolve(t1={"unit": "ns", "error": 3.0})["t1"]

    assert parameter.value == 100.0
    assert parameter.unit == "μs"
    assert parameter.error is None


@pytest.mark.parametrize(
    ("name", "stored", "expected_error"),
    [
        ("qubit_frequency", {"value": 5.0, "unit": "GHz", "error": 0.02}, 0.02),
        ("t1", {"value": 25.5, "unit": "us", "error": 1.5}, 1.5),
        ("qubit_frequency", {"value": 5000.0, "unit": "MHz", "error": 20.0}, 0.02),
        ("qubit_frequency", {"value": 5_000_000.0, "unit": "KHz", "error": 2000.0}, 0.002),
        ("t1", {"value": 25500.0, "unit": "ns", "error": 1500.0}, 1.5),
    ],
)
def test_database_error_is_kept_in_the_declared_unit(
    name: str, stored: dict[str, Any], expected_error: float
) -> None:
    parameter = _resolve(**{name: stored})[name]

    assert parameter.error == pytest.approx(expected_error)


@pytest.mark.parametrize(
    "stored",
    [{"value": 5000.0, "unit": "MHz", "error": None}, {"value": 5000.0, "unit": "MHz"}],
)
def test_unreported_database_error_stays_none(stored: dict[str, Any]) -> None:
    parameter = _resolve(qubit_frequency=stored)["qubit_frequency"]

    assert parameter.value == pytest.approx(5.0)
    assert parameter.error is None


def test_record_with_a_null_value_is_not_stored() -> None:
    parameters = _resolve(anharmonicity={"value": None, "unit": "MHz"})

    assert parameters["anharmonicity"].value is None
    assert parameters["anharmonicity"].unit == "GHz"


@pytest.mark.parametrize(
    ("name", "stored"),
    [
        ("qubit_frequency", {"value": 32.0, "unit": "ns"}),
        ("t1", {"value": 0.1, "unit": "GHz"}),
        ("qubit_frequency", {"value": 5.0, "unit": "furlongs"}),
    ],
)
def test_incompatible_database_units_fail(name: str, stored: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=f"Input '{name}' is stored in"):
        _resolve(**{name: stored})


@pytest.mark.parametrize(
    ("name", "stored", "expected_value", "expected_error"),
    [
        ("qubit_frequency", {"value": "5123.4", "unit": "MHz"}, 5.1234, None),
        ("qubit_frequency", {"value": " 5.0 ", "unit": "GHz", "error": "0.02"}, 5.0, 0.02),
        ("t1", {"value": "25500", "unit": "ns", "error": "1500"}, 25.5, 1.5),
        ("anharmonicity", {"value": "-359.53", "unit": "MHz"}, -0.35953, None),
    ],
)
def test_numeric_strings_convert_like_numbers(
    name: str, stored: dict[str, Any], expected_value: float, expected_error: float | None
) -> None:
    parameter = _resolve(**{name: stored})[name]

    assert parameter.value == pytest.approx(expected_value)
    if expected_error is None:
        assert parameter.error is None
    else:
        assert parameter.error == pytest.approx(expected_error)


@pytest.mark.parametrize("stored", [{"value": "5.0"}, {"value": "5.0", "unit": ""}])
def test_numeric_string_without_a_stored_unit_fails(stored: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="'qubit_frequency' has no stored unit"):
        _resolve(qubit_frequency=stored)


@pytest.mark.parametrize(
    "stored",
    [
        {"value": "-0.35953"},
        {"value": "-0.35953", "unit": ""},
        {"value": "oops", "unit": "a.u."},
        {"value": "oops", "unit": "GHz"},
    ],
)
def test_optional_input_with_unreadable_string_stays_unset(stored: dict[str, Any]) -> None:
    assert _resolve(anharmonicity=stored)["anharmonicity"].value is None
