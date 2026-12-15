"""Postprocess acceptance rules applied by TaskExecutor.

These rules decide whether one qid's postprocess outputs are stored and whether
its R² lets the backend save report success. They take collaborators as
arguments so the executor keeps ownership of state and persistence.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from qdash.workflow.engine.task.backend_saver import resolve_publish_targets
from qdash.workflow.engine.task.result_processor import (
    R2ValidationError,
    TaskResultProcessingError,
    is_invalid_measurement,
)
from qdash.workflow.engine.task.types import PostprocessValidationError

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseBackend, OutputParameterModel, PostProcessResult, RunResult
    from qdash.workflow.engine.execution.record import ExecutionRecord
    from qdash.workflow.engine.task.artifacts import TaskArtifactSaver
    from qdash.workflow.engine.task.mux_distributor import MuxDistributor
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


class SaveToBackend(Protocol):
    """Persist one qid's result through the backend saver, reporting ``success``."""

    def __call__(
        self,
        task: TaskProtocol,
        backend: BaseBackend,
        qid: str,
        execution_record: ExecutionRecord | None,
        success: bool,
    ) -> None: ...


class PostprocessApplier:
    """Validate, persist, and save one qid's postprocess result."""

    def __init__(
        self,
        *,
        state_manager: TaskStateManager,
        result_processor: TaskResultProcessor,
        execution_id: str,
        artifacts: TaskArtifactSaver,
        save_to_backend: SaveToBackend,
        mux_distributor: MuxDistributor,
    ) -> None:
        self._state_manager = state_manager
        self._result_processor = result_processor
        self._execution_id = execution_id
        self._artifacts = artifacts
        self._save_to_backend = save_to_backend
        self._mux_distributor = mux_distributor

    def apply(
        self,
        task: TaskProtocol,
        backend: BaseBackend,
        run_result: RunResult,
        postprocess_result: PostProcessResult,
        qid: str,
        execution_record: ExecutionRecord | None,
    ) -> dict[str, Any]:
        """Validate, persist and save one qid's postprocess result.

        Output parameters are validated for fidelity and stored, figures and raw
        data are saved, then a postprocess validation error or a failed R²
        check clears the outputs. In production the backend save always runs,
        with ``success=False`` on either failure, before the error is raised so
        the calibration note is updated.

        Returns
        -------
        dict[str, Any]
            The qid's stored output parameters.

        Raises
        ------
        ValueError
            On a fidelity, postprocess validation, or R² failure.
        """
        task_name = task.get_name()
        task_type = task.get_task_type()
        has_outputs = bool(postprocess_result.output_parameters)
        # Quality warnings are kept even when the result is rejected.
        task_model = self._state_manager.get_task(task_name, task_type, qid)
        task_model.warnings = list(postprocess_result.warnings)

        if has_outputs:
            store_output_parameters(
                state_manager=self._state_manager,
                result_processor=self._result_processor,
                execution_id=self._execution_id,
                task=task,
                output_parameters=postprocess_result.output_parameters,
                qid=qid,
            )
        self._artifacts.save_postprocess_artifacts(postprocess_result, task_name, task_type, qid)
        self._reject_validation_error(task, backend, postprocess_result, qid, execution_record)

        # A failed or missing R² rolls back the stored outputs before the backend save.
        r2_evaluation = evaluate_r2(self._result_processor, task, run_result, qid)
        if not r2_evaluation.passed and has_outputs:
            self._state_manager.clear_output_parameters(task_name, task_type, qid)
        self._save_to_backend(task, backend, qid, execution_record, r2_evaluation.passed)
        r2_evaluation.raise_if_failed()

        return dict(self._state_manager.get_task(task_name, task_type, qid).output_parameters)

    def apply_and_distribute(
        self,
        task: TaskProtocol,
        backend: BaseBackend,
        run_result: RunResult,
        postprocess_result: PostProcessResult,
        qid: str,
        execution_record: ExecutionRecord | None,
    ) -> dict[str, Any]:
        """Apply the representative qid's result, then fan a MUX-level result out.

        A MUX-level result is judged per qid: the representative's own
        validation error must not withhold the other members' results, so it is
        raised only after the fan-out.
        """
        is_mux = getattr(task, "is_mux_level", False)
        output_parameters: dict[str, Any] = {}
        representative_error: PostprocessValidationError | None = None
        try:
            output_parameters = self.apply(
                task, backend, run_result, postprocess_result, qid, execution_record
            )
        except PostprocessValidationError as e:
            if execution_record is None or not is_mux:
                raise
            representative_error = e

        if execution_record is not None and is_mux:
            task_name = task.get_name()
            logger.debug("Starting MUX distribution for task=%s, qid=%s", task_name, qid)
            self._mux_distributor.distribute(task, backend, execution_record, run_result, qid)
            logger.debug("Finished MUX distribution for task=%s, qid=%s", task_name, qid)

        if representative_error is not None:
            # Deferred until after the MUX fan-out; the caller records the failure.
            raise representative_error
        return output_parameters

    def _reject_validation_error(
        self,
        task: TaskProtocol,
        backend: BaseBackend,
        postprocess_result: PostProcessResult,
        qid: str,
        execution_record: ExecutionRecord | None,
    ) -> None:
        """Roll back outputs and raise when postprocess rejected the result.

        Runs after artifacts are saved; the failed backend save still updates the
        calibration note.

        Raises
        ------
        PostprocessValidationError
            If postprocess set a ``validation_error``.
        """
        validation_error = postprocess_result.validation_error
        if validation_error is None or validation_error == "":
            return
        if postprocess_result.output_parameters:
            self._state_manager.clear_output_parameters(task.get_name(), task.get_task_type(), qid)
        self._save_to_backend(task, backend, qid, execution_record, False)
        raise PostprocessValidationError(validation_error)
