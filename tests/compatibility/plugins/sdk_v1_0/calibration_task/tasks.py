"""A task another plugin contributes to the ``frozen_lab`` backend.

FROZEN FIXTURE for ``qdash-plugin-sdk`` API 1.0.0; never rewrite it to fit a core change.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    OutputParameterSpec,
    PostProcessResult,
    TaskDocumentation,
    Unit,
    calibration_task,
)

if TYPE_CHECKING:
    from collections.abc import Mapping


@calibration_task(
    name="CheckFrozenAddOn",
    backend="frozen_lab",
    task_type="qubit",
    documentation=TaskDocumentation(description="An add-on task from a task-only plugin."),
    output_spec={"frozen_score": OutputParameterSpec(unit=Unit.percent, description="Score")},
)
def check_frozen_add_on(
    backend: BaseBackend, qid: str, *, run_params: Mapping[str, Any], task: BaseTask
) -> PostProcessResult:
    """Score the qubit; fails validation for qubit ``"9"`` to exercise result handling."""
    task.output_parameters["frozen_score"].value = 90.0 + float(qid)
    error = "Frozen add-on cannot score qubit 9" if qid == "9" else None
    return PostProcessResult(output_parameters=task.output_parameters, validation_error=error)


TASK_CATALOG: tuple[type[BaseTask], ...] = (check_frozen_add_on,)
