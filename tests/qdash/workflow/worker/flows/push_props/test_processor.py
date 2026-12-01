import math

import pytest

from qdash.workflow.worker.flows.push_props.create_props import qubit_field_map
from qdash.workflow.worker.flows.push_props.models import QubitProperties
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
