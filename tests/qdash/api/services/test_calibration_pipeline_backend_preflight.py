"""The dry run hands backend-specific checks to the validated backend's own policy."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest

from qdash.api.schemas.task_file import TaskInfo
from qdash.api.services import calibration_pipeline_service as service_module
from qdash.api.services.calibration_pipeline_service import CalibrationPipelineService
from qdash.datamodel.calibration_pipeline import CalibrationPipelineSpec
from qdash.plugin_sdk import (
    BackendManifest,
    PreflightContext,
    PreflightProblem,
    SessionRunPolicySpec,
)

if TYPE_CHECKING:
    from qdash.api.schemas.calibration_pipeline import PipelineProblem

TASK = TaskInfo(
    name="CheckResonatorSpectroscopy",
    class_name="CheckResonatorSpectroscopy",
    file_path="tasks.py",
    description="",
    task_type="qubit",
    run_parameters={"shots": {"value_type": "int", "value": 1024}},
)
SPEC = CalibrationPipelineSpec.model_validate(
    {
        "spec_version": 3,
        "targets": {"qids": ["0"]},
        "steps": [{"type": "OneQubit", "tasks": [{"name": TASK.name}]}],
    }
)


def _rejecting_validator(backend: str, seen: list[str]) -> Any:
    def validate(context: PreflightContext) -> list[PreflightProblem]:
        seen.append(backend)
        return [
            PreflightProblem(path="steps[0].tasks[0]", message=f"{backend} rejects {name}")
            for name in context.pipeline_tasks
        ]

    return validate


@pytest.fixture
def validated_backends(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Two backends sharing a task name; only ``strict`` publishes a preflight validator."""
    seen: list[str] = []
    manifests = {
        "strict": BackendManifest(
            name="strict",
            capabilities=(
                SessionRunPolicySpec(preflight_validator=_rejecting_validator("strict", seen)),
            ),
        ),
        "lenient": BackendManifest(name="lenient"),
    }
    monkeypatch.setattr(service_module, "get_backend_manifest", manifests.__getitem__)
    return seen


def _preflight(backend: str) -> list[PipelineProblem]:
    service = CalibrationPipelineService(
        MagicMock(),
        default_backend=lambda: "lenient",
        available_backends=lambda: ["strict", "lenient"],
        backend_tasks=lambda _backend: [TASK.name],
        task_catalog=lambda _backend: {TASK.name: TASK},
    )
    problems: list[PipelineProblem] = []
    service._preflight("project", "chip", backend, SPEC, ["0"], problems)
    return problems


def test_validated_backends_preflight_validator_reports_its_problems(
    validated_backends: list[str],
) -> None:
    problems = _preflight("strict")

    assert validated_backends == ["strict"]
    assert [(p.path, p.message) for p in problems] == [
        ("steps[0].tasks[0]", f"strict rejects {TASK.name}")
    ]


def test_backend_without_a_policy_gets_no_other_backends_rules(
    validated_backends: list[str],
) -> None:
    assert _preflight("lenient") == []
    assert validated_backends == []
