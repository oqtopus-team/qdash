import math
from typing import Any

import pytest

from qdash.workflow.worker.flows.push_props.create_props import (
    coupling_field_map,
    qubit_field_map,
)
from qdash.workflow.worker.flows.push_props.models import CouplingProperties, QubitProperties
from qdash.workflow.worker.flows.push_props.processor import _process_data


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
