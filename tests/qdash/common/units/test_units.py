import json
import math
from types import SimpleNamespace

import pint
import pytest
from pydantic import ValidationError

from qdash.common.config.metrics import CdfGroup, EvaluationConfig, MetricMetadata
from qdash.common.units import convert as convert_module
from qdash.common.units import convert_unit, pint_unit_name
from qdash.plugin_sdk import (
    OutputParameterSpec,
    RunParameterSpec,
    Unit,
    is_frequency_unit,
    is_time_unit,
    parse_unit,
    unit_family,
)
from qdash.plugin_sdk.units import FREQUENCY_UNITS, TIME_UNITS

GREEK_MU_US = "μs"
MICRO_SIGN_US = "µs"


def test_unit_values_are_the_stored_strings() -> None:
    assert Unit.GHz == "GHz"
    assert Unit.us == GREEK_MU_US
    assert Unit.au == "a.u."
    assert Unit.none == ""
    assert json.dumps({"unit": Unit.MHz_per_au}) == '{"unit": "MHz/a.u."}'


def test_unit_families_do_not_overlap() -> None:
    assert {Unit.Hz, Unit.kHz, Unit.MHz, Unit.GHz} == FREQUENCY_UNITS
    assert {Unit.s, Unit.ms, Unit.us, Unit.ns} == TIME_UNITS
    assert not FREQUENCY_UNITS & TIME_UNITS


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("GHz", Unit.GHz),
        (" kHz ", Unit.kHz),
        (GREEK_MU_US, Unit.us),
        (MICRO_SIGN_US, Unit.us),
        ("us", Unit.us),
        ("", Unit.none),
        ("MHz/a.u.", Unit.MHz_per_au),
    ],
)
def test_parse_unit_canonicalizes_known_spellings(raw: str, expected: Unit) -> None:
    assert parse_unit(raw) is expected


@pytest.mark.parametrize("raw", ["KHz", "ghz", "invalid", "8 ns"])
def test_parse_unit_rejects_unknown_spellings(raw: str) -> None:
    with pytest.raises(ValueError, match="Unknown unit"):
        parse_unit(raw)


@pytest.mark.parametrize(
    ("unit", "family"),
    [
        (Unit.GHz, "frequency"),
        ("Hz", "frequency"),
        (MICRO_SIGN_US, "time"),
        (Unit.ns, "time"),
        ("ndelay", None),
        (Unit.au, None),
        ("invalid", None),
    ],
)
def test_unit_family(unit: Unit | str, family: str | None) -> None:
    assert unit_family(unit) == family
    assert is_frequency_unit(unit) is (family == "frequency")
    assert is_time_unit(unit) is (family == "time")


@pytest.mark.parametrize(
    ("label", "name"),
    [
        ("", "dimensionless"),
        ("%", "percent"),
        (GREEK_MU_US, "us"),
        (MICRO_SIGN_US, "us"),
        ("a.u.", "au"),
        ("KHz", "kHz"),
        ("MHz/a.u.", "MHz/au"),
        ("GHz", "GHz"),
    ],
)
def test_pint_unit_name(label: str, name: str) -> None:
    assert pint_unit_name(label) == name


@pytest.mark.parametrize(
    ("value", "source", "target", "expected"),
    [
        (25.5, Unit.us, Unit.ns, 25500.0),
        (25.5, GREEK_MU_US, Unit.ms, 0.0255),
        (1.5, Unit.GHz, Unit.MHz, 1500.0),
        (-1.5, Unit.MHz, Unit.GHz, -0.0015),
        (0.1, Unit.MHz, Unit.GHz, 0.0001),
        (7.123456789, Unit.GHz, Unit.Hz, 7123456789.0),
        (1, Unit.ms, Unit.ns, 1_000_000.0),
        (50, Unit.percent, Unit.none, 0.5),
        (2.0, Unit.MHz_per_au, "kHz/a.u.", 2000.0),
        (3, "ndelay", "ndelay", 3.0),
    ],
)
def test_convert_unit_is_exact_for_decimal_ratios(
    value: float, source: Unit | str, target: Unit | str, expected: float
) -> None:
    # Exact equality: a power-of-ten ratio must not leave float noise such as 25499.999...
    assert convert_unit(value, source, target) == expected


