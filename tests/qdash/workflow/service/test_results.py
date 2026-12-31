"""Tests for workflow metric normalization and filtering."""

from types import SimpleNamespace
from typing import Any

import pytest

from qdash.workflow.service.barriers.bringup import bringup_metrics
from qdash.workflow.service.results import (
    OneQubitResult,
    QubitCalibData,
    build_one_qubit_result,
    build_two_qubit_result,
    normalize_metric_value,
)


@pytest.mark.parametrize(
    ("parameter", "expected"),
    [
        (0.97, 0.97),
        ({"value": 0.98, "error": 0.01}, 0.98),
        (SimpleNamespace(value=0.99), 0.99),
        ({"value": None}, None),
        (None, None),
    ],
)
def test_normalize_metric_value_supports_execution_boundary_formats(
    parameter: object, expected: float | None
) -> None:
    assert normalize_metric_value(parameter) == expected


def test_normalize_metric_value_rejects_non_numeric_value() -> None:
    with pytest.raises(ValueError, match="Metric value must be numeric"):
        normalize_metric_value({"value": {"nested": 0.99}})


def ok(name: str, call_id: str | None = None, **output: object) -> dict[str, object]:
    return {
        "call_id": call_id or name,
        "name": name,
        "status": "success",
        "task_id": f"task-{call_id or name}",
        "output": output,
    }


def failed(name: str, call_id: str | None = None) -> dict[str, object]:
    return {"call_id": call_id or name, "name": name, "status": "failed", "error": "bad fit"}


def target(*calls: dict[str, object]) -> dict[str, object]:
    status = "failed" if any(call["status"] == "failed" for call in calls) else "success"
    return {"status": status, "calls": list(calls)}


@pytest.mark.parametrize("stage_value", [None, "failed", ["0"]])
def test_build_one_qubit_result_skips_non_dict_stage_values(stage_value: object) -> None:
    qubit = target(ok("CheckRabi"))

    result = build_one_qubit_result(
        {"Box_A": {"0": qubit, "1": None}, "note": stage_value}, step_id="check"
    )

    assert result.all_qids() == ["0"]
    data = result.get_qubit("0")
    assert data is not None
    assert data.status == "success"
    assert data.raw is qubit


def test_build_one_qubit_result_reads_targets_alone_or_by_stage() -> None:
    results = {"0": target(ok("CheckRabi")), "1": target(ok("CheckRabi"))}

    flat = build_one_qubit_result(results, step_id="check")

    assert flat.all_qids() == ["0", "1"]
    by_stage = {"Box_A": {"0": results["0"]}, "Box_B": {"1": results["1"]}}
    assert build_one_qubit_result(by_stage, step_id="check") == flat


def test_one_qubit_filters_serialized_call_metric() -> None:
    # Plain dicts, as the results arrive across a worker boundary.
    raw_results: dict[str, Any] = {
        "Box_A": {
            "0": target(
                ok(
                    "X90InterleavedRandomizedBenchmarking",
                    x90_gate_fidelity={"value": 0.95, "error": 0.01},
                )
            ),
            "1": target(
                ok(
                    "X90InterleavedRandomizedBenchmarking",
                    x90_gate_fidelity={"value": 0.85, "error": 0.02},
                )
            ),
        }
    }
    result = build_one_qubit_result(raw_results, "one_qubit_fine_tune")

    assert result.step_id == "one_qubit_fine_tune"
    assert result.filter_by_call_metric(
        "X90InterleavedRandomizedBenchmarking", "x90_gate_fidelity", 0.9
    ) == ["0"]


def test_one_and_two_qubit_results_carry_no_step_metrics() -> None:
    qubit = target(
        ok("X90InterleavedRandomizedBenchmarking", x90_gate_fidelity=0.99),
        ok("CheckT1Average", t1_average={"value": 42.0}),
    )
    coupling = target(
        ok("ZX90InterleavedRandomizedBenchmarking", zx90_gate_fidelity=0.99),
        ok("CheckBellState", bell_fidelity=0.91),
    )

    one_qubit = build_one_qubit_result({"direct": {"0": qubit}}, "one_qubit").get_qubit("0")
    assert one_qubit is not None
    assert one_qubit.metrics == {}
    raw_results: dict[str, Any] = {"0-1": coupling}
    coupling_data = build_two_qubit_result(raw_results, "two_qubit").get_coupling("0-1")
    assert coupling_data is not None
    assert coupling_data.metrics == {}


def test_calls_are_ordered_and_addressable_by_call_id() -> None:
    data = QubitCalibData(
        status="failed",
        raw=target(
            ok("CheckRamsey", "ramsey_coarse", t2_star={"value": 20.0}),
            failed("CheckRamsey", "ramsey_fine"),
        ),
    )

    assert [call.call_id for call in data.calls] == ["ramsey_coarse", "ramsey_fine"]
    assert [call.call_id for call in data.calls_of("CheckRamsey")] == [
        "ramsey_coarse",
        "ramsey_fine",
    ]
    latest = data.latest_call("CheckRamsey")
    coarse = data.call("ramsey_coarse")
    assert latest is not None
    assert coarse is not None
    assert latest.call_id == "ramsey_fine"
    assert coarse.task_id == "task-ramsey_coarse"
    assert data.call_metric("ramsey_coarse", "t2_star") == 20.0
    assert data.call_metric("ramsey_fine", "t2_star") is None
    assert data.call("missing") is None


def test_call_metric_filter_excludes_failed_calls_instead_of_falling_back() -> None:
    result = OneQubitResult(
        qubits={
            "0": QubitCalibData(
                status="failed",
                raw=target(
                    ok("CheckRamsey", "ramsey_coarse", t2_star={"value": 30.0}),
                    failed("CheckRamsey", "ramsey_fine"),
                ),
            ),
            "1": QubitCalibData(
                status="success",
                raw=target(
                    ok("CheckRamsey", "ramsey_coarse", t2_star={"value": 1.0}),
                    ok("CheckRamsey", "ramsey_fine", t2_star={"value": 25.0}),
                ),
            ),
        }
    )

    assert result.filter_by_call_metric("ramsey_fine", "t2_star", 10.0) == ["1"]
    assert result.filter_by_call_metric("ramsey_coarse", "t2_star", 10.0) == ["0"]
    assert result.call_succeeded_qids("ramsey_fine") == ["1"]
    assert result.call_succeeded_qids("ramsey_coarse") == ["0", "1"]


def test_bringup_normalizes_serialized_metrics() -> None:
    metrics = bringup_metrics(
        target(
            ok(
                "CheckResonatorSpectroscopy",
                readout_frequency={"value": 7.1},
                readout_amplitude=SimpleNamespace(value=0.25),
            ),
            ok(
                "CheckQubitSpectroscopy",
                coarse_qubit_frequency={"value": 5.2},
                qubit_anharmonicity=-0.3,
            ),
            ok("CheckAdaptiveChevron", qubit_frequency={"value": 5.15}),
        )
    )

    assert metrics == {
        "readout_frequency": 7.1,
        "readout_amplitude": 0.25,
        "coarse_qubit_frequency": 5.2,
        "qubit_frequency": 5.15,
    }


def test_filter_by_metric_ignores_missing_metrics() -> None:
    result = OneQubitResult(
        qubits={
            "0": QubitCalibData(status="success", metrics={"fidelity": 0.95}),
            "1": QubitCalibData(status="success"),
        }
    )

    assert result.filter_by_metric("fidelity", 0.9) == ["0"]
