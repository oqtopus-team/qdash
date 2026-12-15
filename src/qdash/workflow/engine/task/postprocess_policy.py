"""Postprocess acceptance rules applied by TaskExecutor.

These functions decide whether one qid's postprocess outputs are stored and
whether its R² lets the backend save report success. They take collaborators
as arguments so the executor keeps ownership of state and persistence.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from qdash.workflow.engine.task.backend_saver import resolve_publish_targets
from qdash.workflow.engine.task.result_processor import (
    R2ValidationError,
    TaskResultProcessingError,
    is_invalid_measurement,
)

if TYPE_CHECKING:
    from qdash.plugin_sdk import OutputParameterModel, RunResult
    from qdash.workflow.engine.task.result_processor import TaskResultProcessor
    from qdash.workflow.engine.task.state_manager import TaskStateManager
    from qdash.workflow.engine.task.types import TaskProtocol

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class R2Evaluation:
    """Outcome of judging one qid's R² against the task threshold.

    ``passed`` decides whether stored outputs are kept and the backend save
    reports success. ``error_message`` is raised only after the backend save so
    the calibration note is still updated; a missing R² fails without raising.
    """

    passed: bool
    error_message: str | None = None

    def raise_if_failed(self) -> None:
        """Raise the deferred R² error, if any."""
        if self.error_message is not None:
            raise ValueError(self.error_message)


R2_PASSED = R2Evaluation(passed=True)


def evaluate_r2(
    result_processor: TaskResultProcessor,
    task: TaskProtocol,
    run_result: RunResult,
    qid: str,
) -> R2Evaluation:
    """Judge a qid's R² against the task threshold.

    A run without R² passes. A missing value for ``qid`` fails without an
    error; a value below the threshold, or one that is not a finite number,
    fails with a deferred error.
    """
    if not run_result.has_r2() or run_result.r2 is None:
        return R2_PASSED
    task_name = task.get_name()
    logger.warning(
        "Validating R² for task=%s qid=%s threshold=%s r2=%s",
        task_name,
        qid,
        task.r2_threshold,
        run_result.r2,
    )
    r2_value = run_result.r2.get(qid)
    if r2_value is None:
        logger.warning(
            "R² validation skipped because value is missing: task=%s qid=%s r2=%s",
            task_name,
            qid,
            run_result.r2,
        )
        return R2Evaluation(passed=False)
    try:
        result_processor.validate_r2(run_result.r2, qid, task.r2_threshold)
    except R2ValidationError:
        if is_invalid_measurement(r2_value):
            logger.warning(
                "R² validation failed for task=%s qid=%s: value %r is not finite",
                task_name,
                qid,
                r2_value,
            )
            return R2Evaluation(
                passed=False,
                error_message=f"{task_name} R² value is not finite: {r2_value!r}",
            )
        logger.warning(
            "R² validation failed for task=%s qid=%s value=%.4f threshold=%s",
            task_name,
            qid,
            r2_value,
            task.r2_threshold,
        )
        return R2Evaluation(
            passed=False,
            error_message=(
                f"{task_name} R² value too low: {r2_value:.4f} (threshold = {task.r2_threshold})"
            ),
        )
    return R2_PASSED


def store_output_parameters(
    *,
    state_manager: TaskStateManager,
    result_processor: TaskResultProcessor,
    execution_id: str,
    task: TaskProtocol,
    output_parameters: dict[str, OutputParameterModel],
    qid: str,
) -> None:
    """Validate the outputs, then store them under their publish targets.

    Raises
    ------
    ValueError
        If an output value or uncertainty is not finite, or a fidelity output is out
        of range; nothing is stored.
    """
    task_name = task.get_name()
    task_type = task.get_task_type()
    # Validate before touching task state so a rejected output leaves no trace;
    # process_output_parameters validates again, which is cheap and keeps it safe alone.
    try:
        result_processor.validate_output_values(output_parameters, task_name)
        result_processor.validate_fidelity(output_parameters, task_name)
    except TaskResultProcessingError as e:
        raise ValueError(str(e)) from e

    task_model = state_manager.get_task(task_name, task_type, qid)
    task.attach_task_id(task_model.task_id)
    processed_params = result_processor.process_output_parameters(
        output_parameters, task_name, execution_id, task_model.task_id
    )
    state_manager.put_output_parameters(
        task_name,
        processed_params,
        task_type,
        qid,
        publish_targets=resolve_publish_targets(task, processed_params),
    )
