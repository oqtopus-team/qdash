"""The triage gate flags failed and warned task results, grouped by qubit in run order.

The gate knows no task by name: what is borderline is the warning a task recorded.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from qdash.api.services.run_triage_gate import (
    VISUALIZATION_WARNING_CODES,
    GateTaskResult,
    TriageReason,
    evaluate_triage_gate,
)
from qdash.plugin_sdk import TaskWarning

T0 = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)

VALIDATION_TRACE = (
    "Traceback (most recent call last):\n"
    '  File "qdash/workflow/execution/task/runner.py", line 732, in _apply_postprocess_result\n'
    "    raise PostprocessValidationError(validation_error)\n"
    "qdash.workflow.execution.task.types.PostprocessValidationError: Chevron RMS 3.1 < 5.0\n"
)
# What MuxDistributor records for a MUX member whose postprocess rejected the result.
MUX_VALIDATION_TRACE = (
    "Traceback (most recent call last):\n"
    '  File "qdash/workflow/execution/task/results/mux_distributor.py", line 228, '
    "in _distribute_to_qid\n"
    "    raise PostprocessValidationError(validation_error)\n"
    "qdash.workflow.execution.task.types.PostprocessValidationError: "
    "no resonator candidate left for qid=46\n"
)
KEY_ERROR_TRACE = (
    "Traceback (most recent call last):\n"
    '  File "qdash/workflow/calibtasks/qubex/one_qubit_coarse/create_drag_pi_pulse.py", '
    "line 88, in postprocess\n"
    '    figures = [result.data["fig"]]\n'
    "KeyError: 'fig'\n"
)
LOW_QUALITY = TaskWarning(code="low_quality_level", message="f01_quality_level=1 (<= 2)")
AT_EDGE = TaskWarning(
    code="frequency_near_window_edge",
    message="coarse_qubit_frequency=6.5 GHz is 0.0 MHz from the window [6.5, 7.2] GHz",
)


def _result(
    task_name: str,
    qid: str,
    minute: int,
    *,
    status: str = "completed",
    task_id: str | None = None,
    warnings: tuple[TaskWarning, ...] = (),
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
        warnings=warnings,
        start_at=T0 + timedelta(minutes=minute),
    )


def _lobster_q12() -> list[GateTaskResult]:
    """Q12 of lobster 20261203-009: a weak f01 at the window edge, then Chevron fails."""
    return [
        _result("CheckQubitFrequencyWindow", "12", 0),
        _result(
            "CheckQubitSpectroscopy",
            "12",
            1,
            task_id="spec-12",
            warnings=(LOW_QUALITY, AT_EDGE),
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


class TestFailures:
    def test_failed_validation_is_recoverable(self):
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
        assert flag.do_not_retry is False
        assert flag.warning_code is None
        assert gate.recoverable_qids == ["5"]

    def test_mux_distributed_validation_is_recoverable(self):
        """A MUX member rejected during fan-out is a validation failure, not a code bug."""
        gate = evaluate_triage_gate(
            [
                _result(
                    "CheckResonatorQubitMapping",
                    "46",
                    0,
                    status="failed",
                    message="no resonator candidate left for qid=46",
                    stack_trace=MUX_VALIDATION_TRACE,
                )
            ]
        )

        [flag] = gate.flags
        assert flag.reason == TriageReason.TASK_FAILED_VALIDATION
        assert flag.detail == "no resonator candidate left for qid=46"
        assert flag.do_not_retry is False
        assert gate.recoverable_qids == ["46"]

    def test_code_exception_is_do_not_retry(self):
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

    def test_a_failed_task_is_flagged_for_its_failure_not_its_warnings(self):
        gate = evaluate_triage_gate(
            [
                _result(
                    "CheckAdaptiveChevron",
                    "3",
                    0,
                    status="failed",
                    stack_trace=VALIDATION_TRACE,
                    message="Chevron RMS 3.1 < 5.0",
                    warnings=(LOW_QUALITY,),
                )
            ]
        )

        assert [flag.reason for flag in gate.flags] == [TriageReason.TASK_FAILED_VALIDATION]


class TestWarnings:
    def test_each_warning_of_a_completed_task_is_one_flag_with_its_code(self):
        gate = evaluate_triage_gate(
            [_result("CheckQubitSpectroscopy", "0", 0, warnings=(LOW_QUALITY, AT_EDGE))]
        )

        assert [(flag.reason, flag.warning_code, flag.detail) for flag in gate.flags] == [
            (TriageReason.TASK_WARNING, "low_quality_level", LOW_QUALITY.message),
            (TriageReason.TASK_WARNING, "frequency_near_window_edge", AT_EDGE.message),
        ]
        # One task result, however many warnings it has.
        assert gate.flagged_count == 1
        assert gate.recoverable_qids == ["0"]

    def test_warnings_of_any_task_are_flagged(self):
        """The gate does not decide which tasks may warn; every task's warnings count."""
        warning = TaskWarning(code="weak_contrast", message="contrast 0.12 < 0.2")
        gate = evaluate_triage_gate([_result("CheckRabi", "7", 0, warnings=(warning,))])

        [flag] = gate.flags
        assert (flag.task_name, flag.warning_code) == ("CheckRabi", "weak_contrast")

    def test_skipped_and_running_results_are_not_flagged(self):
        gate = evaluate_triage_gate(
            [
                _result("CheckRabi", "0", 0, status="skipped", warnings=(LOW_QUALITY,)),
                _result("CheckRabi", "1", 0, status="running"),
            ]
        )

        assert gate.clean


