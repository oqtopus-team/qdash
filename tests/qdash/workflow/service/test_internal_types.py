"""Runtime shapes of the workflow's TypedDicts on the supported Python versions.

Postponed annotations hide ``NotRequired`` from ``TypedDict`` on Python 3.11, and a
name imported only for type checking breaks ``typing.get_type_hints``; both would
silently diverge from what ``ty`` checks.
"""

from typing import Any, get_type_hints

import pytest

from qdash.workflow.engine.task_parameters import ResolvedTaskInstanceParams
from qdash.workflow.service._internal.types import (
    GitHubPushResultsDict,
    HardwareReservationNoteDict,
    PipelineResultsDict,
)
from qdash.workflow.service.github import GitHubIntegration


@pytest.mark.parametrize(
    "annotated",
    [
        GitHubIntegration.push_files,
        PipelineResultsDict,
        GitHubPushResultsDict,
        HardwareReservationNoteDict,
        ResolvedTaskInstanceParams,
    ],
)
def test_type_hints_resolve_at_runtime(annotated: Any) -> None:
    assert get_type_hints(annotated, include_extras=True)


def test_push_files_returns_push_results_dict() -> None:
    hints = get_type_hints(GitHubIntegration.push_files)

    assert hints["return"] is GitHubPushResultsDict


def test_pipeline_results_keeps_only_candidates_required() -> None:
    assert PipelineResultsDict.__required_keys__ == {"candidate_qids", "candidate_couplings"}
    assert PipelineResultsDict.__optional_keys__ == {
        "one_qubit_check",
        "one_qubit_fine_tune",
        "two_qubit",
        "filters",
        "metadata",
        "steps",
        "transforms",
    }


def test_github_push_results_keys_are_all_optional() -> None:
    assert GitHubPushResultsDict.__required_keys__ == frozenset()
    assert GitHubPushResultsDict.__optional_keys__ == {
        "calib_note",
        "props",
        "params",
        "all_params",
        "error",
    }