@pytest.mark.parametrize(
    ("source", "target"),
    [(Unit.ns, Unit.GHz), (Unit.au, Unit.ns), ("ndelay", Unit.ns), ("word", Unit.ns)],
)
def test_convert_unit_rejects_incompatible_dimensions(
    source: Unit | str, target: Unit | str
) -> None:
    with pytest.raises(ValueError, match="Cannot convert"):
        convert_unit(1.0, source, target)


def test_convert_unit_rejects_unknown_units() -> None:
    with pytest.raises(ValueError, match="Unknown unit"):
        convert_unit(1.0, "invalid", Unit.ns)


@pytest.mark.parametrize(
    "malformed", ["ns (", "ns)", "1/", '"', "ns ** **", "ns +", "ns / / us", "1/0", "ns ** 0"]
)
def test_convert_unit_reports_malformed_units_as_value_errors(malformed: str) -> None:
    with pytest.raises(ValueError, match="Malformed unit"):
        convert_unit(1.0, malformed, Unit.us)


def test_convert_unit_translates_pint_definition_syntax_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Pint 0.26 reports malformed expressions as DefinitionSyntaxError, while the 0.25 release
    # resolved on Python 3.11 raises other errors, so force it to cover every interpreter.
    def _raise_definition_syntax_error(*_args: object) -> object:
        raise pint.errors.DefinitionSyntaxError("unexpected token")

    monkeypatch.setattr(
        convert_module, "ureg", SimpleNamespace(Quantity=_raise_definition_syntax_error)
    )
    with pytest.raises(ValueError, match="Malformed unit") as exc_info:
        convert_unit(1.0, "ns", Unit.us)
    assert not isinstance(exc_info.value, pint.errors.PintError)


def test_decibels_convert_only_to_decibels() -> None:
    assert convert_unit(10, Unit.dB, Unit.dB) == 10.0


@pytest.mark.parametrize(
    ("source", "target"),
    [(Unit.dB, Unit.none), (Unit.none, Unit.dB), (Unit.dB, Unit.percent), (Unit.au, Unit.dB)],
)
def test_decibels_are_not_converted_linearly(source: Unit, target: Unit) -> None:
    # Whether dB is a power or an amplitude ratio is unknown, so no linear value exists.
    with pytest.raises(ValueError, match="logarithmic units convert only to themselves"):
        convert_unit(10, source, target)


@pytest.mark.parametrize("value", [True, False, math.nan, math.inf, -math.inf])
def test_conversions_reject_bool_and_non_finite_values(value: float) -> None:
    with pytest.raises(ValueError, match="finite number"):
        convert_unit(value, Unit.us, Unit.ns)


def test_parameter_specs_validate_units_and_store_plain_strings() -> None:
    spec = OutputParameterSpec(unit=GREEK_MU_US)

    assert spec.unit is Unit.us
    assert type(spec.create_model().unit) is str
    assert OutputParameterSpec().unit is Unit.none
    assert RunParameterSpec(unit="ndelay").model_dump(mode="json")["unit"] == "ndelay"


@pytest.mark.parametrize("unit", ["KHz", "ghz", "NS", "m\nV"])
def test_parameter_specs_reject_miscased_and_unprintable_units(unit: str) -> None:
    with pytest.raises(ValidationError):
        OutputParameterSpec(unit=unit)


@pytest.mark.parametrize(
    ("unit", "expected"),
    [("us", Unit.us), ("8 ns", "8 ns"), ("dBm", "dBm"), ("ndelay", "ndelay"), ("word", "word")],
)
def test_parameter_specs_normalize_aliases_and_keep_custom_labels(
    unit: str, expected: Unit | str
) -> None:
    spec_unit = OutputParameterSpec(unit=unit).unit
    assert spec_unit == expected
    assert isinstance(spec_unit, Unit) is isinstance(expected, Unit)


def test_metrics_config_units_are_validated() -> None:
    evaluation = EvaluationConfig(mode="maximize")

    metadata = MetricMetadata.model_validate(
        {"title": "T1", "unit": GREEK_MU_US, "scale": 1e6, "evaluation": evaluation}
    )
    assert metadata.unit is Unit.us
    assert CdfGroup(id="t1", title="T1", unit=Unit.us, metrics=["t1"]).unit is Unit.us
    with pytest.raises(ValidationError):
        MetricMetadata.model_validate(
            {"title": "T1", "unit": "KHz", "scale": 1.0, "evaluation": evaluation}
        )
