import json
import math

import pytest
from pydantic import ValidationError

from qdash.common import units
from qdash.common.config.metrics import CdfGroup, EvaluationConfig, MetricMetadata
from qdash.common.units import (
    FREQUENCY_UNITS,
    TIME_UNITS,
    Unit,
    convert_param_value_for_yaml,
    convert_unit,
    is_frequency_unit,
    is_time_unit,
    parse_unit,
    pint_unit_name,
    to_qubex_base,
    unit_family,
)
from qdash.datamodel.task import OutputParameterSpec, RunParameterSpec

GREEK_MU_US = "μs"
MICRO_SIGN_US = "µs"


def test_unit_values_are_the_stored_strings() -> None:
    assert Unit.us == GREEK_MU_US
    assert Unit.au == "a.u."
    assert Unit.none == ""
    assert json.dumps({"unit": Unit.MHz_per_au}) == '{"unit": "MHz/a.u."}'


@pytest.mark.parametrize("member", list(Unit), ids=lambda member: member.name)
def test_module_exports_every_member_by_name(member: Unit) -> None:
    assert getattr(units, member.name) is member
    assert member.name in units.__all__


def test_module_aliases_read_like_physical_units() -> None:
    assert units.GHz is Unit.GHz
    assert units.us == GREEK_MU_US
    assert units.MHz_per_au == "MHz/a.u."
    assert units.none == ""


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
        (Unit.ndelay, None),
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
        (3, Unit.ndelay, Unit.ndelay, 3.0),
    ],
)
def test_convert_unit_is_exact_for_decimal_ratios(
    value: float, source: Unit | str, target: Unit | str, expected: float
) -> None:
    # Exact equality: a power-of-ten ratio must not leave float noise such as 25499.999...
    assert convert_unit(value, source, target) == expected


@pytest.mark.parametrize(
    ("source", "target"),
    [(Unit.ns, Unit.GHz), (Unit.au, Unit.ns), (Unit.ndelay, Unit.ns), (Unit.word, Unit.ns)],
)
def test_convert_unit_rejects_incompatible_dimensions(source: Unit, target: Unit) -> None:
    with pytest.raises(ValueError, match="Cannot convert"):
        convert_unit(1.0, source, target)


def test_convert_unit_rejects_unknown_units() -> None:
    with pytest.raises(ValueError, match="Unknown unit"):
        convert_unit(1.0, "invalid", Unit.ns)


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
    with pytest.raises(ValueError, match="finite number"):
        to_qubex_base(value, Unit.GHz)
    with pytest.raises(ValueError, match="finite number"):
        convert_param_value_for_yaml(value, Unit.us, None)
    with pytest.raises(ValueError, match="finite number"):
        convert_param_value_for_yaml(value, Unit.au, None)
    with pytest.raises(ValueError, match="finite number"):
        convert_param_value_for_yaml(value, None, None)


@pytest.mark.parametrize(
    ("value", "unit", "expected"),
    [
        (5.0, Unit.MHz, 0.005),
        (8e9, "Hz", 8.0),
        (25.5, GREEK_MU_US, 25500.0),
        (2.0, "mhz", 0.002),
        (0.3, Unit.au, 0.3),
        (4.0, Unit.ndelay, 4.0),
    ],
)
def test_to_qubex_base(value: float, unit: Unit | str, expected: float) -> None:
    assert to_qubex_base(value, unit) == expected


@pytest.mark.parametrize(
    ("param_unit", "file_unit", "expected"),
    [
        (GREEK_MU_US, None, 25500.0),
        (GREEK_MU_US, "us", 25.5),
        (GREEK_MU_US, MICRO_SIGN_US, 25.5),
        (MICRO_SIGN_US, "ms", 0.0255),
        ("us", "ns", 25500.0),
        ("MHz", "", 0.0255),
        ("mhz", "MHz", 25.5),
        ("a.u.", "ns", 25.5),
        ("", None, 25.5),
    ],
)
def test_convert_param_value_for_yaml(
    param_unit: str, file_unit: str | None, expected: float
) -> None:
    assert convert_param_value_for_yaml(25.5, param_unit, file_unit) == expected


def test_convert_param_value_for_yaml_leaves_strings_and_unitless_values() -> None:
    assert convert_param_value_for_yaml("label", GREEK_MU_US, None) == "label"
    assert type(convert_param_value_for_yaml(3, None, "ns")) is int
    assert convert_param_value_for_yaml(3, None, "ns") == 3


def test_convert_param_value_for_yaml_rejects_greek_mu_file_unit() -> None:
    with pytest.raises(ValueError, match="Qubex does not recognize"):
        convert_param_value_for_yaml(25.5, GREEK_MU_US, GREEK_MU_US)


@pytest.mark.parametrize("file_unit", ["GHz", "a.u.", "invalid"])
def test_convert_param_value_for_yaml_rejects_incompatible_file_unit(file_unit: str) -> None:
    with pytest.raises(ValueError, match="Cannot convert"):
        convert_param_value_for_yaml(25.5, GREEK_MU_US, file_unit)


def test_parameter_specs_validate_units_and_store_plain_strings() -> None:
    spec = OutputParameterSpec(unit=GREEK_MU_US)

    assert spec.unit is Unit.us
    assert type(spec.create_model().unit) is str
    assert OutputParameterSpec().unit is Unit.none
    assert RunParameterSpec(unit=Unit.ndelay).model_dump(mode="json")["unit"] == "ndelay"


@pytest.mark.parametrize("unit", ["KHz", "us", "8 ns"])
def test_parameter_specs_reject_non_canonical_units(unit: str) -> None:
    with pytest.raises(ValidationError):
        OutputParameterSpec(unit=unit)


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
