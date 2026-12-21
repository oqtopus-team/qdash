"""Backend-specific persistence logic for calibration tasks.

This module provides the BackendSaver class that handles saving task results
to MongoDB and updating backend parameters (e.g. Qubex YAML files).

Extracted from TaskExecutor to isolate backend-specific persistence concerns.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from qdash.datamodel.task import TaskResultOutputParameter, TaskStatusModel
from qdash.plugin_sdk import CalibrationNoteCapability, OutputParameterSpec
from qdash.workflow.backends.adapters import backend_params_updater, resolve_backend_capability
from qdash.workflow.engine.task.result_processor import is_invalid_measurement

if TYPE_CHECKING:
    from qdash.datamodel.task import BaseTaskResultModel
    from qdash.plugin_sdk import BaseBackend
    from qdash.workflow.engine.execution.record import ExecutionRecord
    from qdash.workflow.engine.task.state_manager import TaskStateManager
    from qdash.workflow.engine.task.types import TaskProtocol

logger = logging.getLogger(__name__)

OutputParameterMap = Mapping[str, TaskResultOutputParameter]
"""Output parameters keyed by name; values are parameter models or plain dicts."""

PublishTargets = dict[str, tuple[str, ...]]
"""Calibration parameter names each measured output publishes to."""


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


def resolve_publish_targets(
    task: TaskProtocol,
    output_parameters: OutputParameterMap,
) -> PublishTargets:
    """Map each measured output to the calibration parameter names it publishes.

    An output without a ``publish_targets`` declaration publishes under its own
    name. The same expansion feeds the calibration database write, the in-memory
    ``calib_data``, and the backend params YAML update, so every consumer sees
    the published names rather than the raw output names.
    """
    output_spec = getattr(task.__class__, "output_spec", {})
    publish_targets: PublishTargets = {}
    for output_name in output_parameters:
        declaration = output_spec.get(output_name) if isinstance(output_spec, Mapping) else None
        declared_targets = (
            declaration.publish_targets if isinstance(declaration, OutputParameterSpec) else ()
        )
        publish_targets[output_name] = declared_targets or (output_name,)
    return publish_targets


def _measured_fields(parameter: TaskResultOutputParameter) -> tuple[object, object]:
    """The ``value`` and ``error`` of a parameter model, dict, or bare value."""
    if isinstance(parameter, Mapping):
        return parameter.get("value"), parameter.get("error")
    if hasattr(parameter, "model_dump"):
        return getattr(parameter, "value", None), getattr(parameter, "error", None)
    return parameter, None


def _require_publishable(task_name: str, output_name: str, parameter: object) -> None:
    """Refuse an output whose ``value`` or ``error`` is not a finite number or ``None``.

    The task result processor validates outputs before they are stored, but the task result
    can still be changed afterward, so the calibration database and backend parameter files
    check again before they are written.

    Raises:
        ValueError: The output holds a bool, a non-finite number, or a non-numeric value.
    """
    value, error = _measured_fields(parameter)
    for field_name, item in (("value", value), ("error", error)):
        if is_invalid_measurement(item):
            msg = (
                f"Refusing to publish {task_name}.{output_name}: its {field_name} {item!r} is "
                "not a finite number"
            )
            raise ValueError(msg)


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


class BackendSaver:
    """Handles backend-specific persistence for calibration task results.

    Responsibilities:
    - Persisting results only for tasks the backend accepts
    - Saving calibration data to MongoDB (qubit and coupling repositories)
    - Updating calibration notes on the backend
    - Updating backend parameter files (e.g. Qubex YAML)
    - Saving MUX qubit results to the database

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
    force_update_params : bool, default=False
        Whether to update backend parameters when R² validation fails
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
        force_update_params: bool = False,
        update_calibration_parameters: bool = True,
    ) -> None:
        self._state_manager = state_manager
        self._username = username
        self._calib_dir = calib_dir
        self._task_manager_id = task_manager_id
        self._force_update_params = force_update_params
        self._update_calibration_parameters = update_calibration_parameters

    def save(
        self,
        task: TaskProtocol,
        execution_record: ExecutionRecord,
        qid: str,
        backend: BaseBackend,
        success: bool,
    ) -> None:
        """Dispatch to the correct backend-specific saver.

        Parameters
        ----------
        task : TaskProtocol
            The task
        execution_record : ExecutionRecord
            The execution record
        qid : str
            The qubit ID
        backend : BaseBackend
            The backend
        success : bool
            Whether backend updates should be applied
        """
        if backend.accepts_task(task):
            self._save_calibration(task, execution_record, qid, backend, success)

    def save_mux_qid(
        self,
        task: TaskProtocol,
        execution_record: ExecutionRecord,
        qid: str,
        backend: BaseBackend | None = None,
    ) -> None:
        """Save MUX task results for a single qid to database.

        Parameters
        ----------
        task : TaskProtocol
            The task instance
        execution_record : ExecutionRecord
            The execution record
        qid : str
            The qubit ID
        backend : BaseBackend | None
            Backend used to sync parameter files for immediate downstream tasks.
        """
        # Output parameters were already processed and stored (and calib_data
        # updated) by put_output_parameters during MUX distribution.
        task_model = self._state_manager.get_task(task.get_name(), task.get_task_type(), qid)
        plan = self._build_persistence_plan(task, task_model.output_parameters)

        if not plan.output_parameters or not _is_publishable_task(task_model):
            return
        if not self._update_calibration_parameters:
            self._mark_database_not_updated(task_model, plan)
            return

        from qdash.repository import MongoQubitCalibrationRepository

        previous_data = self._write_calibration_db(
            MongoQubitCalibrationRepository(), execution_record, qid, plan
        )
        if backend is not None:
            self._update_backend_params(backend, execution_record, qid, plan.persisted_parameters)
        self._attach_previous_database_values(task_model, plan, previous_data)

    def _save_calibration(
        self,
        task: TaskProtocol,
        execution_record: ExecutionRecord,
        qid: str,
        backend: BaseBackend,
        success: bool,
    ) -> None:
        """Persist outputs to the calibration note, database and backend parameter store.

        Parameters
        ----------
        task : TaskProtocol
            The task
        execution_record : ExecutionRecord
            The execution record
        qid : str
            The qubit ID
        backend : BaseBackend
            The backend
        success : bool
            Whether backend updates should be applied
        """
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

        self._persist_to_calibration_db(task, execution_record, qid, task_model, plan, success)
        # The database write above already refused (and logged) a failed task.
        if task_model.status != TaskStatusModel.FAILED:
            self._maybe_update_backend_params(task, execution_record, qid, backend, plan, success)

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
        success: bool,
    ) -> None:
        """Write qubit or coupling outputs to the authoritative calibration database.

        Staged runs, failed tasks, and results saved with ``success=False`` (a
        rejected validation or failed R²) never reach the database, even when a
        caller left unvalidated outputs on the task.
        """
        if (
            not plan.output_parameters
            or not self._update_calibration_parameters
            or not _is_publishable_task(task_model)
        ):
            return
        if not success:
            logger.warning(
                "Refusing to write unvalidated outputs of %s (task_id=%s) to the calibration DB",
                task_model.name,
                task_model.task_id,
            )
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
        success: bool,
    ) -> None:
        """Sync accepted qubit outputs to backend params.

        A result saved with ``success=False`` (a rejected validation or failed R²)
        never reaches backend params, even with ``force_update_params``.
        """
        if not success:
            logger.info(
                "Skipping backend parameter updates for %s: the result was not accepted%s",
                task.get_name(),
                " (force_update_params does not apply)" if self._force_update_params else "",
            )
            return
        if not plan.output_parameters or not task.is_qubit_task():
            return
        self._update_backend_params(backend, execution_record, qid, plan.persisted_parameters)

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
        outputs = dict(output_parameters)
        publish_targets = resolve_publish_targets(task, outputs)
        persisted_parameters: dict[str, Any] = {}

        for output_name, parameter in outputs.items():
            _require_publishable(task.get_name(), output_name, parameter)
            targets = publish_targets[output_name]
            for target in targets:
                if target in persisted_parameters:
                    raise ValueError(f"Multiple outputs publish to '{target}' in {task.get_name()}")
                if targets == (output_name,):
                    persisted_parameters[target] = parameter
                    continue
                published = _as_parameter_dict(parameter)
                published["parameter_name"] = target
                persisted_parameters[target] = published

        return PersistencePlan(
            output_parameters=outputs,
            persisted_parameters=persisted_parameters,
            publish_targets=publish_targets,
        )

    def _update_backend_params(
        self,
        backend: BaseBackend,
        execution_record: ExecutionRecord,
        qid: str,
        output_parameters: dict[str, Any],
    ) -> None:
        """Update backend parameters using the params updater.

        Parameters
        ----------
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