class TestCascades:
    def test_q12_cascade_is_grouped_in_run_order(self):
        gate = evaluate_triage_gate(list(reversed(_lobster_q12())))

        assert gate.flagged_qids == ["12"]
        [cascade] = gate.cascades
        assert [(flag.task_id, flag.reason, flag.warning_code) for flag in cascade.flags] == [
            ("spec-12", TriageReason.TASK_WARNING, "low_quality_level"),
            ("spec-12", TriageReason.TASK_WARNING, "frequency_near_window_edge"),
            ("chevron-12", TriageReason.TASK_FAILED_VALIDATION, None),
        ]
        assert gate.flagged_task_ids == ["spec-12", "chevron-12"]
        assert gate.flagged_count == 2
        assert gate.recoverable_qids == ["12"]

    def test_qubits_are_ordered_by_their_first_flag(self):
        gate = evaluate_triage_gate(
            [
                *_lobster_q12(),
                _result(
                    "CreateDRAGPIPulse",
                    "14",
                    0,
                    task_id="drag-14",
                    status="failed",
                    stack_trace=KEY_ERROR_TRACE,
                ),
                _result("CheckControlAmplitude", "3", 2, task_id="amp-3", warnings=(AT_EDGE,)),
            ]
        )

        assert gate.flagged_qids == ["14", "12", "3"]
        assert gate.recoverable_qids == ["12", "3"]
        # Each recoverable qubit keeps only its own retryable tasks; Q14 has none.
        assert gate.recoverable_tasks_by_qid == {
            "12": ["CheckQubitSpectroscopy", "CheckAdaptiveChevron"],
            "3": ["CheckControlAmplitude"],
        }
        assert gate.recoverable_task_names == [
            "CheckQubitSpectroscopy",
            "CheckAdaptiveChevron",
            "CheckControlAmplitude",
        ]


def test_a_clean_run_flags_nothing():
    gate = evaluate_triage_gate(
        [
            _result("CheckQubitSpectroscopy", "0", 0),
            _result("CheckControlAmplitude", "0", 1),
            _result("CheckAdaptiveChevron", "0", 2),
        ]
    )

    assert gate.clean
    assert gate.flagged_count == 0
    assert gate.flagged_qids == []
    assert gate.recoverable_qids == []


def test_visualization_warnings_raise_no_flags_but_quality_warnings_do():
    figure_warnings = tuple(
        TaskWarning(code=code, message=f"{code} for a figure")
        for code in sorted(VISUALIZATION_WARNING_CODES)
    )
    gate = evaluate_triage_gate(
        [
            _result("CheckRabi", "0", 0, warnings=figure_warnings),
            _result("CheckQubitSpectroscopy", "1", 1, warnings=(*figure_warnings, LOW_QUALITY)),
        ]
    )

    assert {
        "figure_generation_failed",
        "figure_save_failed",
        "figure_png_export_failed",
    } == VISUALIZATION_WARNING_CODES
    assert [(flag.qid, flag.warning_code) for flag in gate.flags] == [("1", "low_quality_level")]
    assert gate.recoverable_tasks_by_qid == {"1": ["CheckQubitSpectroscopy"]}
