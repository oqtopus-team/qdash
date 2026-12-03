"""Runtime shapes of the workflow's TypedDicts on the supported Python versions.

Postponed annotations hide ``NotRequired`` from ``TypedDict`` on Python 3.11, and a
name imported only for type checking breaks ``typing.get_type_hints``; both would
silently diverge from what ``ty`` checks.
"""

from typing import Any, get_type_hints

import pytest

from qdash.workflow.engine.task_parameters import ResolvedTaskInstanceParams
from qdash.workflow.service._internal.types import (
    CalibrationPlanDict,
    FailedCallResultDict,
    GitHubPushResultsDict,
    HardwareReservationNoteDict,
    PipelineResultsDict,
    PlanContentDict,
    PlannedStepDict,
    SkippedCallResultDict,
    SuccessCallResultDict,
    TargetCallSummaryDict,
)
from qdash.workflow.service.github import GitHubIntegration


@pytest.mark.parametrize(
    "annotated",
    [
        GitHubIntegration.push_files,
        SuccessCallResultDict,
        FailedCallResultDict,
        SkippedCallResultDict,
        TargetCallSummaryDict,
        PlannedStepDict,
        PlanContentDict,
        CalibrationPlanDict,
        HardwareReservationNoteDict,
        PipelineResultsDict,
        GitHubPushResultsDict,
        ResolvedTaskInstanceParams,
    ],
)
def test_type_hints_resolve_at_runtime(annotated: Any) -> None:
    assert get_type_hints(annotated, include_extras=True)


def test_push_files_returns_push_results_dict() -> None:
    hints = get_type_hints(GitHubIntegration.push_files)

    assert hints["return"] is GitHubPushResultsDict


@pytest.mark.parametrize(
    ("typed_dict", "required", "optional"),
    [
        (
            SuccessCallResultDict,
            {"call_id", "name", "status", "output"},
            {"task_id"},
        ),
        (
            FailedCallResultDict,
            {"call_id", "name", "status", "error"},
            {"task_id", "error_details"},
        ),
        (
            SkippedCallResultDict,
            {"call_id", "name", "status", "reason"},
            {"after_call_id"},
        ),
        (
            TargetCallSummaryDict,
            {"status", "calls"},
            {"error", "error_details"},
        ),
        (
            PlannedStepDict,
            {"index", "name", "type", "kind"},
            {"step_id", "continue_on_failure", "calls", "reference"},
        ),
        (
            PlanContentDict,
            {"steps", "task_parameters", "default_run_parameters"},
            set(),
        ),
        (
            CalibrationPlanDict,
            {"steps", "task_parameters", "default_run_parameters", "digest"},
            set(),
        ),
        (
            HardwareReservationNoteDict,
            {"chip_id", "resources", "exclusive"},
            set(),
        ),
        (
            PipelineResultsDict,
            {"candidate_qids", "candidate_couplings"},
            {
                "one_qubit_check",
                "one_qubit_fine_tune",
                "two_qubit",
                "filters",
                "metadata",
                "steps",
                "transforms",
            },
        ),
        (
            GitHubPushResultsDict,
            set(),
            {"calib_note", "props", "params", "all_params", "error"},
        ),
    ],
)
def test_typed_dict_required_and_optional_keys(
    typed_dict: Any, required: set[str], optional: set[str]
) -> None:
    hints = get_type_hints(typed_dict, include_extras=True)

    assert typed_dict.__required_keys__ == required
    assert typed_dict.__optional_keys__ == optional
    assert set(hints) == required | optional
