"""Postprocess acceptance rules applied by TaskExecutor.

These rules decide whether one qid's postprocess outputs are stored and saved, or
only its calibration note is recorded. They take collaborators as arguments so the
executor keeps ownership of state and persistence.

Outputs are validated before they touch task state: diagnostics are saved first,
then the postprocess ``validation_error``, the output values, and R² are judged,
and only an accepted result is committed to the task and ``calib_data`` and saved.
A commit whose save fails is rolled back, restoring the values it replaced.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from qdash.datamodel.quality_metrics import QUALITY_METRIC_R2
from qdash.workflow.engine.task.measurement_values import is_invalid_measurement
from qdash.workflow.engine.task.publication import (
    PublishTargets,
    expand_publish_targets,
    resolve_publish_targets,
)
from qdash.workflow.engine.task.result_processor import (
    R2ValidationError,
    TaskResultProcessingError,
)
from qdash.workflow.engine.task.types import PostprocessValidationError

if TYPE_CHECKING:
    from collections.abc import Collection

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

    ``passed`` decides whether outputs are committed and saved, or only the
    calibration note is recorded. ``error_message`` is raised only after the note
    is recorded; a missing R² fails without raising.
    """

    passed: bool
    error_message: str | None = None

    def raise_if_failed(self) -> None:
        """Raise the deferred R² error, if any."""
        if self.error_message is not None:
            raise ValueError(self.error_message)


R2_PASSED = R2Evaluation(passed=True)


def record_r2_metric(
    state_manager: TaskStateManager,
    task_name: str,
    task_type: str,
    qid: str,
    r2_value: float | None,
) -> None:
    """Store a qid's R² as a task quality metric, or clear it when the run reported none.

    Clearing keeps a repeated attempt from carrying the previous attempt's R².
    """
    task_model = state_manager.get_task(task_name, task_type, qid)
    if r2_value is None:
        task_model.quality_metrics.pop(QUALITY_METRIC_R2, None)
        return
    task_model.quality_metrics[QUALITY_METRIC_R2] = float(r2_value)


def postprocess_r2(postprocess_result: PostProcessResult | None) -> float | None:
    """The R² a postprocess result reports in ``quality_metrics``, or ``None``."""
    if postprocess_result is None:
        return None
    return postprocess_result.quality_metrics.get(QUALITY_METRIC_R2)


def record_quality_metrics(
    state_manager: TaskStateManager,
    task_name: str,
    task_type: str,
    qid: str,
    postprocess_result: PostProcessResult,
) -> None:
    """Store the quality metrics a postprocess result reports on the qid's task.

    They replace the metric of the same name recorded from ``RunResult.r2``, so a
    postprocess ``r2`` wins. Called before the result is judged, so a rejected
    result keeps its metrics. A metric that is not a finite number, which only a
    result changed after validation can hold, is never stored; any value of that
    name recorded earlier is cleared, and :func:`evaluate_r2` fails such an R².
    """
    metrics = postprocess_result.quality_metrics
    if not metrics:
        return
    task_model = state_manager.get_task(task_name, task_type, qid)
    for name, value in metrics.items():
        if is_invalid_measurement(value):
            logger.warning(
                "Ignoring quality metric %s=%r of task=%s qid=%s: not a finite number",
                name,
                value,
                task_name,
                qid,
            )
            task_model.quality_metrics.pop(name, None)
            continue
        task_model.quality_metrics[name] = float(value)


def evaluate_r2(
    result_processor: TaskResultProcessor,
    task: TaskProtocol,
    run_result: RunResult,
    qid: str,
    postprocess_result: PostProcessResult | None = None,
) -> R2Evaluation:
    """Judge a qid's R² against the task threshold.

    The postprocess result's ``quality_metrics["r2"]`` is judged when it reports
    one; otherwise ``run_result.r2`` for ``qid``. A run without R² passes. A
    missing value for ``qid`` fails without an error; a value below the
    threshold, or one that is not a finite number, fails with a deferred error.
    """
    reported = postprocess_r2(postprocess_result)
    r2_by_qid: dict[str, float | None] | None = (
        {qid: reported} if reported is not None else run_result.r2
    )
    if r2_by_qid is None:
        return R2_PASSED
    task_name = task.get_name()
    logger.warning(
        "Validating R² for task=%s qid=%s threshold=%s r2=%s",
        task_name,
        qid,
        task.r2_threshold,
        r2_by_qid,
    )
    r2_value = r2_by_qid.get(qid)
    if r2_value is None:
        logger.warning(
            "R² validation skipped because value is missing: task=%s qid=%s r2=%s",
            task_name,
            qid,
            r2_by_qid,
        )
        return R2Evaluation(passed=False)
    try:
        result_processor.validate_r2(r2_by_qid, qid, task.r2_threshold)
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


