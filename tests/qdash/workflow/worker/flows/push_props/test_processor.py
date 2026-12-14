import math
from typing import Any

import pytest

from qdash.common.config.metrics import EvaluationConfig, MetricMetadata
from qdash.workflow.worker.flows.push_props.create_props import (
    coupling_field_map,
    qubit_field_map,
)
from qdash.workflow.worker.flows.push_props.models import CouplingProperties, QubitProperties
from qdash.workflow.worker.flows.push_props.processor import (
    _process_data,
    metric_unit_families,
    metric_unit_family,
)


@pytest.mark.parametrize("t1", [math.nan, math.inf, -math.inf, True])
def test_invalid_time_drops_only_that_field(t1: float) -> None:
    raw = {
        "t1": {"value": t1, "unit": "μs"},
        "t2_echo": {"value": 25.5, "unit": "μs"},
        "qubit_frequency": {"value": 7.5, "unit": "GHz"},
    }

    props = _process_data(raw, qubit_field_map, QubitProperties)

    assert props.t1 is None
    assert props.t2_echo == 25500.0
    assert props.qubit_frequency == 7.5


def test_times_are_converted_from_microseconds_to_nanoseconds() -> None:
    raw = {"t1": {"value": 12.3, "unit": "μs"}, "t2_star": {"value": 1, "unit": "μs"}}

    props = _process_data(raw, qubit_field_map, QubitProperties)

    assert props.t1 == 12300.0
    assert props.t2_star == 1000.0


@pytest.mark.parametrize(
    "record",
    [{"value": -0.33, "unit": "GHz"}, {"value": -330.0, "unit": "MHz"}],
)
def test_anharmonicity_is_written_to_props_in_ghz(record: dict[str, Any]) -> None:
    props = _process_data({"qubit_anharmonicity": record}, qubit_field_map, QubitProperties)

    assert props.qubit_anharmonicity == pytest.approx(-0.33)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            {
                "static_zz_interaction": {"value": 0.0001, "unit": "GHz"},
                "qubit_qubit_coupling_strength": {"value": 0.005, "unit": "GHz"},
            },
            (0.0001, 0.005),
        ),
        (
            {
                "static_zz_interaction": {"value": 100.0, "unit": "kHz"},
                "qubit_qubit_coupling_strength": {"value": 5.0, "unit": "MHz"},
            },
            (0.0001, 0.005),
        ),
        # Legacy kilohertz spelling.
        ({"static_zz_interaction": {"value": 100.0, "unit": "KHz"}}, (0.0001, None)),
    ],
)
def test_coupling_frequencies_are_written_to_props_in_ghz(
    raw: dict[str, Any], expected: tuple[float, float | None]
) -> None:
    props = _process_data(raw, coupling_field_map, CouplingProperties)

    zz, strength = expected
    assert props.static_zz_interaction == pytest.approx(zz)
    assert props.qubit_qubit_coupling_strength == (
        None if strength is None else pytest.approx(strength)
    )


def test_invalid_frequency_drops_only_that_field() -> None:
    raw = {
        "qubit_anharmonicity": {"value": math.nan, "unit": "MHz"},
        "qubit_frequency": {"value": 7.5, "unit": "GHz"},
    }

    props = _process_data(raw, qubit_field_map, QubitProperties)

    assert props.qubit_anharmonicity is None
    assert props.qubit_frequency == 7.5


def test_values_without_a_frequency_unit_are_unchanged() -> None:
    raw = {
        "x90_gate_fidelity": {"value": 0.99, "unit": ""},
        "average_readout_fidelity": {"value": 0.97},
    }

    props = _process_data(raw, qubit_field_map, QubitProperties)

    assert props.x90_gate_fidelity == 0.99
    assert props.average_readout_fidelity == 0.97


