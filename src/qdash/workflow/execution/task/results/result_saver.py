"""Persist accepted calibration task results.

``ResultSaver`` writes an accepted result's outputs to the calibration database and the
backend parameter files (e.g. Qubex YAML) and updates the backend calibration note. A
rejected result reaches only :meth:`ResultSaver.record_rejected_note`, which updates the
note and writes nothing else.
"""

from __future__ import annotations

import logging
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final
from uuid import uuid4

from qdash.common.utils.datetime import now
from qdash.common.utils.redaction import error_diagnostic
from qdash.datamodel.task import (
    NativeExportRecord,
    NativeExportStatus,
    TaskResultOutputParameter,
    TaskStatusModel,
)
from qdash.plugin_sdk import (
    CalibrationNoteCapability,
    DeferredCalibrationNoteCapability,
    TaskWarning,
)
from qdash.workflow.backends.adapters import backend_params_updater, resolve_backend_capability
from qdash.workflow.execution.task.results.native_export import (
    CHECKPOINT_FAILED,
    HANDED_OVER,
    INTERRUPTED,
    NATIVE_EXPORT_CLAIM_TTL,
    NOT_EXPORTED,
    SUPERSEDED,
    UNVERIFIABLE,
    can_verify,
    claimed,
    dequeued,
    export_current,
    failed_export,
    given_already,
    keep_exported_versions,
    mark_superseded,
    may_have_run,
    next_revision,
    outcomes_of,
    parameter_version,
    record_result,
    same_version,
    settled_status,
    superseded_parameters,
)
from qdash.workflow.execution.task.results.publication import (
    OutputParameterMap,
    PublishTargets,
    expand_publish_targets,
    require_publishable,
    resolve_publish_targets,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from datetime import timedelta

    from qdash.datamodel.task import BaseTaskResultModel, NativeExportParameterOutcome
    from qdash.plugin_sdk import BaseBackend, ParamsApplyRecord
    from qdash.repository.calibration_state import (
        CalibrationStateStore,
        CalibrationTargetType,
        CalibrationWriteResult,
    )
    from qdash.workflow.execution.record.record import ExecutionRecord
    from qdash.workflow.execution.task.results.native_export import NativeExportResult
    from qdash.workflow.execution.task.state import TaskState
    from qdash.workflow.execution.task.types import TaskProtocol

    ExportCheckpoint = Callable[
        [BaseTaskResultModel, ExecutionRecord, NativeExportRecord | None], bool
    ]

logger = logging.getLogger(__name__)

BACKEND_PARAMS_EXPORT_FAILED: Final = "backend_params_export_failed"
"""``TaskWarning`` code for published outputs the backend parameter files did not receive."""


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

    The task runner rolls back a failed task's outputs, so this only guards a caller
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


def _merged_outcomes(
    earlier: Iterable[NativeExportParameterOutcome], later: Iterable[NativeExportParameterOutcome]
) -> list[NativeExportParameterOutcome]:
    """One outcome for each parameter, the later one where there are two."""
    merged = {outcome.parameter_name: outcome for outcome in (*earlier, *later)}
    return list(merged.values())


class ResultSaver:
    """Persists accepted calibration task results and records rejected ones' notes.

    Responsibilities:
    - Persisting results only for tasks the backend accepts
    - Saving calibration data through the calibration state store
    - Updating calibration notes on the backend
    - Updating backend parameter files (e.g. Qubex YAML)

    Single, batch and MUX-distributed results all go through :meth:`save` when accepted
    and :meth:`record_rejected_note` when rejected.

    Parameters
    ----------
    state : TaskState
        Task state the output parameters are read from
    username : str
        Current username
    calib_dir : str
        Calibration data directory
    task_manager_id : str
        The unique TaskManager ID (used for note files)
    update_calibration_parameters : bool, default=True
        Whether validated outputs replace the current calibration values in the
        database and backend. Task history, figures and raw data are saved either way.
    calibration_state : CalibrationStateStore | None, default=None
        The store the outputs are written to; None writes to MongoDB.
    export_checkpoint : ExportCheckpoint | None
        Persists the task's ``native_export`` as it changes while the task still runs, over
        the record given as its last argument, and returns whether it did; nothing is
        exported when it did not. That argument is None for the first record of an export,
        which the callback may renumber to follow an earlier one. None leaves the record to the task's final
        save.
    export_claim_ttl : timedelta
        How long the export is reserved for this worker; see ``NATIVE_EXPORT_CLAIM_TTL``.
    on_note : Callable[[str, Mapping[str, Any]], None] | None
        Receives a qid and the calibration note entries of its result, for the caller to
        publish once it accepted the result. The note is updated at once without it, and on
        a backend with no ``DeferredCalibrationNoteCapability``.
    """

    def __init__(
        self,
        state: TaskState,
        username: str,
        calib_dir: str,
        task_manager_id: str,
        update_calibration_parameters: bool = True,
        calibration_state: CalibrationStateStore | None = None,
        export_checkpoint: ExportCheckpoint | None = None,
        export_claim_ttl: timedelta = NATIVE_EXPORT_CLAIM_TTL,
        on_note: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._state = state
        self._username = username
        self._calib_dir = calib_dir
        self._task_manager_id = task_manager_id
        self._update_calibration_parameters = update_calibration_parameters
        self._calibration_state = calibration_state
        self._export_checkpoint = export_checkpoint
        self._export_claim_ttl = export_claim_ttl
        self._on_note = on_note

    def save(
        self,
        task: TaskProtocol,
        execution_record: ExecutionRecord,
        qid: str,
        backend: BaseBackend,
        *,
        on_write: Callable[[CalibrationWriteResult], None] | None = None,
        on_export: Callable[[ParamsApplyRecord], None] | None = None,
    ) -> CalibrationWriteResult | None:
        """Persist one accepted qid's outputs to the note, database and backend params.

        ``on_write`` receives the calibration database write as soon as it is made, before
        the export and backend parameter steps, so a caller learns of it even when one of
        those fails afterwards. ``on_export`` likewise receives what undoes the backend
        parameter files the export changed, if it changed any and the backend can undo it.

        Only an accepted result is saved here; a rejected one goes to
        :meth:`record_rejected_note`. A task the backend does not accept saves nothing.

        Returns what the calibration database write did, ``None`` when nothing was
        written (staged outputs, no outputs, or a task the backend does not accept).
        """
        if not backend.accepts_task(task):
            return None
        task_name = task.get_name()
        task_model = self._state.get_task(task_name, task.get_task_type(), qid)
        plan = self._build_persistence_plan(task, task_model.output_parameters)

        self._maybe_update_calibration_note(task, execution_record, qid, backend)

        if not self._update_calibration_parameters:
            logger.info(
                "Staging output parameters for %s without calibration/backend write-back",
                task_name,
            )
            self._mark_database_not_updated(task_model, plan)
            task_model.native_export = next_revision(
                self._new_export_record(task, execution_record, qid, backend, {}),
                task_model.native_export,
            )
            return None

        written = self._persist_to_calibration_db(
            task, execution_record, qid, task_model, plan, on_write=on_write
        )
        # The database write above already refused (and logged) a failed task.
        if task_model.status == TaskStatusModel.FAILED:
            return written
        # The stored form also holds fields merged from the parameter it replaced.
        stored = (
            {**plan.persisted_parameters, **written.updated_values} if written is not None else {}
        )
        record = next_revision(
            self._new_export_record(task, execution_record, qid, backend, stored),
            task_model.native_export,
        )
        task_model.native_export = record
        if stored and task.is_qubit_task():
            self._update_backend_params(
                task,
                backend,
                execution_record,
                qid,
                task_model,
                record,
                plan.persisted_parameters,
                on_export=on_export,
            )
        return written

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
        """Let the backend update its calibration note for ``task``, or hand over the entries.

        The backend decides what the task publishes, if anything. Backends without a
        ``CalibrationNoteCapability`` keep no note.
        """
        notes = resolve_backend_capability(backend, CalibrationNoteCapability)
        if notes is None:
            return
        note_qid = qid if task.is_qubit_task() or task.is_coupling_task() else None
        if self._on_note is not None and isinstance(notes, DeferredCalibrationNoteCapability):
            note = notes.extract_note(
                chip_id=execution_record.chip_id,
                execution_id=execution_record.execution_id,
                project_id=execution_record.project_id,
                qid=note_qid,
                task=task,
            )
            if note is not None:
                self._on_note(qid, note)
            return
        notes.update_note(
            username=self._username,
            chip_id=execution_record.chip_id,
            calib_dir=self._calib_dir,
            execution_id=execution_record.execution_id,
            task_manager_id=self._task_manager_id,
            project_id=execution_record.project_id,
            qid=note_qid,
            task=task,
        )

    def _persist_to_calibration_db(
        self,
        task: TaskProtocol,
        execution_record: ExecutionRecord,
        qid: str,
        task_model: BaseTaskResultModel,
        plan: PersistencePlan,
        *,
        on_write: Callable[[CalibrationWriteResult], None] | None = None,
    ) -> CalibrationWriteResult | None:
        """Write qubit or coupling outputs to the authoritative calibration database.

        Returns what the write did, ``None`` when nothing was written. Staged runs and
        failed tasks never reach the database. ``on_write`` receives the write as soon as
        the database made it, before anything else here can fail.
        """
        if (
            not plan.output_parameters
            or not self._update_calibration_parameters
            or not _is_publishable_task(task_model)
        ):
            return None
        target_type = self._calibration_target_type(task)
        if target_type is None:
            return None
        written = self._write_calibration_db(target_type, execution_record, qid, plan)
        if on_write is not None:
            on_write(written)
        self._attach_previous_database_values(task_model, plan, written.previous_values)
        return written

    @staticmethod
    def _calibration_target_type(task: TaskProtocol) -> CalibrationTargetType | None:
        """Whether the task's outputs belong to a qubit or a coupling, if either."""
        if task.is_qubit_task():
            return "qubit"
        if task.is_coupling_task():
            return "coupling"
        return None

    def _calibration_store(self) -> CalibrationStateStore:
        if self._calibration_state is not None:
            return self._calibration_state
        from qdash.repository.calibration_state import MongoCalibrationStateStore

        return MongoCalibrationStateStore()

    def _write_calibration_db(
        self,
        target_type: CalibrationTargetType,
        execution_record: ExecutionRecord,
        qid: str,
        plan: PersistencePlan,
    ) -> CalibrationWriteResult:
        """Write published outputs and return the values stored and the ones they replaced.

        The replaced values come from the write itself, so a concurrent writer between a
        read and the write can never be reported as the previous value.
        """
        from qdash.repository.calibration_state import CalibrationTarget, CalibrationWriteOptions

        return self._calibration_store().apply_parameters(
            CalibrationTarget(
                project_id=execution_record.project_id,
                chip_id=execution_record.chip_id,
                qid=qid,
                target_type=target_type,
            ),
            plan.persisted_parameters,
            CalibrationWriteOptions(username=self._username, source="workflow"),
        )

    def _new_export_record(
        self,
        task: TaskProtocol,
        execution_record: ExecutionRecord,
        qid: str,
        backend: BaseBackend,
        stored: Mapping[str, Any],
    ) -> NativeExportRecord:
        """The export record of the ``stored`` parameters, before any export runs.

        Only published qubit parameters are exported, so any other record is final.
        """
        exports = bool(stored) and task.is_qubit_task()
        return NativeExportRecord(
            status=NativeExportStatus.PENDING if exports else NativeExportStatus.NOT_APPLICABLE,
            backend=backend.name,
            chip_id=execution_record.chip_id,
            qid=qid,
            target_type=self._calibration_target_type(task),
            published_parameters=sorted(stored),
            parameter_versions={name: parameter_version(item) for name, item in stored.items()},
            updated_at=now(),
        )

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
        task_model: BaseTaskResultModel,
        pending: NativeExportRecord,
        parameters: dict[str, Any],
        *,
        on_export: Callable[[ParamsApplyRecord], None] | None = None,
    ) -> None:
        """Export one qid's published outputs to the backend and record how it went.

        The calibration database already holds the outputs, and the measurement is not
        repeated, so an export failure neither rolls them back nor fails the task. It is
        recorded in the task result's ``native_export``, which a reconciliation can retry,
        and as a ``backend_params_export_failed`` warning.

        The pending record is checkpointed before the exporter is created, so an
        interruption from there on leaves a durable trace of what was published. Nothing is
        exported when that record cannot be stored. It also claims the export, so a
        reconciliation leaves it alone while this worker is alive.

        When a worker still exports what an interrupted run of this task published, nothing
        is exported here either: the publication was added to that worker's record, which a
        reconciliation then picks up.
        """
        claim_id = uuid4().hex
        claim = claimed(pending, self._export_claim_ttl, claim_id)
        stored = self._checkpoint(task_model, execution_record, claim, expected=None)
        # The checkpoint numbers the record after the one it replaces, and carries over what
        # that one still had to export.
        first = held = task_model.native_export or claim

        def renew_claim(names: Iterable[str]) -> str | None:
            """Give each write the whole claim period, and record what it is about to write."""
            nonlocal held
            writing = outcomes_of(names, NativeExportStatus.UNKNOWN, INTERRUPTED)
            started = first.model_copy(
                update={"parameter_outcomes": _merged_outcomes(first.parameter_outcomes, writing)}
            )
            renewed = next_revision(claimed(started, self._export_claim_ttl, claim_id), held)
            if not self._checkpoint(task_model, execution_record, renewed, expected=held):
                return CHECKPOINT_FAILED
            held = task_model.native_export or renewed
            return None

        versions: Mapping[str, dict[str, Any]] = {}
        if stored:
            result, versions = self._export(
                backend, execution_record, qid, pending, first, parameters, renew_claim=renew_claim
            )
        else:
            result = failed_export(HANDED_OVER if first.resync_requested else CHECKPOINT_FAILED)
        if on_export is not None and result.apply_record is not None:
            on_export(result.apply_record)
        if result.error is not None:
            logger.warning("Failed to update backend params for qid=%s: %s", qid, result.error)
            self._warn_export_failure(task_model, task.get_name(), backend.name, result.error)
        if first.parameter_outcomes:
            news = keep_exported_versions(result.outcomes, first.parameter_outcomes)
            outcomes = tuple(_merged_outcomes(first.parameter_outcomes, news))
            status = result.status if result.error is not None else settled_status(outcomes)
            result = replace(result, outcomes=outcomes, status=status)
        if first.resync_requested:
            # The stored record belongs to the other worker; this one is only the task's own.
            task_model.native_export = record_result(first, result)
            return
        # Over this worker's own claim only. Without one, nothing was exported, and the failure
        # is recorded as a new publication. If this is not stored, a claimed record stays
        # pending, which is still recoverable.
        final = next_revision(dequeued(record_result(first, result), versions), held)
        self._checkpoint(task_model, execution_record, final, expected=held if stored else None)

    def _export(
        self,
        backend: BaseBackend,
        execution_record: ExecutionRecord,
        qid: str,
        pending: NativeExportRecord,
        first: NativeExportRecord,
        parameters: dict[str, Any],
        *,
        renew_claim: Callable[[Iterable[str]], str | None],
    ) -> tuple[NativeExportResult, dict[str, dict[str, Any]]]:
        """Export the parameters ``pending`` published; never raises.

        Creating the exporter can take long enough for another task to publish, so the
        database is read again right before the write, and by the export after it. A value
        replaced meanwhile is left to its publisher, unless the parameter is queued on the
        claimed record ``first``: then the stored value is exported, whichever run of this
        task published it. Also returns the stored versions that were found.
        """
        try:
            updater = backend_params_updater(backend, execution_record.chip_id)
            if updater is None:
                return NOT_EXPORTED, {}
            read = self._stored_reader(execution_record, qid, pending)
            stored = read(pending.published_parameters)
            versions = {name: parameter_version(item) for name, item in stored.items()}
            queued = pending.model_copy(update={"resync_parameters": first.resync_parameters})
            superseded = superseded_parameters(queued, stored)
            earlier = {outcome.parameter_name: outcome for outcome in first.parameter_outcomes}
            settled: list[NativeExportParameterOutcome] = []
            current: dict[str, Any] = {}
            for name, item in parameters.items():
                if name in superseded:
                    continue
                outcome = earlier.get(name)
                if outcome is not None and not can_verify(updater):
                    # Another run of this task may have written this parameter already. That
                    # includes the very value this run published: equal versions do not tell
                    # which of the two runs wrote it.
                    given = given_already(outcome, versions[name])
                    if given is not None:
                        settled.append(given)
                        continue
                    if may_have_run(first, name):
                        settled += outcomes_of([name], NativeExportStatus.UNKNOWN, UNVERIFIABLE)
                        continue
                own = same_version(pending.parameter_versions[name], versions[name])
                current[name] = item if own else stored[name]
            result, replaced = NOT_EXPORTED, frozenset[str]()
            if current:
                result, replaced = export_current(
                    updater,
                    qid,
                    current,
                    read=read,
                    versions={name: versions[name] for name in current},
                    before_write=lambda: renew_claim(current),
                    verify_first=False,
                )
            result = replace(result, outcomes=(*settled, *result.outcomes))
        except Exception as error:
            return failed_export(error), {}
        followed = replaced - set(first.resync_parameters)
        reasons = superseded | dict.fromkeys(followed, SUPERSEDED)
        return mark_superseded(result, reasons), versions

    def _stored_reader(
        self, execution_record: ExecutionRecord, qid: str, pending: NativeExportRecord
    ) -> Callable[[Sequence[str]], Mapping[str, Any]]:
        """Reads the qubit's current parameters.

        The stored values of a legacy execution without a project cannot be read, so its
        published ones are taken as current.
        """
        if execution_record.project_id is None:
            return lambda _names: pending.parameter_versions
        from qdash.repository.calibration_state import CalibrationTarget

        target = CalibrationTarget(
            project_id=execution_record.project_id,
            chip_id=execution_record.chip_id,
            qid=qid,
            target_type="qubit",
        )
        store = self._calibration_store()
        return lambda names: store.read_parameters(target, names=names) or {}

    def _checkpoint(
        self,
        task_model: BaseTaskResultModel,
        execution_record: ExecutionRecord,
        record: NativeExportRecord,
        *,
        expected: NativeExportRecord | None,
    ) -> bool:
        """Set and persist the task's export record before its run ends; False on failure."""
        task_model.native_export = record
        if self._export_checkpoint is None:
            return True
        try:
            return self._export_checkpoint(task_model, execution_record, expected)
        except Exception as error:
            logger.warning("Native export checkpoint failed: %s", error_diagnostic(error))
            return False

    @staticmethod
    def _warn_export_failure(
        task_model: BaseTaskResultModel, task_name: str, backend_name: str, diagnostic: str
    ) -> None:
        """Append a ``backend_params_export_failed`` warning to the task result."""
        task_model.warnings = [
            *task_model.warnings,
            TaskWarning(
                code=BACKEND_PARAMS_EXPORT_FAILED,
                message=(
                    f"Outputs of {task_name} were saved to the calibration database but "
                    f"not exported to the {backend_name} parameter files ({diagnostic})"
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