@dataclass(frozen=True)
class ValidatedOutputs:
    """One qid's processed outputs, validated but not yet committed to task state."""

    task_name: str
    task_type: str
    qid: str
    parameters: dict[str, OutputParameterModel]
    publish_targets: PublishTargets


def validate_output_parameters(
    *,
    state_manager: TaskStateManager,
    result_processor: TaskResultProcessor,
    execution_id: str,
    task: TaskProtocol,
    output_parameters: dict[str, OutputParameterModel],
    qid: str,
) -> ValidatedOutputs:
    """Validate and process one qid's outputs without storing them.

    Raises
    ------
    ValueError
        If an output value or uncertainty is not finite, a fidelity output is out
        of range, or two outputs publish to the same calibration parameter.
    """
    task_name = task.get_name()
    task_type = task.get_task_type()
    # Validate once, before touching task state, so a rejected output leaves no trace.
    try:
        result_processor.validate_outputs(output_parameters, task_name)
    except TaskResultProcessingError as e:
        raise ValueError(str(e)) from e

    task_model = state_manager.get_task(task_name, task_type, qid)
    task.attach_task_id(task_model.task_id)
    processed_params = result_processor.attach_metadata(
        output_parameters, execution_id, task_model.task_id
    )
    publish_targets = resolve_publish_targets(task, processed_params)
    # Detect colliding publish targets now rather than halfway through the commit.
    expand_publish_targets(processed_params, publish_targets, _keep_parameter)
    return ValidatedOutputs(
        task_name=task_name,
        task_type=task_type,
        qid=qid,
        parameters=processed_params,
        publish_targets=publish_targets,
    )


def _keep_parameter(
    _output_name: str, parameter: OutputParameterModel, _target: str
) -> OutputParameterModel:
    """Leave ``parameter`` as is; collision detection needs no published copies."""
    return parameter


def commit_output_parameters(
    state_manager: TaskStateManager, outputs: ValidatedOutputs, *, publish: bool
) -> None:
    """Store validated outputs on the task and, when ``publish``, in ``calib_data``.

    Staged outputs (``publish=False``) stay on the task result only, so they
    reach neither downstream tasks nor the execution's published calib_data.
    """
    state_manager.put_output_parameters(
        outputs.task_name,
        outputs.parameters,
        outputs.task_type,
        outputs.qid,
        publish_targets=outputs.publish_targets,
        publish=publish,
    )


def store_output_parameters(
    *,
    state_manager: TaskStateManager,
    result_processor: TaskResultProcessor,
    execution_id: str,
    task: TaskProtocol,
    output_parameters: dict[str, OutputParameterModel],
    qid: str,
    publish: bool = True,
) -> None:
    """Validate the outputs, then store them under their publish targets.

    Raises
    ------
    ValueError
        If an output value or uncertainty is not finite, or a fidelity output is out
        of range; nothing is stored.
    """
    outputs = validate_output_parameters(
        state_manager=state_manager,
        result_processor=result_processor,
        execution_id=execution_id,
        task=task,
        output_parameters=output_parameters,
        qid=qid,
    )
    commit_output_parameters(state_manager, outputs, publish=publish)


def fans_out(task: TaskProtocol, execution_record: ExecutionRecord | None) -> bool:
    """Whether a run of ``task`` fans its result out to its MUX members."""
    return execution_record is not None and task.is_mux_level is True