@pytest.mark.parametrize("unit", [None, "", "  "])
def test_frequency_and_time_without_a_stored_unit_are_dropped(unit: str | None) -> None:
    # A seed import without a unit stored -0.35953 GHz; its scale cannot be trusted.
    unlabeled: dict[str, Any] = {"value": -0.35953}
    if unit is not None:
        unlabeled["unit"] = unit
    raw = {
        "qubit_anharmonicity": unlabeled,
        "t1": {**unlabeled, "value": 12.3},
        "qubit_frequency": {"value": 7.5, "unit": "GHz"},
    }

    props = _process_data(raw, qubit_field_map, QubitProperties)

    assert props.qubit_anharmonicity is None
    assert props.t1 is None
    assert props.qubit_frequency == 7.5


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        ({"value": 12.3, "unit": "μs"}, 12300.0),
        ({"value": 12.3, "unit": "us"}, 12300.0),
        ({"value": 12300.0, "unit": "ns"}, 12300.0),
        ({"value": 12.3, "unit": "GHz"}, None),
    ],
)
def test_times_are_converted_from_their_stored_unit(
    record: dict[str, Any], expected: float | None
) -> None:
    props = _process_data({"t1": record}, qubit_field_map, QubitProperties)

    assert props.t1 == (None if expected is None else pytest.approx(expected))


def test_fields_are_routed_by_their_metric_unit_family_not_their_name() -> None:
    # A time-like name is not a time, and a frequency need not be in a fixed name set.
    field_map = {"temperature": "t1", "relaxation": "t2_echo", "drive": "qubit_frequency"}
    raw = {
        "temperature": {"value": 12.0, "unit": "a.u."},
        "relaxation": {"value": 25.5, "unit": "μs"},
        "drive": {"value": 7500.0, "unit": "MHz"},
    }

    props = _process_data(
        raw,
        field_map,
        QubitProperties,
        unit_families={"temperature": None, "relaxation": "time", "drive": "frequency"},
    )

    assert props.t1 == 12.0
    assert props.t2_echo == pytest.approx(25500.0)
    assert props.qubit_frequency == pytest.approx(7.5)


def test_exported_fields_take_their_unit_family_from_metrics_yaml() -> None:
    families = metric_unit_families()

    assert {key: families.get(key) for key in qubit_field_map} == {
        "qubit_frequency": "frequency",
        "qubit_anharmonicity": "frequency",
        "t1": "time",
        "t1_average": "time",
        "t2_echo": "time",
        "t2_echo_average": "time",
        "t2_star": "time",
        "average_readout_fidelity": None,
        "x90_gate_fidelity": None,
        "x180_gate_fidelity": None,
    }
    assert {key: families.get(key) for key in coupling_field_map} == {
        "static_zz_interaction": "frequency",
        "qubit_qubit_coupling_strength": "frequency",
        "zx90_gate_fidelity": None,
        "bell_state_fidelity": None,
    }


def _metric(unit: str, scale: float) -> MetricMetadata:
    return MetricMetadata(
        title="metric", unit=unit, scale=scale, evaluation=EvaluationConfig(mode="none")
    )


@pytest.mark.parametrize(
    ("unit", "expected"),
    [("GHz", "frequency"), ("MHz", "frequency"), ("μs", "time"), ("%", None), ("dBm", None)],
)
def test_a_metric_family_depends_on_its_unit_not_its_display_scale(
    unit: str, expected: str | None
) -> None:
    # A display scale that no unit of the family produces must not hide the family.
    assert metric_unit_family(_metric(unit, scale=2)) == expected


def test_a_ghz_metric_with_an_unusual_scale_still_exports_in_ghz() -> None:
    families = {"qubit_frequency": metric_unit_family(_metric("GHz", scale=2))}

    converted = _process_data(
        {"qubit_frequency": {"value": 5000.0, "unit": "MHz"}},
        qubit_field_map,
        QubitProperties,
        unit_families=families,
    )
    unitless = _process_data(
        {"qubit_frequency": {"value": 5.0}},
        qubit_field_map,
        QubitProperties,
        unit_families=families,
    )

    assert converted.qubit_frequency == pytest.approx(5.0)
    assert unitless.qubit_frequency is None
