"""Tests for the parameter projection the audit timeline's measurement events carry."""

from __future__ import annotations

from qdash.api.services.audit_timeline import scalar_parameters
from qdash.datamodel.task import TaskResultOutputParameterModel


def test_a_reported_zero_error_is_kept_and_a_missing_one_is_left_out():
    items, dropped = scalar_parameters(
        {
            "zx90_gate_fidelity": {"value": 0.99, "error": 0.0, "unit": ""},
            "t1": {"value": 50.0, "error": 2.0, "unit": "us"},
            "x90_gate_fidelity": {"value": 0.998, "error": None},
            "t2_echo": {"value": 40.0},
            "stored": TaskResultOutputParameterModel(value=1.5),
        }
    )

    assert dropped == 0
    assert items["zx90_gate_fidelity"] == {"value": 0.99, "error": 0.0}
    assert items["t1"] == {"value": 50.0, "unit": "us", "error": 2.0}
    assert items["x90_gate_fidelity"] == {"value": 0.998}
    assert items["t2_echo"] == {"value": 40.0}
    assert items["stored"] == {"value": 1.5}
