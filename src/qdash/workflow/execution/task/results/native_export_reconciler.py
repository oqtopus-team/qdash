"""Retry a task result's native export from the calibration database, without measuring.

A task result publishes to the calibration database first and to its backend's native
parameters second. When the second step was interrupted or failed, its ``native_export``
record names what was published and :class:`NativeExportReconciler` finishes the job. It
reads the values from the database, never from the recorded result, and no task, analysis,
or hardware runs again.

A parameter the database holds in a newer version is not exported as published. When an
earlier attempt may have left the older value in the backend, an exporter that can verify is
asked for the *current* value and writes it if the backend holds another one; only then is
the parameter reported as superseded.

An exporter that cannot verify must not repeat a write that may have run. The record is
therefore stored as ``unknown`` before such a write, so an interruption blocks the next retry
until the caller opts in, and a parameter it already completed is not written again.

Every record is stored with a compare-and-set against the revision it follows. Of several
workers, or callers holding an old copy of a task result, only one can claim an attempt; the
others write nothing. The claim expires, so an attempt whose worker died can be taken over,
but not one that is still running. A task that publishes again during an attempt adds its
parameters to the record, which then ends up pending for the next reconciliation.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol, get_args
from uuid import uuid4

from qdash.common.utils.datetime import now
from qdash.common.utils.redaction import error_diagnostic, safe_text
from qdash.datamodel.task import (
    RECOVERABLE_NATIVE_EXPORT_STATUSES,
    NativeExportParameterOutcome,
    NativeExportRecord,
    NativeExportStatus,
)
from qdash.repository.calibration_state.types import CalibrationTarget
from qdash.workflow.backends.adapters import backend_params_updater
from qdash.workflow.backends.factory import create_backend
from qdash.workflow.execution.task.results.native_export import (
    CHECKPOINT_FAILED,
    DELETED,
    INTERRUPTED,
    NATIVE_EXPORT_CLAIM_TTL,
    NOT_EXPORTED,
    SUPERSEDED,
    UNVERIFIABLE,
    NativeExportResult,
    NativeExportStore,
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
    store_owned,
    superseded_parameters,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import timedelta

    from qdash.plugin_sdk import BaseBackend, ParamsUpdater
    from qdash.repository.calibration_state import CalibrationStateStore

    UpdaterResolver = Callable[[str, NativeExportRecord], ParamsUpdater | None]

logger = logging.getLogger(__name__)

ReconcileMode = Literal["recorded_if_current", "latest"]
"""``recorded_if_current`` exports only parameters still stored as the task published them;
``latest`` exports whatever the database holds now for the parameters the task published."""

_NOT_STORED: Final = "The outcome could not be stored in task history"
_CLAIMED: Final = (
    "the task result does not exist, or another attempt changed its record since it was read"
)
_IN_PROGRESS: Final = (
    "Another worker may still be running this export; nothing was written. Retry after its "
    "claim expired"
)
_NO_EXPORTER: Final = "The backend no longer offers an exporter to finish an earlier export with"


class ReconcilableTaskResult(Protocol):
    """The part of a task result, stored or in memory, a reconciliation reads."""

    @property
    def project_id(self) -> str | None: ...

    @property
    def task_id(self) -> str: ...

    @property
    def native_export(self) -> NativeExportRecord | None: ...


class NativeExportRepository(NativeExportStore, Protocol):
    """Stores and finds the native export records of task results."""

    def list_pending_native_exports(
        self,
        *,
        project_id: str | None,
        chip_id: str | None = None,
        execution_id: str | None = None,
        statuses: Sequence[NativeExportStatus] = RECOVERABLE_NATIVE_EXPORT_STATUSES,
    ) -> Sequence[ReconcilableTaskResult]:
        """The task results whose export is in one of ``statuses``, oldest first."""
        ...


@dataclass(frozen=True)
class ReconcileExportOutcome:
    """What one reconciliation found and did.

    Attributes
    ----------
    record
        The task result's native export record after the reconciliation. It is ``failed``
        with an error when it could not be stored.
    exported_parameters
        Parameters whose current value the backend now holds as far as its exporter can
        tell, including those that needed no write.
    superseded_parameters
        Published parameters the database no longer holds as published. The backend does not
        hold the published value either, as far as its exporter can tell.
    wrote_backend
        Whether the exporter was asked to write, even if that failed.
    """

    task_id: str
    qid: str
    previous_status: NativeExportStatus
    record: NativeExportRecord
    exported_parameters: tuple[str, ...] = ()
    superseded_parameters: tuple[str, ...] = ()
    unmapped_parameters: tuple[str, ...] = ()
    wrote_backend: bool = False


@dataclass(frozen=True)
class _Plan:
    """What to do with each published parameter.

    Every published parameter is either in ``exports`` or has its one outcome in ``settled``.
    ``superseded`` names the exports of a newer value than the published one, which are
    reported as superseded, with the reason. ``versions`` are the stored versions the plan
    was made from.
    """

    exports: dict[str, Any]
    settled: tuple[NativeExportParameterOutcome, ...]
    superseded: dict[str, str]
    versions: dict[str, dict[str, Any]]


def create_recorded_updater(project_id: str, record: NativeExportRecord) -> ParamsUpdater | None:
    """The exporter of the backend ``record`` names, on a backend that is never connected."""
    backend = create_backend(
        backend=record.backend,
        config={
            "task_type": "qubit",
            "qids": [record.qid],
            "chip_id": record.chip_id,
            "project_id": project_id,
        },
    )
    return backend_params_updater(backend, record.chip_id)


class NativeExportReconciler:
    """Brings native parameters in line with the calibration database, one task at a time.

    Parameters
    ----------
    calibration_state : CalibrationStateStore
        The authoritative values; only read.
    task_result_repo : NativeExportRepository | None, default=None
        Where records are stored and recoverable ones are found. Nothing is written to a
        backend unless the attempt is stored first. Without a repository the caller owns
        the record's durability, including across an interruption.
    updater_resolver : UpdaterResolver | None, default=None
        Creates the exporter for ``(project_id, record)`` when a call passes neither a
        backend nor an updater; None creates the backend the record names, for the project
        and chip of the record.
    claim_ttl : timedelta
        How long a started export is reserved for this reconciler; see
        ``NATIVE_EXPORT_CLAIM_TTL``.
    """

    def __init__(
        self,
        calibration_state: CalibrationStateStore,
        *,
        task_result_repo: NativeExportRepository | None = None,
        updater_resolver: UpdaterResolver | None = None,
        claim_ttl: timedelta = NATIVE_EXPORT_CLAIM_TTL,
    ) -> None:
        self._calibration_state = calibration_state
        self._task_result_repo = task_result_repo
        self._updater_resolver = updater_resolver or create_recorded_updater
        self._claim_ttl = claim_ttl

    def reconcile_pending_exports(
        self,
        *,
        project_id: str,
        chip_id: str | None = None,
        execution_id: str | None = None,
        backend: BaseBackend | None = None,
        mode: ReconcileMode = "recorded_if_current",
        allow_unverified_retry: bool = False,
    ) -> list[ReconcileExportOutcome]:
        """Reconcile every pending, failed, partial, or unknown export, oldest first.

        With ``backend``, results another backend exported are skipped. Without it, each
        result gets a backend of its own project and chip.

        Raises
        ------
        ValueError
            If the reconciler has no task result repository, ``mode`` is unknown, or
            ``backend`` was configured for another project or chip than a result it would
            export. Nothing is exported then.
        """
        _check_mode(mode)
        if self._task_result_repo is None:
            raise ValueError("Finding pending native exports needs a task result repository")
        if backend is not None:
            _check_backend_scope(backend, project_id=project_id, chip_id=chip_id)
        task_results = [
            task_result
            for task_result in self._task_result_repo.list_pending_native_exports(
                project_id=project_id, chip_id=chip_id, execution_id=execution_id
            )
            if backend is None
            or (
                task_result.native_export is not None
                and task_result.native_export.backend == backend.name
            )
        ]
        if backend is not None:
            for task_result in task_results:
                _check_backend(backend, task_result)
        return [
            self.reconcile_task_result(
                task_result,
                backend=backend,
                mode=mode,
                allow_unverified_retry=allow_unverified_retry,
            )
            for task_result in task_results
        ]

    def reconcile_task_result(
        self,
        task_result: ReconcilableTaskResult,
        *,
        backend: BaseBackend | None = None,
        updater: ParamsUpdater | None = None,
        mode: ReconcileMode = "recorded_if_current",
        allow_unverified_retry: bool = False,
    ) -> ReconcileExportOutcome:
        """Export the values ``task_result`` published, if the database still holds them.

        An exporter that can verify is asked first, so values it already holds are not
        written again. One that cannot verify is not asked to repeat an export that may
        have run, unless ``allow_unverified_retry``; the record then becomes ``unknown``.
        A failed export is recorded, not raised, and so is a record that cannot be stored.
        An export another worker may still be running is refused with a ``failed`` outcome
        that is not stored.
        An error reading the calibration database before the export is raised.

        The caller answers for the destination of an ``updater`` it passes.

        Raises
        ------
        ValueError
            If the task result has no native export record or no project, ``mode`` is
            unknown, or ``backend`` is not the backend, project, and chip it was exported to.
        """
        _check_mode(mode)
        record = task_result.native_export
        if record is None:
            raise ValueError(f"Task result {task_result.task_id} has no native export record")
        if backend is not None:
            _check_backend(backend, task_result)
        # Only published qubit parameters are ever exported; staged ones must never be.
        if not record.published_parameters or record.target_type != "qubit":
            return _outcome(task_result.task_id, record, record, wrote=False)
        project_id = task_result.project_id
        if project_id is None:
            raise ValueError(
                f"Task result {task_result.task_id} has no project, so its current calibration "
                "values cannot be read"
            )
        if record.is_claimed(now()):
            refused = _with_problem(record, _IN_PROGRESS)
            return _outcome(task_result.task_id, record, refused, wrote=False)
        target = CalibrationTarget(
            project_id=project_id,
            chip_id=record.chip_id,
            qid=record.qid,
            target_type=record.target_type,
        )

        def read(names: Sequence[str]) -> Mapping[str, Any]:
            return self._calibration_state.read_parameters(target, names=names) or {}

        def resolve() -> ParamsUpdater | None:
            if updater is not None:
                return updater
            if backend is not None:
                return backend_params_updater(backend, record.chip_id)
            return self._updater_resolver(project_id, record)

        history = _History(self._task_result_repo, task_result, record)
        # An abandoned claim ends here; this attempt covers all it had to export.
        start = record.model_copy(
            update={"claim_id": None, "claim_expires_at": None, "resync_requested": False}
        )
        updated, wrote = self._reconcile(
            start,
            history=history,
            read=read,
            resolve=resolve,
            mode=mode,
            allow_unverified_retry=allow_unverified_retry,
        )
        if updated is start:
            updated = record
        else:
            updated = updated.model_copy(
                update={
                    "parameter_outcomes": list(
                        keep_exported_versions(
                            updated.parameter_outcomes, record.parameter_outcomes
                        )
                    )
                }
            )
            problem = history.store(updated)
            updated = history.stored if problem is None else _with_problem(updated, problem)
        return _outcome(task_result.task_id, record, updated, wrote=wrote)

    def _reconcile(
        self,
        record: NativeExportRecord,
        *,
        history: _History,
        read: Callable[[Sequence[str]], Mapping[str, Any]],
        resolve: Callable[[], ParamsUpdater | None],
        mode: ReconcileMode,
        allow_unverified_retry: bool,
    ) -> tuple[NativeExportRecord, bool]:
        """The record after the export, ``record`` itself when it stands, and whether it wrote."""
        superseded = superseded_parameters(record, read(record.published_parameters))
        if mode == "latest":
            superseded = {name: why for name, why in superseded.items() if why == DELETED}
        if len(superseded) == len(record.published_parameters) and not _may_have_written(record):
            return record_result(record, mark_superseded(NOT_EXPORTED, superseded)), False
        try:
            updater = resolve()
        except Exception as error:
            return _not_started(record, failed_export(error)), False
        if updater is None:
            if any(may_have_run(record, name) for name in record.published_parameters):
                unfinished = replace(NOT_EXPORTED, status=NativeExportStatus.UNKNOWN)
                return _not_started(record, replace(unfinished, error=_NO_EXPORTER)), False
            exported = any(item.exported_version for item in record.parameter_outcomes)
            if record.attempts > 0 or exported:
                return _not_started(record, failed_export(_NO_EXPORTER)), False
            return record_result(record, mark_superseded(NOT_EXPORTED, superseded)), False

        # Creating the exporter can take a while, so plan from what is stored now.
        verifiable = can_verify(updater)
        plan = _plan(
            record,
            read(record.published_parameters),
            mode,
            verifiable=verifiable,
            allow_unverified_retry=allow_unverified_retry,
        )
        if not plan.exports:
            settled = _settled(record, plan)
            if mode == "latest":
                settled = _at_exported_versions(settled)
            return dequeued(settled, plan.versions), False

        def before_write() -> str | None:
            started = claimed(
                _started(record, plan, verifiable=verifiable), self._claim_ttl, history.claim_id
            )
            problem = history.store(started)
            return None if problem is None else f"{CHECKPOINT_FAILED}. {problem}"

        result, replaced = export_current(
            updater, record.qid, plan.exports, read=read, before_write=before_write
        )
        reasons = dict(plan.superseded)
        if mode == "recorded_if_current":
            followed = replaced - reasons.keys() - set(record.resync_parameters)
            reasons |= dict.fromkeys(followed, SUPERSEDED)
        if result.error is not None and not result.outcomes:
            return _not_started(record, result), result.wrote
        result = mark_superseded(result, reasons)
        outcomes = (*plan.settled, *result.outcomes)
        if result.error is None:
            status = settled_status(outcomes)
            error = UNVERIFIABLE if status == NativeExportStatus.UNKNOWN else None
            result = replace(result, status=status, error=error)
        updated = record_result(record, replace(result, outcomes=outcomes))
        if mode == "latest":
            updated = _at_exported_versions(updated)
        return dequeued(updated, plan.versions), result.wrote


class _History:
    """Stores the records of one attempt, each only over the one before it."""

    def __init__(
        self,
        repo: NativeExportRepository | None,
        task_result: ReconcilableTaskResult,
        record: NativeExportRecord,
    ) -> None:
        self._repo = repo
        self._project_id = task_result.project_id
        self._task_id = task_result.task_id
        self._owned = False
        self.stored = record
        self.claim_id = uuid4().hex

    def store(self, record: NativeExportRecord) -> str | None:
        """Store ``record`` as the next revision; why that failed, or None.

        ``stored`` then is the record as stored, with anything published meanwhile.
        """
        if self._repo is None:
            self.stored = next_revision(record, self.stored)
            return None
        try:
            stored = self._store(self._repo, record)
        except Exception as error:
            problem = f"{_NOT_STORED}: {error_diagnostic(error)}"
        else:
            if stored is not None:
                self.stored = stored
                self._owned = True
                return None
            problem = f"{_NOT_STORED}: {_CLAIMED}"
        logger.warning("Native export of task %s: %s", self._task_id, problem)
        return problem

    def _store(
        self, repo: NativeExportRepository, record: NativeExportRecord
    ) -> NativeExportRecord | None:
        if self._owned:
            return store_owned(
                repo, record, self.stored, project_id=self._project_id, task_id=self._task_id
            )
        record = next_revision(record, self.stored)
        stored = repo.update_native_export(
            project_id=self._project_id,
            task_id=self._task_id,
            native_export=record,
            expected=self.stored,
            unclaimed_at=now(),
        )
        return record if stored else None


def _with_problem(record: NativeExportRecord, problem: str) -> NativeExportRecord:
    """``record`` as reported to the caller when ``problem`` kept it from being stored."""
    reported = record.error or ""
    if problem not in reported:
        reported = safe_text(f"{problem}. {reported}".removesuffix(". "))
    return record.model_copy(
        update={"status": NativeExportStatus.FAILED, "verified": False, "error": reported}
    )


def _check_mode(mode: str) -> None:
    if mode not in get_args(ReconcileMode):
        raise ValueError(
            f"Unknown reconcile mode {mode!r}; use one of {', '.join(get_args(ReconcileMode))}"
        )


def _check_backend(backend: BaseBackend, task_result: ReconcilableTaskResult) -> None:
    """Refuse a backend other than the one ``task_result`` was exported to."""
    record = task_result.native_export
    if record is None:
        return
    if backend.name != record.backend:
        raise ValueError(
            f"Task result {task_result.task_id} was exported to backend "
            f"{record.backend!r}, not {backend.name!r}"
        )
    _check_backend_scope(backend, project_id=task_result.project_id, chip_id=record.chip_id)


def _check_backend_scope(
    backend: BaseBackend, *, project_id: str | None, chip_id: str | None
) -> None:
    """Refuse a backend configured for another project or chip.

    An exporter may take its destination from its backend's configuration rather than from
    the chip it is created for, so a mismatch would write one chip's values to another. A
    backend that names no project or chip cannot be checked.
    """
    for field, expected in (("project_id", project_id), ("chip_id", chip_id)):
        if expected is None:
            continue
        for configured in _configured(backend, field):
            if configured != expected:
                raise ValueError(
                    f"Backend {backend.name!r} is configured for {field} {configured!r}, but the "
                    f"export belongs to {expected!r}"
                )


def _configured(backend: BaseBackend, field: str) -> set[str]:
    """The values ``backend`` and its session config give ``field``, if any."""
    # The SDK declares neither, but backends keep the session config they were built from.
    config = getattr(backend, "config", None)
    values = (
        config.get(field) if isinstance(config, Mapping) else getattr(config, field, None),
        getattr(backend, field, None),
    )
    return {value for value in values if isinstance(value, str) and value}


def _may_have_written(record: NativeExportRecord) -> bool:
    """Whether an attempt may have left the recorded values in the backend."""
    return record.attempts > 0 or record.status in RECOVERABLE_NATIVE_EXPORT_STATUSES


def _plan(
    record: NativeExportRecord,
    stored: Mapping[str, Any],
    mode: ReconcileMode,
    *,
    verifiable: bool,
    allow_unverified_retry: bool,
) -> _Plan:
    """Decide which stored values to export, and settle the other published parameters."""
    stale = superseded_parameters(record, stored)
    earlier = {outcome.parameter_name: outcome for outcome in record.parameter_outcomes}
    exports: dict[str, Any] = {}
    settled: list[NativeExportParameterOutcome] = []
    superseded: dict[str, str] = {}
    for name in record.published_parameters:
        reason = stale.get(name)
        if reason == DELETED:
            settled += outcomes_of([name], NativeExportStatus.SUPERSEDED, DELETED)
            continue
        if reason is not None and mode == "recorded_if_current":
            settles = (
                not _may_have_written(record) if verifiable else not may_have_run(record, name)
            )
            if settles:
                settled += outcomes_of([name], NativeExportStatus.SUPERSEDED, reason)
                continue
        if not verifiable:
            outcome = earlier.get(name)
            status = record.status if outcome is None else outcome.status
            # Queued, or replaced since it was published, the backend may still have been given
            # just the stored version already.
            given = given_already(outcome, parameter_version(stored[name]))
            if given is not None:
                settled.append(given)
                continue
            if (
                name not in record.resync_parameters
                and reason is None
                and status == NativeExportStatus.COMPLETED
            ):
                settled += outcomes_of([name], status) if outcome is None else [outcome]
                continue
            if may_have_run(record, name) and not allow_unverified_retry:
                settled += outcomes_of([name], NativeExportStatus.UNKNOWN, UNVERIFIABLE)
                continue
        exports[name] = stored[name]
        if reason is not None and mode == "recorded_if_current":
            superseded[name] = reason
    versions = {name: parameter_version(item) for name, item in stored.items()}
    return _Plan(exports, tuple(settled), superseded, versions)


def _at_exported_versions(record: NativeExportRecord) -> NativeExportRecord:
    """``record`` at the version the backend was given of each completed parameter.

    ``latest`` replaces what the task published. This goes by parameter, written now or before:
    one that is still unsettled must not make a retry repeat the rest. Returns ``record``
    itself when it is there already.
    """
    versions = {
        outcome.parameter_name: outcome.exported_version
        for outcome in record.parameter_outcomes
        if outcome.status == NativeExportStatus.COMPLETED
        and outcome.exported_version is not None
        and not same_version(
            record.parameter_versions.get(outcome.parameter_name, {}), outcome.exported_version
        )
    }
    if not versions:
        return record
    return record.model_copy(update={"parameter_versions": record.parameter_versions | versions})


def _settled(record: NativeExportRecord, plan: _Plan) -> NativeExportRecord:
    """``record`` when no parameter is exported; itself when nothing changed."""
    status = settled_status(plan.settled)
    if status == record.status == NativeExportStatus.COMPLETED and not record.resync_parameters:
        return record
    unmapped = frozenset(record.unmapped_parameters) & {
        outcome.parameter_name
        for outcome in plan.settled
        if outcome.status == NativeExportStatus.NOT_APPLICABLE
    }
    error = None
    if status == NativeExportStatus.UNKNOWN:
        error = record.error
        if error is None or not error.startswith(UNVERIFIABLE):
            error = UNVERIFIABLE if error is None else f"{UNVERIFIABLE}. Earlier error: {error}"
    return record_result(
        record,
        NativeExportResult(
            status=status,
            outcomes=plan.settled,
            changed_files=frozenset(record.changed_files),
            unmapped=unmapped,
            error=None if error is None else safe_text(error),
        ),
    )


def _started(record: NativeExportRecord, plan: _Plan, *, verifiable: bool) -> NativeExportRecord:
    """The record stored before a write, true if the process ends during it."""
    return record.model_copy(
        update={
            # Only an exporter that can verify may pick an interrupted write up on its own.
            "status": NativeExportStatus.PENDING if verifiable else NativeExportStatus.UNKNOWN,
            "parameter_outcomes": [
                *keep_exported_versions(plan.settled, record.parameter_outcomes),
                *outcomes_of(plan.exports, NativeExportStatus.UNKNOWN, INTERRUPTED),
            ],
            "verified": False,
            "attempts": record.attempts + 1,
            "error": INTERRUPTED,
            "updated_at": now(),
        }
    )


def _not_started(record: NativeExportRecord, result: NativeExportResult) -> NativeExportRecord:
    """``record`` after an attempt that failed before it wrote.

    What earlier attempts did to each parameter still stands, so a later retry does not take
    itself for the first one.
    """
    recorded = {outcome.parameter_name for outcome in record.parameter_outcomes}
    interrupted = [
        name
        for name in record.published_parameters
        if name not in recorded and may_have_run(record, name)
    ]
    outcomes = (
        *record.parameter_outcomes,
        *outcomes_of(interrupted, NativeExportStatus.UNKNOWN, INTERRUPTED),
    )
    return record_result(
        record,
        replace(result, outcomes=outcomes, unmapped=frozenset(record.unmapped_parameters)),
    )


def _outcome(
    task_id: str, previous: NativeExportRecord, record: NativeExportRecord, *, wrote: bool
) -> ReconcileExportOutcome:
    def named(status: NativeExportStatus) -> tuple[str, ...]:
        return tuple(
            sorted(
                outcome.parameter_name
                for outcome in record.parameter_outcomes
                if outcome.status == status
            )
        )

    return ReconcileExportOutcome(
        task_id=task_id,
        qid=record.qid,
        previous_status=previous.status,
        record=record,
        exported_parameters=named(NativeExportStatus.COMPLETED),
        superseded_parameters=named(NativeExportStatus.SUPERSEDED),
        unmapped_parameters=tuple(record.unmapped_parameters),
        wrote_backend=wrote,
    )