class SaveHook(Protocol):
    """Save one qid's accepted result, or record a rejected one's calibration note."""

    def __call__(
        self,
        task: TaskProtocol,
        backend: BaseBackend,
        qid: str,
        execution_record: ExecutionRecord | None,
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
        save_result: SaveHook,
        record_rejected_note: SaveHook,
        mux_distributor: MuxDistributor,
        publish_outputs: bool = True,
    ) -> None:
        self._state_manager = state_manager
        self._result_processor = result_processor
        self._execution_id = execution_id
        self._artifacts = artifacts
        self._save_result = save_result
        self._record_rejected_note = record_rejected_note
        self._mux_distributor = mux_distributor
        self._publish_outputs = publish_outputs

    def apply(
        self,
        task: TaskProtocol,
        backend: BaseBackend,
        run_result: RunResult,
        postprocess_result: PostProcessResult,
        qid: str,
        execution_record: ExecutionRecord | None,
        *,
        require_r2: bool = False,
    ) -> dict[str, Any]:
        """Validate, persist and save one qid's postprocess result.

        Figures and raw data are saved first so a rejected result keeps its
        diagnostics. A postprocess validation error, an invalid output, or a
        failed R² check is decided before anything is committed, so no
        unvalidated output reaches the task or ``calib_data``. Only an accepted
        result is saved; a rejected one, or one without an R² for ``qid``, only
        records its calibration note, before any error is raised. If the save
        fails, committed outputs are rolled back.

        The R² judged is the postprocess ``quality_metrics["r2"]`` when it reports
        one, else ``run_result.r2``; reported quality metrics are recorded before the
        result is judged, so a rejected result keeps them.

        A run that reports R² for other qids but not for ``qid`` commits nothing.
        It raises only with ``require_r2``, which a MUX member sets: the member
        never ran itself, so a missing R² means its result was never judged.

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
        # Quality warnings are kept even when the result is rejected. Warnings already
        # on this attempt (a raw data save failure before postprocess) come first.
        task_model = self._state_manager.get_task(task_name, task_type, qid)
        task_model.warnings = [*task_model.warnings, *postprocess_result.warnings]

        self._artifacts.save_postprocess_artifacts(postprocess_result, task_name, task_type, qid)
        # Quality metrics, like warnings, are kept on a rejected result.
        record_quality_metrics(self._state_manager, task_name, task_type, qid, postprocess_result)
        self._reject_validation_error(task, backend, postprocess_result, qid, execution_record)

        outputs = (
            validate_output_parameters(
                state_manager=self._state_manager,
                result_processor=self._result_processor,
                execution_id=self._execution_id,
                task=task,
                output_parameters=postprocess_result.output_parameters,
                qid=qid,
            )
            if postprocess_result.output_parameters
            else None
        )
        # A failed or missing R² commits nothing and records only the calibration note.
        r2_evaluation = evaluate_r2(
            self._result_processor, task, run_result, qid, postprocess_result
        )
        if not r2_evaluation.passed:
            self._record_rejected_note(task, backend, qid, execution_record)
            r2_evaluation.raise_if_failed()
            if require_r2:
                raise ValueError(f"{task_name} R² value is missing for qid {qid}")
            return dict(self._state_manager.get_task(task_name, task_type, qid).output_parameters)
        committed = False
        try:
            if outputs is not None:
                commit_output_parameters(
                    self._state_manager, outputs, publish=self._publish_outputs
                )
                committed = True
            self._save_result(task, backend, qid, execution_record)
        except BaseException:
            if committed:
                self._state_manager.clear_output_parameters(task_name, task_type, qid)
            raise

        return dict(self._state_manager.get_task(task_name, task_type, qid).output_parameters)

    def distribute(
        self,
        task: TaskProtocol,
        backend: BaseBackend,
        run_result: RunResult,
        qid: str,
        execution_record: ExecutionRecord | None,
        members: Collection[str] | None = None,
        *,
        representative_error: Exception | None = None,
    ) -> None:
        """Fan a MUX-level result out from representative ``qid`` to its MUX members.

        The caller records the representative's own outcome first, so a member's
        failure never rolls back a representative result that was already saved.
        Each member goes through :meth:`apply` like the representative, so it is
        judged on its own R², saves its artifacts, and reaches the result saver.
        ``members`` limits the fan-out to those MUX members; ``None`` fans out to
        every member. A run that does not fan out (see :func:`fans_out`) does nothing.

        A fan-out error wins over the representative's own rejection
        (``representative_error``), which stays visible on it as a note.
        """
        if execution_record is None or not fans_out(task, execution_record):
            return
        task_name = task.get_name()
        logger.debug("Starting MUX distribution for task=%s, qid=%s", task_name, qid)
        try:
            self._mux_distributor.distribute(
                task,
                backend,
                execution_record,
                run_result,
                qid,
                apply=self.apply,
                members=members,
            )
        except Exception as distribution_error:
            if representative_error is not None:
                distribution_error.add_note(
                    f"Representative qid {qid} also failed validation: {representative_error}"
                )
            raise
        logger.debug("Finished MUX distribution for task=%s, qid=%s", task_name, qid)

    def _reject_validation_error(
        self,
        task: TaskProtocol,
        backend: BaseBackend,
        postprocess_result: PostProcessResult,
        qid: str,
        execution_record: ExecutionRecord | None,
    ) -> None:
        """Raise when postprocess rejected the result.

        Runs after artifacts are saved and before any output is committed; the
        rejected result still records its calibration note.

        Raises
        ------
        PostprocessValidationError
            If postprocess set a ``validation_error``.
        """
        validation_error = postprocess_result.validation_error
        if validation_error is None or validation_error == "":
            return
        self._record_rejected_note(task, backend, qid, execution_record)
        raise PostprocessValidationError(validation_error)
