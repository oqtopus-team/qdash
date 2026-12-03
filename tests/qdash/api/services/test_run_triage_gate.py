"""The triage gate flags failed and borderline task results, grouped by qubit in run order."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from qdash.api.services.run_triage_gate import (
    GateTaskResult,
    TriageReason,
    evaluate_triage_gate,
    parameter_value,
)

T0 = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)

VALIDATION_TRACE = (
    "Traceback (most recent call last):\n"
    '  File "qdash/workflow/engine/task/executor.py", line 732, in _apply_postprocess_result\n'
    "    raise PostprocessValidationError(validation_error)\n"
    "qdash.workflow.engine.task.types.PostprocessValidationError: Chevron RMS 3.1 < 5.0\n"
)
KEY_ERROR_TRACE = (
    "Traceback (most recent call last):\n"
    '  File "qdash/workflow/calibtasks/qubex/one_qubit_coarse/create_drag_pi_pulse.py", '
    "line 88, in postprocess\n"
    '    figures = [result.data["fig"]]\n'
    "KeyError: 'fig'\n"
)


def _param(value: Any) -> dict[str, Any]:
    return {"value": value, "unit": "GHz"}


def _result(
    task_name: str,
    qid: str,
    minute: int,
    *,
    status: str = "completed",
    task_id: str | None = None,
    inputs: dict[str, Any] | None = None,
    outputs: dict[str, Any] | None = None,
    message: str = "",
    stack_trace: str = "",
) -> GateTaskResult:
    return GateTaskResult(
        task_id=task_id or f"{task_name}-{qid}",
        task_name=task_name,
        qid=qid,
        status=status,
        message=message,
        stack_trace=stack_trace,
        input_parameters=inputs or {},
        output_parameters=outputs or {},
        start_at=T0 + timedelta(minutes=minute),
    )


def _lobster_q12() -> list[GateTaskResult]:
    """Q12 of lobster 20261203-009: a weak f01 pinned at the window edge, then Chevron fails."""
    return [
        _result(
            "CheckQubitFrequencyWindow",
            "12",
            0,
            outputs={
                "qubit_frequency_window_min": _param(6.5),
                "qubit_frequency_window_max": _param(7.2),
            },
        ),
        _result(
            "CheckQubitSpectroscopy",
            "12",
            1,
            task_id="spec-12",
            inputs={
                "qubit_frequency_window_min": _param(6.5),
                "qubit_frequency_window_max": _param(7.2),
            },
            outputs={
                "coarse_qubit_frequency": _param(6.500),
                "f01_quality_level": {"value": 1},
            },
        ),
        _result(
            "CheckControlAmplitude",
            "12",
            2,
            task_id="amp-12",
            outputs={
                "coarse_qubit_frequency": _param(6.502),
                "coarse_control_amplitude": {"value": 0.42},
            },
        ),
        _result(
            "CheckAdaptiveChevron",
            "12",
            3,
            task_id="chevron-12",
            status="failed",
            message="Chevron RMS 3.1 < 5.0",
            stack_trace=VALIDATION_TRACE,
        ),
    ]


class TestLobsterCascades:
    def test_q12_cascade_is_grouped_in_run_order(self):
        gate = evaluate_triage_gate(list(reversed(_lobster_q12())))

        assert gate.flagged_qids == ["12"]
        [cascade] = gate.cascades
        assert [(flag.task_id, flag.reason) for flag in cascade.flags] == [
            ("spec-12", TriageReason.BORDERLINE_QUBIT_SPEC),
            ("spec-12", TriageReason.BORDERLINE_WINDOW_EDGE),
            # The window CheckQubitSpectroscopy searched carries over to the amplitude scan.
            ("amp-12", TriageReason.BORDERLINE_WINDOW_EDGE),
            ("chevron-12", TriageReason.TASK_FAILED_VALIDATION),
        ]
        assert gate.flagged_task_ids == ["spec-12", "amp-12", "chevron-12"]
        assert gate.flagged_count == 3
        assert gate.recoverable_qids == ["12"]
        assert not any(flag.do_not_retry for flag in cascade.flags)
        assert "f01_quality_level=1" in cascade.flags[0].detail
        assert "0.0 MHz" in cascade.flags[1].detail
        assert cascade.flags[3].detail == "Chevron RMS 3.1 < 5.0"

    def test_q14_code_exception_is_do_not_retry(self):
        gate = evaluate_triage_gate(
            [
                _result(
                    "CreateDRAGPIPulse",
                    "14",
                    5,
                    task_id="drag-14",
                    status="failed",
                    message="'fig'",
                    stack_trace=KEY_ERROR_TRACE,
                )
            ]
        )

        [flag] = gate.flags
        assert flag.reason == TriageReason.TASK_FAILED_CODE_EXCEPTION
        assert flag.do_not_retry is True
        assert flag.detail == "KeyError: 'fig'"
        assert gate.flagged_qids == ["14"]
        # A qubit with only code bugs is never handed to a retry.
        assert gate.recoverable_qids == []
        assert gate.recoverable_task_names == []

    def test_mixed_run_keeps_q14_out_of_recovery(self):
        gate = evaluate_triage_gate(
            [
                *_lobster_q12(),
                _result(
                    "CreateDRAGPIPulse",
                    "14",
                    4,
                    task_id="drag-14",
                    status="failed",
                    stack_trace=KEY_ERROR_TRACE,
                ),
            ]
        )

        assert gate.flagged_qids == ["12", "14"]
        assert gate.recoverable_qids == ["12"]
        assert gate.recoverable_task_names == [
            "CheckQubitSpectroscopy",
            "CheckControlAmplitude",
            "CheckAdaptiveChevron",
        ]


class TestRules:
    def test_saturated_control_amplitude(self):
        gate = evaluate_triage_gate(
            [
                _result(
                    "CheckControlAmplitude",
                    "3",
                    0,
                    outputs={"coarse_control_amplitude": {"value": 0.995}},
                ),
                _result(
                    "CheckControlAmplitude",
                    "4",
                    0,
                    outputs={"coarse_control_amplitude": {"value": 0.8}},
                ),
            ]
        )

        [flag] = gate.flags
        assert (flag.qid, flag.reason) == ("3", TriageReason.BORDERLINE_AMP_SATURATED)

    def test_quality_level_threshold(self):
        gate = evaluate_triage_gate(
            [
                _result(
                    "CheckQubitSpectroscopy",
                    qid,
                    0,
                    outputs={"f01_quality_level": {"value": level}},
                )
                for qid, level in (("0", 2), ("1", 3), ("2", 5))
            ]
        )

        assert [(flag.qid, flag.reason) for flag in gate.flags] == [
            ("0", TriageReason.BORDERLINE_QUBIT_SPEC)
        ]

    def test_window_edge_is_within_5_mhz_of_either_bound(self):
        window = {
            "qubit_frequency_window_min": _param(6.5),
            "qubit_frequency_window_max": _param(7.2),
        }
        gate = evaluate_triage_gate(
            [
                _result(
                    "CheckQubitSpectroscopy",
                    qid,
                    0,
                    inputs=window,
                    outputs={
                        "coarse_qubit_frequency": _param(frequency),
                        "f01_quality_level": {"value": 4},
                    },
                )
                for qid, frequency in (("0", 7.195), ("1", 7.19), ("2", 6.85))
            ]
        )

        assert [(flag.qid, flag.reason) for flag in gate.flags] == [
            ("0", TriageReason.BORDERLINE_WINDOW_EDGE)
        ]

    def test_window_from_an_earlier_task_of_another_qubit_does_not_apply(self):
        gate = evaluate_triage_gate(
            [
                _result(
                    "CheckQubitFrequencyWindow",
                    "0",
                    0,
                    outputs={
                        "qubit_frequency_window_min": _param(6.5),
                        "qubit_frequency_window_max": _param(7.2),
                    },
                ),
                _result(
                    "CheckControlAmplitude",
                    "1",
                    1,
                    outputs={"coarse_qubit_frequency": _param(6.5)},
                ),
            ]
        )

        assert gate.clean

    def test_failed_validation_detected_from_the_traceback(self):
        gate = evaluate_triage_gate(
            [
                _result(
                    "CheckResonatorQubitMapping",
                    "5",
                    0,
                    status="failed",
                    message="mapping withheld: margin 1.2 < 2.0",
                    stack_trace=VALIDATION_TRACE,
                )
            ]
        )

        [flag] = gate.flags
        assert flag.reason == TriageReason.TASK_FAILED_VALIDATION
        assert flag.detail == "mapping withheld: margin 1.2 < 2.0"

    def test_skipped_and_running_results_are_not_flagged(self):
        gate = evaluate_triage_gate(
            [
                _result("CheckRabi", "0", 0, status="skipped"),
                _result("CheckRabi", "1", 0, status="running"),
            ]
        )

        assert gate.clean


def test_a_clean_run_flags_nothing():
    gate = evaluate_triage_gate(
        [
            _result(
                "CheckQubitSpectroscopy",
                "0",
                0,
                inputs={
                    "qubit_frequency_window_min": _param(6.5),
                    "qubit_frequency_window_max": _param(7.2),
                },
                outputs={
                    "coarse_qubit_frequency": _param(6.85),
                    "f01_quality_level": {"value": 4},
                },
            ),
            _result(
                "CheckControlAmplitude",
                "0",
                1,
                outputs={
                    "coarse_qubit_frequency": _param(6.851),
                    "coarse_control_amplitude": {"value": 0.31},
                },
            ),
            _result("CheckAdaptiveChevron", "0", 2),
        ]
    )

    assert gate.clean
    assert gate.flagged_count == 0
    assert gate.flagged_qids == []
    assert gate.recoverable_qids == []


def test_parameter_values_accept_snapshots_and_bare_numbers():
    assert parameter_value({"x": {"value": "6.5"}}, "x") == 6.5
    assert parameter_value({"x": 3}, "x") == 3.0
    assert parameter_value({"x": True}, "x") is None
    assert parameter_value({"x": {"value": float("nan")}}, "x") is None
    assert parameter_value({}, "x") is None
