"""Tests for the measured values the calibration session detail read projects per experiment.

``measure`` reads task results only. These tests pin which output parameters it projects
(declared ones in their order, or every numeric one), which task each value comes from, and
that a reported zero uncertainty stays distinct from a missing one for every parameter name.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from qdash.api.services.calibration_audit_search import measure

if TYPE_CHECKING:
    from qdash.api.services.calibration_audit_records import AuditTaskProjection

BASE = datetime(2026, 11, 20, tzinfo=UTC)


def _task(
    task_id: str,
    minute: int,
    outputs: dict[str, Any],
    *,
    status: str = "completed",
    name: str = "CreateZX90",
) -> AuditTaskProjection:
    return {
        "task_id": task_id,
        "name": name,
        "status": status,
        "qid": "0-1",
        "execution_id": "exec-1",
        "start_at": BASE + timedelta(minutes=minute),
        "end_at": BASE + timedelta(minutes=minute, seconds=30),
        "elapsed_time": 30.0,
        "output_parameters": outputs,
    }


def test_without_tracked_parameters_every_numeric_output_is_projected_by_name():
    tasks = [
        _task(
            "t-rb",
            0,
            {
                "x90_gate_fidelity": {"value": 0.998, "error": 0.001, "unit": ""},
                "zx90_gate_fidelity_v2": {"value": 0.991, "unit": ""},
                "label": {"value": "not a number"},
                "trace": {"value": [1.0, 2.0]},
                "flag": {"value": True},
            },
        ),
        _task("t-cr", 1, {"cr_amplitude": {"value": 0.42, "unit": ""}}),
    ]

    measured = measure(None, [], tasks)

    assert list(measured.measurements) == [
        "cr_amplitude",
        "x90_gate_fidelity",
        "zx90_gate_fidelity_v2",
    ]
    fidelity = measured.measurements["x90_gate_fidelity"]
    assert (fidelity.value, fidelity.error, fidelity.task_id) == (0.998, 0.001, "t-rb")
    assert measured.measurements["cr_amplitude"].task_id == "t-cr"


def test_tracked_parameters_keep_their_order_and_leave_out_unmeasured_ones():
    tasks = [
        _task(
            "t-zx90",
            0,
            {
                "zx90_gate_time": {"value": 224.0, "unit": "ns"},
                "cr_duration": {"value": 192.0, "unit": "ns"},
                "untracked": {"value": 1.0},
            },
        ),
        _task("t-cr", 1, {"cr_amplitude": {"value": 0.42}}),
    ]

    measured = measure(
        None,
        [],
        tasks,
        tracked_parameters=["cr_amplitude", "zx90_gate_fidelity", "zx90_gate_time", "cr_duration"],
    )

    assert list(measured.measurements) == ["cr_amplitude", "zx90_gate_time", "cr_duration"]
    assert measured.measurements["zx90_gate_time"].unit == "ns"


def test_the_latest_completed_task_with_a_numeric_value_wins():
    tasks = [
        _task("t-first", 0, {"zx90_gate_fidelity": {"value": 0.95}}),
        _task("t-second", 1, {"zx90_gate_fidelity": {"value": 0.97}}),
        _task("t-failed", 2, {"zx90_gate_fidelity": {"value": 0.99}}, status="failed"),
        _task("t-blank", 3, {"zx90_gate_fidelity": {"value": None}}),
    ]

    for tracked in ((), ("zx90_gate_fidelity",)):
        measured = measure(None, [], tasks, tracked_parameters=tracked)
        value = measured.measurements["zx90_gate_fidelity"]
        assert (value.value, value.task_id) == (0.97, "t-second")


def test_a_reported_zero_error_is_kept_and_a_missing_one_is_null_for_any_parameter():
    tasks = [
        _task(
            "t-1",
            0,
            {
                "zx90_gate_fidelity": {"value": 0.99, "error": 0.0},
                "x90_gate_fidelity": {"value": 0.998, "error": None},
                "t1": {"value": 50.0},
                "t2_echo": {"value": 40.0, "error": 0},
            },
        )
    ]

    measured = measure(None, [], tasks).measurements

    assert measured["zx90_gate_fidelity"].error == 0.0
    assert measured["t2_echo"].error == 0.0
    assert measured["x90_gate_fidelity"].error is None
    assert measured["t1"].error is None


def test_no_completed_task_measures_nothing():
    tasks = [_task("t-run", 0, {"zx90_gate_fidelity": {"value": 0.99}}, status="running")]

    measured = measure(None, [], tasks)

    assert measured.measurements == {}
    assert measured.evidence_status == "running"
