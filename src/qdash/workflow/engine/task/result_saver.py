"""Persist accepted calibration task results.

``ResultSaver`` writes an accepted result's outputs to the calibration database and the
backend parameter files (e.g. Qubex YAML) and updates the backend calibration note. A
rejected result reaches only :meth:`ResultSaver.record_rejected_note`, which updates the
note and writes nothing else.
"""

from __future__ import annotations

import logging
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Protocol

from qdash.datamodel.task import TaskResultOutputParameter, TaskStatusModel
from qdash.plugin_sdk import CalibrationNoteCapability, TaskWarning
from qdash.workflow.backends.adapters import backend_params_updater, resolve_backend_capability
from qdash.workflow.engine.task.publication import (
    OutputParameterMap,
    PublishTargets,
    expand_publish_targets,
    require_publishable,
    resolve_publish_targets,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.datamodel.task import BaseTaskResultModel
    from qdash.plugin_sdk import BaseBackend
    from qdash.workflow.engine.execution.record import ExecutionRecord
    from qdash.workflow.engine.task.state_manager import TaskStateManager
    from qdash.workflow.engine.task.types import TaskProtocol

logger = logging.getLogger(__name__)

BACKEND_PARAMS_EXPORT_FAILED: Final = "backend_params_export_failed"
"""``TaskWarning`` code for published outputs the backend parameter files did not receive."""


class _CalibrationRepository(Protocol):
    """The calibration-database operations shared by qubit and coupling repositories."""

    def get_calibration_data_for_update(
        self, *, username: str, project_id: str | None, chip_id: str, qid: str
    ) -> dict[str, Any]: ...

    def update_calib_data(
        self,
        *,
        username: str,
        qid: str,
        chip_id: str,
        output_parameters: dict[str, Any],
        project_id: str | None,
    ) -> object: ...


@dataclass(frozen=True)
class PersistencePlan:
    """What one task result writes to the calibration database and backend.

    Attributes
    ----------
    output_parameters
        Measured outputs as stored on the task result, keyed by output name.
    persisted_parameters
        Outputs expanded to their published calibration parameter names.
    publish_targets
        Published parameter names for each measured output.
    """

    output_parameters: dict[str, TaskResultOutputParameter]
    persisted_parameters: dict[str, Any]
    publish_targets: PublishTargets


def _is_publishable_task(task_model: BaseTaskResultModel) -> bool:
    """Whether a task result may write calibration values; a failed one never does.

    The executor rolls back a failed task's outputs, so this only guards a caller
    that saves a failed result anyway.
    """
    if task_model.status == TaskStatusModel.FAILED:
        logger.warning(
            "Refusing to publish outputs of failed task %s (task_id=%s)",
            task_model.name,
            task_model.task_id,
        )
        return False
    return True


def _as_parameter_dict(parameter: TaskResultOutputParameter) -> dict[str, Any]:
    """Return a detached dict copy of a parameter model, dict, or bare value."""
    if hasattr(parameter, "model_dump"):
        return parameter.model_dump()
    if isinstance(parameter, dict):
        return deepcopy(parameter)
    return {"value": deepcopy(parameter)}


def _published_dict(_output_name: str, parameter: Any, target: str) -> dict[str, Any]:
    """A detached dict copy of ``parameter`` carrying ``target`` as its ``parameter_name``."""
    published = _as_parameter_dict(parameter)
    published["parameter_name"] = target
    return published


class ResultSaver:
    """Persists accepted calibration task results and records rejected ones' notes.

    Responsibilities:
    - Persisting results only for tasks the backend accepts
    - Saving calibration data to MongoDB (qubit and coupling repositories)
    - Updating calibration notes on the backend
    - Updating backend parameter files (e.g. Qubex YAML)

    Single, batch and MUX-distributed results all go through :meth:`save` when accepted
    and :meth:`record_rejected_note` when rejected.

    Parameters
    ----------
    state_manager : TaskStateManager
        Manager for task state (used to retrieve output parameters)
    username : str
        Current username
    calib_dir : str
        Calibration data directory
    task_manager_id : str
        The unique TaskManager ID (used for note files)
    update_calibration_parameters : bool, default=True
        Whether validated outputs replace the current calibration values in the
        database and backend. Task history, figures and raw data are saved either way.
    """

    def __init__(
        self,
        state_manager: TaskStateManager,
        username: str,
        calib_dir: str,
        task_manager_id: str,
        update_calibration_parameters: bool = True,
    ) -> None:
        self._state_manager = state_manager
        self._username = username
        self._calib_dir = calib_dir
        self._task_manager_id = task_manager_id
        self._update_calibration_parameters = update_calibration_parameters

    def save(
        self,
        task: TaskProtocol,
        execution_record: ExecutionRecord,
        qid: str,
        backend: BaseBackend,
    ) -> None:
        """Persist one accepted qid's outputs to the note, database and backend params.

        Only an accepted result is saved here; a rejected one goes to
        :meth:`record_rejected_note`. A task the backend does not accept saves nothing.
        """
        if not backend.accepts_task(task):
            return
        task_name = task.get_name()
        task_model = self._state_manager.get_task(task_name, task.get_task_type(), qid)
        plan = self._build_persistence_plan(task, task_model.output_parameters)

        self._maybe_update_calibration_note(task, execution_record, qid, backend)

        if not self._update_calibration_parameters:
            logger.info(
                "Staging output parameters for %s without calibration/backend write-back",
                task_name,
            )
            self._mark_database_not_updated(task_model, plan)
            return

        self._persist_to_calibration_db(task, execution_record, qid, task_model, plan)
        # The database write above already refused (and logged) a failed task.
        if task_model.status != TaskStatusModel.FAILED:
            self._maybe_update_backend_params(task, execution_record, qid, backend, plan)

    def record_rejected_note(
        self,
        task: TaskProtocol,
        execution_record: ExecutionRecord,
        qid: str,
        backend: BaseBackend,
    ) -> None:
        """Update the calibration note for one rejected qid, and write nothing else.

        A rejected postprocess result, a failed R², or a missing R² commits no outputs,
        so none reach the database or backend parameter files; the backend still
        records the attempt in its calibration note.
        """
        if backend.accepts_task(task):
            self._maybe_update_calibration_note(task, execution_record, qid, backend)

    def _maybe_update_calibration_note(
        self,
        task: TaskProtocol,
        execution_record: ExecutionRecord,
        qid: str,
        backend: BaseBackend,
    ) -> None:
        """Publish the backend calibration note unless the task opts out.

        Some measurements restore pulse inputs into the session without producing
        new calibration-note entries, so their temporary pulse values must not be
        published. Backends without a ``CalibrationNoteCapability`` keep no note.
        """
        if not task.persist_calibration_note:
            return
        notes = resolve_backend_capability(backend, CalibrationNoteCapability)
        if notes is None:
            return
        note_qid = qid if task.is_qubit_task() or task.is_coupling_task() else None
        notes.update_note(
            username=self._username,
            chip_id=execution_record.chip_id,
            calib_dir=self._calib_dir,
            execution_id=execution_record.execution_id,
            task_manager_id=self._task_manager_id,
            project_id=execution_record.project_id,
            qid=note_qid,
        )

    def _persist_to_calibration_db(
        self,
        task: TaskProtocol,
        execution_record: ExecutionRecord,
        qid: str,
        task_model: BaseTaskResultModel,
        plan: PersistencePlan,
    ) -> None:
        """Write qubit or coupling outputs to the authoritative calibration database.

        Staged runs and failed tasks never reach the database.
        """
        if (
            not plan.output_parameters
            or not self._update_calibration_parameters
            or not _is_publishable_task(task_model)
        ):
            return
        repository = self._calibration_repository_for(task)
        if repository is None:
            return
        previous_data = self._write_calibration_db(repository, execution_record, qid, plan)
        self._attach_previous_database_values(task_model, plan, previous_data)

    @staticmethod
    def _calibration_repository_for(task: TaskProtocol) -> _CalibrationRepository | None:
        """Return the repository owning the task's calibration data, if any."""
        from qdash.repository import (
            MongoCouplingCalibrationRepository,
            MongoQubitCalibrationRepository,
        )

        if task.is_qubit_task():
            return MongoQubitCalibrationRepository()
        if task.is_coupling_task():
            return MongoCouplingCalibrationRepository()
        return None

    def _write_calibration_db(
        self,
        repository: _CalibrationRepository,
        execution_record: ExecutionRecord,
        qid: str,
        plan: PersistencePlan,
    ) -> dict[str, Any]:
        """Write published outputs and return the calibration data they replaced."""
        previous_data = self._get_previous_calibration_data(repository, execution_record, qid)
        repository.update_calib_data(
            username=self._username,
            qid=qid,
            chip_id=execution_record.chip_id,
            output_parameters=plan.persisted_parameters,
            project_id=execution_record.project_id,
        )
        return previous_data

    def _maybe_update_backend_params(
        self,
        task: TaskProtocol,
        execution_record: ExecutionRecord,
        qid: str,
        backend: BaseBackend,
        plan: PersistencePlan,
    ) -> None:
        """Sync accepted qubit outputs to backend params."""
        if not plan.output_parameters or not task.is_qubit_task():
            return
        self._update_backend_params(task, backend, execution_record, qid, plan.persisted_parameters)

    @staticmethod
    def _build_persistence_plan(
        task: TaskProtocol,
        output_parameters: OutputParameterMap,
    ) -> PersistencePlan:
        """Expand measured outputs into their declared calibration publish targets.

        Raises
        ------
        ValueError
            If two outputs publish to the same calibration parameter name, or an output's
            ``value`` or ``error`` is not a finite number or ``None``.
        """
        task_name = task.get_name()
        outputs = dict(output_parameters)
        for output_name, parameter in outputs.items():
            require_publishable(task_name, output_name, parameter)
        publish_targets = resolve_publish_targets(task, outputs)
        persisted_parameters: dict[str, Any] = expand_publish_targets(
            outputs, publish_targets, _published_dict, task_name=task_name
        )
        return PersistencePlan(
            output_parameters=outputs,
            persisted_parameters=persisted_parameters,
            publish_targets=publish_targets,
        )

    def _update_backend_params(
        self,
        task: TaskProtocol,
        backend: BaseBackend,
        execution_record: ExecutionRecord,
        qid: str,
        output_parameters: dict[str, Any],
    ) -> None:
        """Update backend parameters using the params updater.

        The calibration database already holds the outputs, and the measurement is not
        repeated, so an export failure neither rolls them back nor fails the task: it
        becomes a ``backend_params_export_failed`` warning on the task result, so the
        backend files' drift from the database stays visible in task history.

        Parameters
        ----------
        task : TaskProtocol
            The task whose result the outputs belong to
        backend : BaseBackend
            The backend
        execution_record : ExecutionRecord
            The execution record
        qid : str
            The qubit ID
        output_parameters : dict[str, Any]
            Published output parameters to update
        """
        updater = backend_params_updater(backend, execution_record.chip_id)
        if updater is None:
            return
        try:
            updater.update(qid, output_parameters)
        except Exception as exc:
            logger.warning("Failed to update backend params for qid=%s: %s", qid, exc)
            self._record_export_failure(task, backend.name, qid, exc)

    def _record_export_failure(
        self, task: TaskProtocol, backend_name: str, qid: str, error: Exception
    ) -> None:
        """Append a ``backend_params_export_failed`` warning to the qid's task result."""
        task_model = self._state_manager.get_task(task.get_name(), task.get_task_type(), qid)
        task_model.warnings = [
            *task_model.warnings,
            TaskWarning(
                code=BACKEND_PARAMS_EXPORT_FAILED,
                message=(
                    f"Outputs of {task.get_name()} were saved to the calibration database but "
                    f"not exported to the {backend_name} parameter files "
                    f"({type(error).__name__}: {error})"
                ),
            ),
        ]

    @staticmethod
    def _attach_previous_database_values(
        task_model: BaseTaskResultModel,
        plan: PersistencePlan,
        previous_data: Mapping[str, Any],
    ) -> None:
        """Add pre-update database values to the history-facing task result."""
        compared_parameters: dict[str, TaskResultOutputParameter] = {}
        for name, parameter in plan.output_parameters.items():
            current = _as_parameter_dict(parameter)
            updates = []
            for target in plan.publish_targets[name]:
                previous = previous_data.get(target)
                previous_value = previous.get("value") if isinstance(previous, dict) else previous
                updates.append(
                    {
                        "parameter_name": target,
                        "previous_value": deepcopy(previous_value),
                        "updated_value": deepcopy(current.get("value")),
                        "updated": True,
                    }
                )
            current["previous_database_value"] = updates[0]["previous_value"]
            current["database_updated"] = True
            current["database_updates"] = updates
            compared_parameters[name] = current

        task_model.output_parameters = compared_parameters

    @staticmethod
    def _mark_database_not_updated(
        task_model: BaseTaskResultModel,
        plan: PersistencePlan,
    ) -> None:
        """Mark history-facing outputs as measured but not written to the database."""
        staged_parameters: dict[str, TaskResultOutputParameter] = {}
        for name, parameter in plan.output_parameters.items():
            current = _as_parameter_dict(parameter)
            current["database_updated"] = False
            current["database_updates"] = [
                {
                    "parameter_name": target,
                    "previous_value": None,
                    "updated_value": deepcopy(current.get("value")),
                    "updated": False,
                }
                for target in plan.publish_targets[name]
            ]
            staged_parameters[name] = current

        task_model.output_parameters = staged_parameters

    def _get_previous_calibration_data(
        self,
        repository: _CalibrationRepository,
        execution_record: ExecutionRecord,
        qid: str,
    ) -> dict[str, Any]:
        """Load pre-update calibration data for project-scoped and legacy executions."""
        return repository.get_calibration_data_for_update(
            username=self._username,
            project_id=execution_record.project_id,
            chip_id=execution_record.chip_id,
            qid=qid,
        )
