"""Run core plans on QDash's task execution and persistence stack.

The core (:mod:`qdash.workflow.core`) only schedules: its :class:`~qdash.workflow.core.Scheduler`
decides which ops may run together now (dependencies, parameter versions, TTLs, resources,
crosstalk) from a lightweight in-memory :class:`~qdash.workflow.core.ParamStore`. It neither
executes tasks nor stores anything.

:class:`ExecutionSession` drives it. It asks the scheduler for up to ``max_workers``
non-conflicting batches, runs each on V1's ``TaskRunner`` (``execute`` for one op,
``execute_batch`` for a fused one), and reports each outcome back to the scheduler. Every result
is therefore resolved, validated, saved, exported, and recorded exactly as a V1 run does it:
parameter resolution, ``CalibrationStateStore`` writes, task history and provenance, and native
export records all come from V1, unchanged. Calibration notes are published here, once the
scheduler accepted the result.

The scheduler's store is a cache of the calibration database: before each run, and after
each batch, the session compares every parameter's ``data_revisions`` entry with the one it
last saw and reloads any a V1 run, a manual edit, or another workflow changed or deleted. A
stored value that cannot be read, or that a write left unverified, is held invalid, and so is
everything computed from it: no op runs with them.

The session and its driver loop live here; what they build on lives beside them:

- :mod:`~qdash.workflow.execution.batch_runner`: how a batch runs on V1, on a driver thread or in
  a worker process (:mod:`~qdash.workflow.execution.dask_executor`).
- :mod:`~qdash.workflow.execution.guards`: plan checks, publication drift, and the
  cancellation-aware store and history a batch writes through.
- :mod:`~qdash.workflow.execution.freshness`: when the backend session is set up again,
  worker processes never seen to end, and writes never verified.
"""

from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from collections import deque
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Final, Protocol

from qdash.common.utils.redaction import error_diagnostic
from qdash.datamodel.step_record import ExcludedTarget, FilterRecord
from qdash.datamodel.task import CalibDataModel
from qdash.plugin_sdk import (
    BatchCapability,
    DeferredCalibrationNoteCapability,
    TaskResultProvider,
)
from qdash.plugin_sdk.qubit import resolve_qid
from qdash.repository.calibration_state import (
    CalibrationTarget,
    CalibrationWriteOptions,
    StoredParameter,
)
from qdash.workflow.backends.adapters import backend_params_updater, resolve_backend_capability
from qdash.workflow.calibtasks import backend_tasks
from qdash.workflow.core import BatchPolicy, HardwareProfile, ParamStore, Scheduler, TargetId
from qdash.workflow.core.operation import check_limit, content_key
from qdash.workflow.core.scheduler import TERMINAL, UNSUCCESSFUL, OpOutcome
from qdash.workflow.execution.batch_runner import (
    BatchProgress,
    HistoryTaskResultProvider,
    OpResult,
    StoreCalibrationDataProvider,
    batch_context,
    batch_refusal,
    before_run_gate,
    call_invocation,
    plan_invocations,
    read_snapshot,
    read_targets,
    run_on_v1,
    stored_parts,
    task_outputs,
    without_entries,
)
from qdash.workflow.execution.execution_fence import cancel_execution
from qdash.workflow.execution.freshness import (
    INTERRUPTED_WORKER_REASON,
    MAX_UNVERIFIED_TASKS_PER_KEY,
    SessionFingerprint,
    SessionFreshness,
    SessionReusePolicy,
    UnconfirmedWorkerError,
    UnverifiedWrites,
    WorkerHolds,
    recreate_session,
)
from qdash.workflow.execution.guards import (
    Cancellation,
    RemoteBatchError,
    Writes,
    batch_guards,
    publication_drift,
    validate_plan,
)
from qdash.workflow.execution.prefect_observer import BatchObserver, BatchTelemetry
from qdash.workflow.execution.record.record import ExecutionRecord
from qdash.workflow.execution.task.errors import ends_batch
from qdash.workflow.execution.task.results.native_export import (
    may_have_written,
    restore_stored,
    still_held,
    undo_export,
)
from qdash.workflow.execution.worker_pool import WorkerPool
from qdash.workflow.planning import device_from_backend

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Generator, Iterable, Mapping, Sequence
    from concurrent.futures import Executor, Future

    from qdash.datamodel.execution import ExecutionModel
    from qdash.plugin_sdk import BaseBackend, BaseTask, ParamsUpdater
    from qdash.repository.calibration_state import (
        CalibrationWriteResult,
        RevisionedCalibrationStateStore,
    )
    from qdash.workflow.core import (
        CalibrationPlan,
        CrosstalkRule,
        Device,
        GateDecision,
        Policy,
        TaskRun,
    )
    from qdash.workflow.core.operation import Batch, ParamKey
    from qdash.workflow.core.parameters import ParamValue
    from qdash.workflow.execution.dask_executor import (
        DaskBatchOutcome,
        DaskBatchRequest,
        WorkerFactory,
    )
    from qdash.workflow.execution.task.context import TaskRunContext
    from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder

__all__ = [
    "INTERRUPTED_WORKER_REASON",
    "MAX_UNVERIFIED_TASKS_PER_KEY",
    "QUARANTINE_NOTE_KEY",
    "ExecutionSession",
    "HistoryTaskResultProvider",
    "RemoteBatchError",
    "RunSummary",
    "SessionFingerprint",
    "SessionFreshness",
    "SessionOpResult",
    "SessionReusePolicy",
    "StoreCalibrationDataProvider",
    "TaskResultProvider",
    "UnconfirmedWorkerError",
    "WorkerRun",
    "batch_telemetry",
    "call_invocation",
    "plan_invocations",
    "publication_drift",
    "read_snapshot",
    "task_outputs",
    "validate_plan",
]

logger = logging.getLogger(__name__)

QUARANTINE_NOTE_KEY: Final = "quarantine"
"""Execution note key under which the quarantine events of a run are listed."""

_UNBOUND: Final = object()


# --- Sessions --------------------------------------------------------------------


@dataclass(frozen=True)
class WorkerRun:
    """Where one batch ran in a worker process, and whether it set its session up again.

    ``worker_pid`` is ``-1`` and ``worker_id`` ``None`` when the batch's outcome never came
    back from its worker; ``worker_id`` is also ``None`` for a worker outside Dask.
    """

    batch_id: str
    op_ids: tuple[str, ...]
    worker_pid: int
    session_recreated: bool
    worker_id: str | None = None


class RemoteBatchExecutor(Protocol):
    """Runs batches in worker processes (see :class:`~qdash.workflow.execution.dask_executor.\
DaskBatchExecutor`): each measures there with a backend session of its own."""

    @property
    def worker_factory(self) -> WorkerFactory: ...

    def fence_path(self) -> str: ...

    def submit(self, request: DaskBatchRequest) -> Any:
        """Send ``request`` to a worker process, returning what :meth:`outcome` follows.
        One that could not be sent raises, its fence revoked and released."""
        ...

    def outcome(self, request: DaskBatchRequest, future: Any) -> DaskBatchOutcome:
        """The outcome of ``request`` once its batch completed, whatever became of its
        worker (see :meth:`~qdash.workflow.execution.dask_executor.DaskBatchExecutor.outcome`);
        its fence is released."""
        ...

    def revoke(self, fence_path: str) -> bool:
        """Keep the batch of ``fence_path`` from starting (``True``), or cancel it."""
        ...

    def release(self, fence_path: str) -> None:
        """Close the fence of a batch whose outcome needs no more watching."""
        ...


@dataclass(frozen=True)
class SessionOpResult:
    """How one planned call ended on one target: the op's final ``status`` (a scheduler op
    status), the ``task_id`` of its V1 task result (``""``: none was recorded), the
    ``output`` parameters V1 recorded for it (only for an op that succeeded), and why it did
    not succeed (``error``)."""

    op_id: str
    step_id: str
    call_id: str
    task_name: str
    site: str
    status: str
    task_id: str = ""
    output: Mapping[str, Any] = field(default_factory=dict)
    error: str = ""


_NAMED_OPS: Final = 10
"""How many unfinished ops an error names; the ``runtime`` note lists them all."""


@dataclass(frozen=True)
class RunSummary:
    """What one :meth:`ExecutionSession.run` did. ``worker_runs`` lists, for a session
    with a ``batch_executor``, the worker process of each batch; ``op_results`` how each op
    of the plan ended, in plan order. ``excluded_ops`` are the ops a filter left out, with its
    decision: they are ``skipped``, but no failure (an op skipped after a failure is in
    ``failed_ops``). ``filter_results`` is what each filter decided, by step key.
    ``unfinished_ops`` are the ops that never ended, as something held them until nothing
    was left to run; ``errors`` says what."""

    status_counts: Mapping[str, int]
    failed_ops: tuple[str, ...]
    errors: Mapping[str, str]
    quarantined_resources: tuple[str, ...]
    batches_executed: int
    peak_concurrency: int
    sessions_recreated: int
    worker_runs: tuple[WorkerRun, ...] = ()
    op_results: tuple[SessionOpResult, ...] = ()
    peak_active: int = 0
    """The most batches that executed at the same moment."""
    task_runs: int = 0
    """The batches run as a Prefect task run of their own (none outside a flow run)."""
    excluded_ops: Mapping[str, GateDecision] = field(default_factory=dict)
    filter_results: Mapping[str, FilterRecord] = field(default_factory=dict)
    unfinished_ops: tuple[str, ...] = ()

    @property
    def finished(self) -> bool:
        """Whether the run left nothing open: every op ended, however it ended, and every
        filter decided on every qubit. Nothing may go on from a run that did not finish."""
        return not self.unfinished_ops and not self.undecided_filters

    def left_open(self) -> str:
        """What a run that is not :attr:`finished` left: each op with what held it, the first
        ones in plan order, and each filter with the qubits it never decided on."""
        parts = []
        if self.unfinished_ops:
            shown = self.unfinished_ops[:_NAMED_OPS]
            named = [f"{op_id} ({self.errors[op_id]})" for op_id in shown]
            if len(self.unfinished_ops) > len(shown):
                named.append(f"and {len(self.unfinished_ops) - len(shown)} more")
            parts.append(f"{len(self.unfinished_ops)} unfinished: {', '.join(named)}")
        parts += [
            f"filter {key!r} left qubits {qids} undecided"
            for key, qids in self.undecided_filters.items()
        ]
        return "; ".join(parts)

    @property
    def undecided_filters(self) -> dict[str, list[str]]:
        """The qubits each filter never decided on, by step key; only filters with some."""
        return {
            key: list(decided.pending_qids)
            for key, decided in self.filter_results.items()
            if decided.pending_qids
        }

    @property
    def worker_ids(self) -> tuple[str, ...]:
        """The Dask workers that ran this run's batches, each once, in the order first seen."""
        return tuple(
            dict.fromkeys(r.worker_id for r in self.worker_runs if r.worker_id is not None)
        )

    @property
    def worker_pids(self) -> tuple[int, ...]:
        """The worker processes that ran this run's batches, each once, in the order first
        seen (a batch whose outcome was lost has none)."""
        return tuple(dict.fromkeys(r.worker_pid for r in self.worker_runs if r.worker_pid >= 0))

    def runtime_note(self) -> dict[str, Any]:
        """A compact, JSON-compatible account of how the run executed, for its Execution."""
        return {
            "batches_executed": self.batches_executed,
            "peak_concurrency": self.peak_concurrency,
            "peak_active": self.peak_active,
            "sessions_recreated": self.sessions_recreated,
            "worker_pids": list(self.worker_pids),
            "worker_ids": list(self.worker_ids),
            "task_runs": self.task_runs,
            "status_counts": dict(self.status_counts),
            "excluded_ops": len(self.excluded_ops),
            "quarantined_resources": list(self.quarantined_resources),
            **({"unfinished_ops": list(self.unfinished_ops)} if self.unfinished_ops else {}),
        }

    @property
    def ok(self) -> bool:
        """Whether the run :attr:`finished` and every op no filter excluded succeeded."""
        others = sum(n for status, n in self.status_counts.items() if status != "succeeded")
        return self.finished and not self.failed_ops and others == len(self.excluded_ops)


class ExecutionSession:
    """Runs core plans on one backend with the task runner, keeping scheduling state across
    executions.

    The scheduler's store, quarantine (released only by :meth:`release_quarantine`), and
    clock carry over from one :meth:`run` to the next, and the session belongs to one
    project: ``project_id``, else the project of its first execution (``None``: unscoped,
    which may only measure). Up to ``max_workers`` non-conflicting batches run at once, on
    ``executor`` or worker threads; the backend must then be safe to use from several
    threads. With one worker, batches run inline. With a ``batch_executor``, each batch
    runs in a worker process of its own instead, with a backend session of that process
    (see :mod:`qdash.workflow.execution.dask_executor`); ``backend`` then serves only to plan.

    Memory stays bounded on long sessions: the store keeps only the current value of each
    key, and each run's event log ``10_000`` events.
    """

    def __init__(
        self,
        backend: BaseBackend,
        *,
        state_store: RevisionedCalibrationStateStore,
        history: TaskHistoryRecorder,
        username: str,
        chip_id: str,
        calib_dir: str,
        project_id: str | object | None = _UNBOUND,
        qid_to_mux: Mapping[str, int] | None = None,
        couplings: Iterable[tuple[str, str]] = (),
        device: Device | None = None,
        task_registry: Mapping[str, type[BaseTask]] | None = None,
        task_result_provider: TaskResultProvider | None = None,
        profile: HardwareProfile | None = None,
        policy: Policy | None = None,
        crosstalk: CrosstalkRule | None = None,
        max_workers: int = 1,
        executor: Executor | None = None,
        session_reuse: SessionReusePolicy = "none",
        hardware_sync_params: Sequence[str] = ("control_frequency", "readout_frequency"),
        recreate: Callable[[BaseBackend, SessionFingerprint], None] = recreate_session,
        clock: Callable[[], float] = time.monotonic,
        batch_executor: RemoteBatchExecutor | None = None,
    ) -> None:
        self.backend = backend
        self.state_store = state_store
        self.history = history
        self.username = username
        self.chip_id = chip_id
        self.calib_dir = calib_dir
        self._bound = project_id is not _UNBOUND
        self._project = project_id if isinstance(project_id, str) else None
        self.task_registry = (
            dict(task_registry) if task_registry is not None else dict(backend_tasks(backend.name))
        )
        self.task_result_provider = task_result_provider
        # What the caller gave, from which a replaced backend's device and profile follow.
        self._explicit_device = device
        self._requested_profile = profile
        self._qid_to_mux = dict(qid_to_mux or {})
        self._couplings = tuple(couplings)
        self.device = self._device_of(backend)
        self.profile = self._profile_of(backend)
        self.policy: Policy = policy or BatchPolicy()
        self.crosstalk = crosstalk
        self.max_workers = max_workers
        self.executor = executor
        if batch_executor is not None and recreate is not recreate_session:
            # Worker processes set their own sessions up: a callback here would never run.
            raise ValueError(
                "a recreate callback cannot run with a batch_executor: worker processes set "
                "their backend sessions up again themselves"
            )
        self.freshness = SessionFreshness(session_reuse, tuple(hardware_sync_params))
        self.recreate = recreate
        self.batch_executor = batch_executor
        self.session_id = uuid.uuid4().hex
        """Tells this session's batches apart from another session's in a worker process."""
        self.store = ParamStore()
        self.last_revisions: dict[ParamKey, tuple[bool, int]] = {}
        """Each parameter's ``(present, data_revisions entry)`` as last read."""
        self.unverified_writes = UnverifiedWrites()
        """Per parameter, the writes that did not succeed, or whose outcome was lost, and
        may land all the same: whatever of theirs a read finds is held invalid."""
        self.revoked_notes: dict[str, list[Mapping[str, Any]]] = {}
        """Per target, the calibration note entries of ops whose inputs were revoked, never
        published."""
        self.quarantined: set[str] = set()
        self.scheduler: Scheduler | None = None
        self.last_task_ids: dict[str, str] = {}
        """Per target, the task ID of its last recorded task result, failed or not: the
        upstream of its next task result in the history (as V1's runner chains them). It
        says nothing about which calibration values were published."""
        self._tracked: set[str] = set()
        self.holds = WorkerHolds()
        """The worker processes never seen to end (their outcome could not be followed):
        each may still measure or write, so the session refuses to run until it is seen to
        end or an operator confirmed it ended (see :meth:`confirm_worker_finished`)."""
        self._unfinished = 0
        """Workers of an interrupted run still finishing: until they all have, the backend
        keeps that run's data provider and the session refuses to run."""
        self._unfinished_lock = self.holds.lock
        self._clock = clock
        self._clock0 = clock()

    @property
    def project_id(self) -> str | None:
        return self._project

    def _device_of(self, backend: BaseBackend) -> Device:
        """The device given to the session, else the one ``backend``'s wiring describes."""
        return self._explicit_device or device_from_backend(
            backend, self._qid_to_mux, couplings=self._couplings, chip_id=self.chip_id
        )

    def _profile_of(self, backend: BaseBackend) -> HardwareProfile:
        """The profile of ``backend``'s batches: as large as its BatchCapability allows (each
        op held to its own task's and kind's bound), and without one every op alone. A profile
        given to the session may bound them further, never beyond what the backend measures."""
        capability = backend.get_capability(BatchCapability)
        profile = self._requested_profile or HardwareProfile.from_capability(capability)
        return profile.bounded_by(capability)

    def now(self) -> float:
        return self._clock() - self._clock0

    def release_quarantine(self, resource: str) -> None:
        """Operator action: the device behind ``resource`` was checked and may be used."""
        self.quarantined.discard(resource)

    @contextmanager
    def admitting(self, request: DaskBatchRequest) -> Generator[bool]:
        """Whether ``request`` may be sent to a worker process: ``False`` once a worker
        process was never seen to end. No such worker is recorded until the block ends,
        so a batch decided on and sent within it was sent before any was."""
        with self.holds.unless_held() as admitted:
            if not admitted:
                logger.warning(
                    "Batch %s withheld: a worker was never seen to end", request.batch_id
                )
            yield admitted

    def has_unconfirmed_workers(self) -> bool:
        """Whether a worker process was never seen to end: nothing more may start, in this
        run or the next, until it was confirmed ended."""
        return bool(self.holds)

    def unconfirmed_batches(self) -> tuple[str, ...]:
        """The batches whose worker process was never seen to end, sorted."""
        return self.holds.batches()

    def unconfirmed_worker_details(self) -> dict[str, tuple[str | None, str]]:
        """Each batch whose worker process was never seen to end, with its fence path
        (``None``: unknown) and why it is held."""
        return self.holds.details()

    def confirm_worker_finished(self, batch_id: str, *, missing_ok: bool = False) -> None:
        """Operator action: the worker process of ``batch_id`` was checked (its fence is no
        longer held, or its process is gone) and has ended, so the session may run again
        once no other worker is held.

        Raises:
            KeyError: No worker of ``batch_id`` is held and not ``missing_ok``, so nothing
                was confirmed (a typo must not look like a release).
        """
        self.holds.release(batch_id, missing_ok=missing_ok)

    def sync(self, project_id: str, targets: Iterable[str], names: Iterable[str] = ()) -> None:
        """Bring the scheduler's store in line with the database for ``targets`` (only
        ``names``, when given).

        A parameter whose presence or revision differs from the one last seen (a legacy
        revision-0 one included) is committed again with its stored value and revision, or
        as missing. What the scheduler computed from the old value stays valid; an op bound to
        it that has not started measuring is bound again.
        """
        self.sync_sites(project_id, dict.fromkeys(targets, frozenset(names) or None))

    def sync_sites(self, project_id: str, wanted: Mapping[str, frozenset[str] | None]) -> None:
        """:meth:`sync` each site of ``wanted`` for its names (every name for None)."""
        found = read_targets(self.state_store, project_id, self.chip_id, wanted)
        known_by_site: dict[str, set[str]] = {}
        for site, name in (*self.last_revisions, *self.unverified_writes):
            known_by_site.setdefault(site, set()).add(name)
        for site in sorted(found):
            data, revisions = found[site]
            known = known_by_site.get(site, set())
            site_names = wanted[site]
            if site_names is not None:
                known &= site_names
            for name in sorted({*data, *known}):
                key = (site, name)
                state = (name in data, revisions.get(name, 0))
                by = self.unverified_by(key, data.get(name), state)
                if by is not None:
                    # Held invalid until the database moves past it.
                    self.hold_unverified(key, data[name], state[1], by=by)
                    continue
                if self.last_revisions.get(key) == state:
                    continue
                value, _, _ = stored_parts(data.get(name))
                self._commit_stored(key, value)
                self.last_revisions[key] = state
            self._tracked.add(site)

    def _restore_when_finished(
        self,
        abandoned: Sequence[Future[Any]],
        settle: Callable[[Future[Any]], None],
        restore: Callable[[], None],
    ) -> None:
        """``settle`` each abandoned worker once it finished, then run ``restore`` after the
        last one. Until then the session refuses to run (see :meth:`run`)."""
        with self._unfinished_lock:
            pending = [future for future in abandoned if not future.done()]
            for future in abandoned:
                if future not in pending:
                    settle(future)
            if not pending:
                restore()
                return
            self._unfinished = len(pending)

        def finished(future: Future[Any]) -> None:
            # Under the lock: settlements never overlap, and no run starts before the
            # provider is restored.
            with self._unfinished_lock:
                settle(future)
                self._unfinished -= 1
                if not self._unfinished:
                    restore()

        for future in pending:
            future.add_done_callback(finished)

    def _commit_stored(self, key: ParamKey, value: Any) -> None:
        """Hold what the database stores for ``key`` (``None``: nothing), as learned now; a
        value the scheduler cannot hold makes the key invalid. Only a value makes an invalid
        key valid again: one that was removed leaves it invalid."""
        current = self.store.current(key)
        if value is None and (current is None or current.invalidated_by is not None):
            return
        try:
            self.store.commit(key, value, at=self.now())
        except (TypeError, ValueError) as err:
            # A legacy value (a bool, NaN): a key never seen before must not pass for one
            # without a stored value.
            logger.warning("Not loading %s from the database: %s", key, err)
            self.store.invalidate(key, by="unreadable database value", create_if_missing=True)

    def suspect(self, keys: Mapping[ParamKey, str | None], *, by: str) -> None:
        """Note that an unacknowledged write that did not succeed may have reached ``keys``
        (each with the task ID its value carries).

        A value carrying one of those task IDs is held invalid whenever it lands; one
        carrying another task ID is someone else's. For a write with no task ID, the next
        read holds whatever revision landed since as invalid."""
        self.unverified_writes.suspect(keys, by=by)

    def unverified_by(self, key: ParamKey, item: Any, state: tuple[bool, int]) -> str | None:
        """Which write that did not succeed may have left ``item``, found for ``key`` in
        ``state``, in the database, or ``None``; that write is then forgotten."""
        lost = self.unverified_writes.lost_landed(key, state)
        if lost is not None:
            # A write of a batch whose outcome was lost landed: never verified.
            return lost
        # A value from a write that did not succeed, known by its task ID; else, for a write
        # whose value carried none, whatever landed since.
        by = self.unverified_writes.take(key, item)
        return by if state[0] and self.last_revisions.get(key) != state else None

    def note_own_write(self, key: ParamKey, revision: int) -> None:
        """The value of ``key`` at ``revision`` is accounted for: no later read takes it for
        new, nor for a lost write, which may still land after it."""
        self.last_revisions[key] = (True, revision)
        self.unverified_writes.wrote(key, (True, revision))

    def hold_unverified(self, key: ParamKey, item: Any, revision: int, *, by: str) -> None:
        """Hold what a write that did not succeed stored for ``key`` at ``revision``, as
        invalid: a reader never takes it for verified, and a later read of the same
        revision never turns it valid again. A new revision is read as any other."""
        value, _, _ = stored_parts(item)
        self._commit_stored(key, value)
        self.store.invalidate(key, by=by, create_if_missing=True)
        self.note_own_write(key, revision)

    def _check(
        self,
        plan: CalibrationPlan,
        execution_record: ExecutionRecord,
        max_concurrency: int | None,
        step_caps: Mapping[str, int] | None = None,
    ) -> None:
        check_limit("max_concurrency", max_concurrency)
        for step_id, cap in (step_caps or {}).items():
            check_limit(f"step {step_id!r} cap", cap)
        validate_plan(plan, self.task_registry)
        if execution_record.chip_id != self.chip_id:
            raise ValueError(
                f"execution {execution_record.execution_id} is on chip "
                f"{execution_record.chip_id!r}, the session on {self.chip_id!r}"
            )
        project_id = execution_record.project_id
        if self._bound and project_id != self._project:
            raise ValueError(
                f"execution {execution_record.execution_id} is in project {project_id!r}, "
                f"the session in {self._project!r}: its store holds that project's calibration"
            )
        if project_id is None:
            publishing = [op.op_id for op in plan.ops if op.update_params and op.writes]
            if publishing:
                raise ValueError(
                    f"execution {execution_record.execution_id} has no project, so its "
                    f"calibration cannot be written; ops {publishing} would publish (call "
                    "them with update_params=False to measure only)"
                )

    def ensure_idle(self) -> None:
        """Refuse to go on while workers of an interrupted run may still be measuring:
        nothing may run on the hardware, nor set it up, until they finished.

        Raises:
            RuntimeError: Abandoned workers are still finishing.
            UnconfirmedWorkerError: A worker process was never seen to end (see
                :attr:`unconfirmed_workers`); it names each batch and its fence path.
        """
        with self._unfinished_lock:
            if self._unfinished:
                raise RuntimeError("abandoned workers from an interrupted run are still finishing")
            if self.holds:
                raise UnconfirmedWorkerError(self.holds.details())

    def replace_backend(self, backend: BaseBackend) -> None:
        """Run the next batches on ``backend``: its wiring gives the device, its
        BatchCapability the batch bounds, and its session is set up before the first one.

        What the runs so far left (the calibration store, task history, quarantine) stays.
        The caller closes the old backend's session.
        """
        # Both are read before anything changes: a backend whose wiring cannot be read leaves
        # the session as it was.
        device, profile = self._device_of(backend), self._profile_of(backend)
        self.backend, self.device, self.profile = backend, device, profile
        self.invalidate_hardware_session()

    def invalidate_hardware_session(self) -> None:
        """Make the next batch recreate the backend's session: the hardware was set up
        outside the session (a ConfigureAll, a hardware-mode step), so its configuration
        is no longer the one the session holds."""
        self.freshness.invalidate()

    def run(
        self,
        plan: CalibrationPlan,
        *,
        execution_record: ExecutionRecord,
        max_concurrency: int | None = None,
        plan_digest: str | None = None,
        step_caps: Mapping[str, int] | None = None,
        prior_outcomes: Mapping[str, OpOutcome] | None = None,
        failed_inputs: Collection[ParamKey] = (),
    ) -> RunSummary:
        """Run ``plan`` and persist it on ``execution_record`` through V1's task runner.

        The execution's lifecycle (``start``, ``complete``, ``fail``) stays with the caller.
        ``max_concurrency`` caps how many ops run at once, over every batch and worker;
        ``step_caps`` how many ops of each step it names run at once (a step's
        ``max_parallel_ops``), while the step shares the plan with the others. Each
        op's task result records the planned call it ran (its step, call, and
        ``plan_digest``, the version of the plan it belongs to), as V1's step runner does.
        ``prior_outcomes`` are how the ops of earlier plans that ``plan``'s filters read ended
        (see ``CalibrationPlan.external_reads``), and ``failed_inputs`` the parameters those
        plans should have written but did not, whose readers are skipped. A plan may have no
        op to run, only filters to decide.

        Raises:
            ValueError: The plan cannot run (see :func:`validate_plan`), or the execution is
                on another chip or in another project than the session, or has no project
                and the plan publishes calibration, or ``max_concurrency`` or a step cap is
                not ``None`` or an int of at least 1. Nothing reaches the hardware then.
            RuntimeError: Workers of an interrupted run are still finishing (see
                :meth:`ensure_idle`).
        """
        self.ensure_idle()
        self._check(plan, execution_record, max_concurrency, step_caps)
        project_id = execution_record.project_id
        self._bound, self._project = True, project_id
        targets = {site for op in plan.ops for site in (*op.qubits, *op.sites)}
        if project_id is not None:
            self.sync(project_id, self._tracked | targets)
        profile, workers = self.profile, self.max_workers
        if max_concurrency is not None:
            batch_size = min(profile.max_batch_size, max_concurrency)
            profile = replace(profile, max_batch_size=batch_size)
            workers = min(workers, max_concurrency)
        scheduler = Scheduler(
            self.device,
            profile,
            store=self.store,
            crosstalk=self.crosstalk,
            max_events=10_000,
            # One backend session serves the whole chip in one mode at a time.
            serial_modes=True,
            max_in_flight_ops=max_concurrency,
            step_caps=step_caps,
        )
        scheduler.tracker.quarantined.update(self.quarantined)
        self.scheduler = scheduler
        backend = self.backend
        previous = backend._calibration_data_provider
        provider = StoreCalibrationDataProvider(
            self.state_store, project_id, self.chip_id, self.task_result_provider
        )
        driver = _Driver(
            self, scheduler, execution_record, sorted(targets), provider, workers, plan_digest
        )

        def restore() -> None:
            if previous is not None:
                backend.bind_calibration_data_provider(previous)
            else:
                backend._calibration_data_provider = None

        backend.bind_calibration_data_provider(provider)
        try:
            scheduler.submit(
                plan.ops,
                self.now(),
                gates=plan.gates,
                prior_outcomes=prior_outcomes,
                failed_inputs=failed_inputs,
            )
            driver.drive()
        finally:
            self.quarantined = set(scheduler.tracker.quarantined)
            excluded = scheduler.excluded_ops
            for op_id in scheduler.drain_unsuccessful():
                if op_id not in excluded:
                    driver.errors.setdefault(op_id, scheduler.failure_reason(op_id))
            unfinished = tuple(
                op.op_id
                for op in scheduler.ops()
                if not op.is_barrier and scheduler.status(op.op_id) not in TERMINAL
            )
            for op_id in unfinished:
                driver.errors.setdefault(op_id, scheduler.unfinished_reason(op_id))
            # Before anything settles: a batch left running in a worker process is held
            # until it is seen to end, so a run leaving now never leaves it unguarded.
            driver.hold_interrupted_workers()
            self._restore_when_finished(driver.abandoned, driver.settle, restore)
        return driver.summary(plan, unfinished)


# --- One run ---------------------------------------------------------------------


@dataclass
class _Job:
    """One admitted batch: run on a V1 task context of its own in this process, or sent to
    a worker process (which builds its own; ``context`` is then ``None``)."""

    batch: Batch
    task_cls: type[BaseTask]
    context: TaskRunContext | None
    record: ExecutionRecord
    writes: Writes
    latest_start: float | None = None
    """It must not start measuring at or after this time: a bound input would expire
    before its acquisition ends (see ``Scheduler.batch_latest_start``)."""
    expected: tuple[tuple[ParamKey, tuple[bool, int]], ...] = ()
    """The database states of what it was bound to, upstream values and absent keys
    included."""
    expected_hw: tuple[tuple[ParamKey, tuple[bool, int]], ...] = ()
    """The database states of the session's hardware settings it was started with."""
    progress: BatchProgress = field(default_factory=BatchProgress)
    """Set by V1, through the job's ``before_run`` gate, right before it measures."""
    prior: dict[str, dict[str, Any] | None] = field(default_factory=dict)
    """Per target, what the run's execution record held for it before the batch ran
    (``None``: nothing): an op that does not succeed leaves it so, whatever V1 merged
    into the record, planned outputs or not."""
    fence_path: str | None = None
    """For a batch run in a worker process: the fence it claims before it measures."""
    request: DaskBatchRequest | None = None
    """For a batch run in a worker process: what it is sent, built when it starts."""
    remote_calib: CalibDataModel | None = None
    """For a batch run in a worker process: the calibration data it collected there."""
    lost: bool = False
    """For a batch run in a worker process: its outcome never came back."""
    write_baseline: dict[ParamKey, tuple[bool, int]] = field(default_factory=dict)
    """For a batch run in a worker process: the database states of what it was planned to
    write, when it was sent."""
    session_recreated: bool = False
    """For a batch run in this process: whether the backend session was set up again for
    it."""


@dataclass(frozen=True)
class _Prior:
    """The record of a parameter before a batch wrote it, and what it was computed from."""

    record: ParamValue
    ancestry: Mapping[ParamKey, int]

    def recommit(self, store: ParamStore, key: ParamKey) -> None:
        """Make it current again, no longer usable than it was."""
        since, until = self.record.valid_from, self.record.expires_at
        store.commit(
            key,
            self.record.value,
            at=since,
            ttl_s=None if until is None else until - since,
            dependency_versions=self.ancestry,
        )


@dataclass
class _Retraction:
    """What became of each value a revoked op published, by parameter."""

    restored: dict[str, Any] = field(default_factory=dict)
    """Taken back, and what was there before can be used: the backend's files get it back."""
    cleared: dict[str, Any] = field(default_factory=dict)
    """Taken back, and what was there before cannot be used either: the files lose it too."""
    superseded: dict[str, Any] = field(default_factory=dict)
    """Left alone: a newer write replaced it."""
    failed: dict[str, Any] = field(default_factory=dict)
    """May still be stored."""

    @property
    def kept(self) -> dict[str, Any]:
        return {**self.superseded, **self.failed}


@dataclass
class _Done:
    job: _Job
    results: Mapping[str, OpResult] = field(default_factory=dict)
    """Each target's result: V1's in this process, as its worker sent it back otherwise."""
    error: Exception | None = None
    expired: bool = False
    stale: bool = False
    hw_stale: bool = False
    started_hardware: bool = False
    withheld: bool = False
    """Never sent: a worker process was never seen to end meanwhile (see
    :meth:`ExecutionSession.has_unconfirmed_workers`)."""
    outputs: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)
    """Each target's task ID and output parameters, as V1 recorded its task result."""
    cancelled: bool = False
    """Never started: the run was interrupted first."""
    worker_id: str | None = None
    """The Dask worker that ran it, or the driver thread that ran it in this process."""
    worker_pid: int | None = None
    """The process that ran it (``None``: unknown, its outcome never came back)."""
    session_recreated: bool = False


def batch_telemetry(done: _Done) -> BatchTelemetry:
    """How a finished batch ended, for its Prefect task run (see
    :mod:`qdash.workflow.execution.prefect_observer`)."""
    where = {
        "worker_id": done.worker_id,
        "worker_pid": done.worker_pid,
        "session_recreated": done.session_recreated,
    }
    # Refused before the hardware, however its V1 run ended: an interrupt cancelled it, or an
    # input would have expired (its ops are admitted again).
    if done.cancelled and not done.started_hardware:
        return BatchTelemetry("cancelled", message="not started: the run was interrupted", **where)
    if done.expired and not done.started_hardware:
        return BatchTelemetry(
            "not_run", message="not run: an input would expire before measurement", **where
        )
    if done.error is not None:
        return BatchTelemetry(
            "failed", message=f"{type(done.error).__name__}: {done.error}", **where
        )
    if not done.results:
        reasons = [
            reason
            for flag, reason in (
                (done.stale, "its inputs changed"),
                (done.hw_stale, "a hardware setting changed"),
                (done.expired, "an input would expire before measurement"),
                (done.withheld, "a worker process was never seen to end"),
            )
            if flag
        ]
        return BatchTelemetry(
            "not_run", message=f"not run: {'; '.join(reasons) or 'nothing measured'}", **where
        )
    failed = sorted(site for site, result in done.results.items() if not result.success)
    if not failed:
        return BatchTelemetry("succeeded", message=f"{len(done.results)} succeeded", **where)
    if len(failed) == len(done.results):
        return BatchTelemetry("failed", message=f"every op failed: {failed}", **where)
    return BatchTelemetry(
        "partial", message=f"{len(done.results) - len(failed)} succeeded, failed: {failed}", **where
    )


@dataclass(frozen=True)
class _Sent:
    """A batch sent to a worker process, with the future its executor follows it by: kept
    apart from "not sent", as an executor's future may be any value, ``None`` included."""

    future: Any


class _Driver:
    """One run: dispatch, execute on V1, report back, until nothing more can run."""

    def __init__(
        self,
        session: ExecutionSession,
        scheduler: Scheduler,
        record: ExecutionRecord,
        targets: Sequence[str],
        provider: StoreCalibrationDataProvider,
        workers: int,
        plan_digest: str | None = None,
    ) -> None:
        self.session = session
        self.scheduler = scheduler
        self.record = record
        self.plan_digest = plan_digest
        self.task_ids: dict[str, str] = {}
        """The task ID of each op's V1 task result, once it ran."""
        self.outputs: dict[str, dict[str, Any]] = {}
        """The output parameters of each op that succeeded."""
        self.targets = tuple(targets)
        self.provider = provider
        sync = session.freshness.hardware_sync_params
        self.hw_sync_keys = tuple((site, name) for site in self.targets for name in sync)
        """The hardware settings of every target, which configure the backend session."""
        # A batch in a worker process is followed on a thread of its own, even alone: an
        # interrupt of the driver must leave it tracked until it finished there.
        self.pool: WorkerPool[_Done] = WorkerPool(
            workers, session.executor, threaded=session.batch_executor is not None
        )
        # Made on the driver's thread: a run inside a Prefect flow run shows each batch as
        # a task run of its own.
        self.observer = BatchObserver()
        self.admitted: deque[_Job] = deque()
        self.running: dict[Future[_Done], _Job] = {}
        self.cancellation = Cancellation()
        self.abandoned: list[Future[_Done]] = []
        self.unsettled: dict[Future[_Done], _Job] = {}
        self.errors: dict[str, str] = {}
        self.batches = 0
        self.peak = 0
        self.recreated = 0
        self.remote = session.batch_executor
        self.worker_runs: list[WorkerRun] = []
        self.late_writes: dict[Future[_Done], _Job] = {}
        """Batches abandoned while they measured in a worker process: once each finished
        there, whatever its writes stored is held unverified (see :meth:`settle`)."""
        self.left_running: dict[Future[_Done], _Job] = {}
        """Batches sent to a worker process and not revoked when the run was interrupted:
        each one not yet followed to its end is held unconfirmed as the run leaves."""

    def drive(self) -> None:
        try:
            self._loop()
        except BaseException as err:
            # Interrupted or broken. First stop every worker that has not started writing;
            # then end what was still measuring, whose device state is unknown. A finished
            # job is settled now, and one still writing once it finished (see settle).
            with self.cancellation.lock:
                self.cancellation.event.set()
                revoked = self._revoke_unstarted()
                self.unsettled = {
                    future: job
                    for future, job in self.running.items()
                    if future not in revoked and (future.done() or job.writes.persisting)
                }
            self.session.freshness.spoil()
            measuring = [
                job
                for f, job in self.running.items()
                if f not in self.unsettled and f not in revoked
            ]
            if measuring:
                self._abandon(measuring, err)
                if self.remote is not None:
                    self.late_writes = {
                        future: job for future, job in self.running.items() if job in measuring
                    }
            for job in revoked.values():
                # Its worker never started it, and never will: its ops are not running.
                self.scheduler.cancel(job.batch.batch_id, self.session.now())
            for future in [future for future in self.unsettled if future.done()]:
                self.settle(future)
            self.left_running = {
                future: job for future, job in self.running.items() if future not in revoked
            }
            self.abandoned = list(self.running)
            self.running.clear()
            # Release the batches admitted but never started.
            now = self.session.now()
            while self.admitted:
                self.scheduler.cancel(self.admitted.popleft().batch.batch_id, now)
            self.pool.shutdown(wait=False)
            raise
        self.pool.shutdown()

    def hold_interrupted_workers(self) -> None:
        """Hold as unconfirmed every batch the interrupted run left running in a worker
        process, with its fence: nothing has yet seen that worker end, and it may still
        measure. Its own outcome lifts the hold once it comes back (see :meth:`settle`)."""
        for future, job in self.left_running.items():
            if job.fence_path is not None and not future.done():
                self.session.holds.hold_interrupted(job.batch.batch_id, job.fence_path)

    def _revoke_unstarted(self) -> dict[Future[_Done], _Job]:
        """The batches sent to worker processes that none started yet, each now kept from
        ever starting: claiming its fence here makes its worker refuse it. One that started
        is cancelled instead: it measures nothing more, and writes only what it already
        began writing.

        A batch whose revocation fails is cancelled through its fence directly and followed
        as one still measuring: whether it started is unknown, and the other batches are
        revoked all the same."""
        remote = self.remote
        if remote is None:
            return {}
        revoked: dict[Future[_Done], _Job] = {}
        for future, job in self.running.items():
            if future.done() or job.fence_path is None:
                continue
            try:
                kept = remote.revoke(job.fence_path)
            except Exception:
                logger.exception("Batch %s was not revoked", job.batch.batch_id)
                try:
                    cancel_execution(job.fence_path)
                except Exception:
                    logger.exception("Batch %s was not cancelled", job.batch.batch_id)
                continue
            if kept:
                revoked[future] = job
        return revoked

    def settle(self, future: Future[_Done]) -> None:
        """Report a job of an interrupted run that finished: one that raised is abandoned,
        so neither its V1 runs nor its ops are left running."""
        late = self.late_writes.pop(future, None)
        if late is not None:
            self._hold_late_writes(late, future)
            return
        job = self.unsettled.pop(future, None)
        if job is None:
            return
        try:
            try:
                done = future.result()
            except BaseException as err:
                self._abandon([job], err)
            else:
                self._complete(done)
                if done.error is not None:
                    self._fail_running(job, done.error)
            self.session.quarantined |= self.scheduler.tracker.quarantined
        except Exception:
            logger.exception("The interrupted batch %s was not settled", job.batch.batch_id)

    def _unsent(self, job: _Job) -> None:
        """Release a batch that started but could not be handed to a worker: it never
        runs, its ops are ready again, and its fence, if it has one, is closed."""
        remote, fence_path = self.remote, job.fence_path
        try:
            if remote is not None and fence_path is not None:
                try:
                    remote.revoke(fence_path)
                except Exception:
                    # Never sent, so it cannot start: the error that stopped it is the one
                    # raised, and its fence is closed all the same.
                    logger.exception("Batch %s was not revoked", job.batch.batch_id)
                finally:
                    remote.release(fence_path)
        finally:
            self.scheduler.cancel(job.batch.batch_id, self.session.now())

    def _hold_late_writes(self, job: _Job, future: Future[_Done]) -> None:
        """Hold what a batch abandoned while it measured in a worker process stored, now
        that it finished there (its ops already ended ambiguous): its outcome tells which
        writes landed; a lost one, every write it was planned to make."""
        try:
            future.result()
        except BaseException as err:
            # Its outcome is unknown: every write it was planned to make may have landed,
            # and its worker may still run.
            logger.exception("Batch %s ended without an outcome", job.batch.batch_id)
            job.lost = True
            self.session.holds.hold(
                job.batch.batch_id, f"{type(err).__name__}: {err}", job.fence_path
            )
        else:
            # Its outcome came back, lost or not, only once its worker no longer ran it
            # (see RemoteBatchExecutor.outcome): that worker was seen to end. A lost track
            # of it instead holds it under its own reason (see _execute_remote), which
            # this lifts never: only the interruption hold is lifted.
            self.session.holds.seen_to_end(job.batch.batch_id)
        for op in job.batch.ops:
            try:
                self._hold_unverified(job, op)
            except Exception:
                logger.exception("The writes of %s were not held", op.op_id)

    def _loop(self) -> None:
        scheduler, session = self.scheduler, self.session
        while True:
            if session.has_unconfirmed_workers():
                # A worker may still drive the hardware: start nothing more, not even a
                # session set up again; only what was sent already is followed to its end.
                if self._withhold():
                    return
                self._settle_completed()
                continue
            free = self.pool.free - len(self.admitted)
            if free > 0:
                for batch in scheduler.dispatch(session.policy, session.now(), max_batches=free):
                    self.admitted.append(self._job(batch))
            withdrew = False
            while self.admitted:
                if session.has_unconfirmed_workers():
                    break
                started = self._start(self.admitted[0])
                if started is None:
                    break
                job = self.admitted.popleft()
                if not started:
                    # Its ops are ready again, to be admitted with what is valid now.
                    withdrew = True
                    continue
                run = self._execute if self.remote is None else self._execute_remote
                try:
                    future = self.pool.submit(
                        lambda job=job, run=run: self.observer.run(
                            batch_id=job.batch.batch_id,
                            task_name=job.batch.ops[0].task_name,
                            targets=[op.sites[0] for op in job.batch.ops],
                            run=lambda: run(job),
                            report=batch_telemetry,
                        )
                    )
                except BaseException:
                    self._unsent(job)
                    raise
                self.running[future] = job
                self.peak = max(self.peak, self.pool.in_flight)
            if not self.pool.in_flight:
                if self.admitted or withdrew:
                    continue
                return
            self._settle_completed()

    def _settle_completed(self) -> None:
        """Wait for some batch in flight to complete, and report every one that did."""
        for future in self.pool.wait_any():
            job = self.running.pop(future)
            try:
                done = future.result()
            except BaseException:
                # Abandoned with the rest, once every worker was told to stop.
                self.running[future] = job
                raise
            self._complete(done)

    def _withhold(self) -> bool:
        """Start none of the batches admitted, as a worker process was never seen to end;
        ``True`` once nothing is in flight either, every op that did not run failing with
        why."""
        now = self.session.now()
        while self.admitted:
            self.scheduler.cancel(self.admitted.popleft().batch.batch_id, now)
        if self.pool.in_flight:
            return False
        reason = f"not started: {UnconfirmedWorkerError(self.session.unconfirmed_worker_details())}"
        for op in self.scheduler.ops():
            if self.scheduler.status(op.op_id) in ("pending", "ready"):
                self.errors.setdefault(op.op_id, reason)
        return True

    def _start(self, job: _Job) -> bool | None:
        """Prepare ``job`` to measure now: ``True`` to start it, ``False`` when it was
        withdrawn instead, ``None`` to wait for the backend session to be free.

        Its inputs, everything upstream of them, and its own targets' hardware settings are
        read again; every target's settings only around a recreate, which sets the new
        session up with them. Its bound inputs are then checked once more, so nothing that
        expired or changed meanwhile reaches the hardware.
        """
        scheduler, session, batch = self.scheduler, self.session, job.batch
        drift = self._batch_drift(job)
        if drift:
            # Its writes would land where the plan does not expect them: never run it.
            failure = OpOutcome("failed", error=drift)
            scheduler.complete_batch(
                batch.batch_id, dict.fromkeys(batch.op_ids, failure), session.now()
            )
            for op in batch.ops:
                self.errors[op.op_id] = scheduler.failure_reason(op.op_id)
            return False
        self._sync_inputs(batch)
        fingerprint = self._fingerprint(batch)
        freshness = session.freshness
        if freshness.admits(fingerprint):
            freshness.claim(fingerprint)
        elif self.pool.in_flight:
            return None
        else:
            # Spoiled until the new session is up: a failed recreate leaves nothing to reuse.
            freshness.spoil()
            self._sync_inputs(batch, every_target=True)
            fingerprint = self._fingerprint(batch)
            if self.remote is None:
                session.recreate(session.backend, fingerprint)
                job.session_recreated = True
            # Worker processes set their own sessions up again: the epoch tells them to.
            freshness.recreated(fingerprint)
            self.recreated += 1
            # Recreating may have taken a while, or changed the database.
            self._sync_inputs(batch, every_target=True)
            if self._fingerprint(batch) != fingerprint:
                # The session was set up with settings changed meanwhile: set it up again.
                freshness.spoil()
                return self._withdraw_one(batch, spend_attempt=True)
        now = session.now()
        if not scheduler.batch_bound_inputs_valid(batch.batch_id, now):
            changed = scheduler.batch_inputs_changed(batch.batch_id)
            return self._withdraw_one(batch, spend_attempt=changed)
        job.latest_start = scheduler.batch_latest_start(batch.batch_id)
        # A key never seen is expected absent, so one that appears is a change too.
        seen = session.last_revisions
        upstream = self._upstream(scheduler.batch_relevant_reads(batch.batch_id))
        job.expected = tuple(sorted((key, seen.get(key, (False, 0))) for key in upstream))
        job.expected_hw = tuple(
            (key, seen.get(key, (False, 0))) for key in sorted(self._hw_keys(batch))
        )
        if self.remote is not None:
            job.request = self._request(job, fingerprint)
            job.write_baseline = {
                key: seen.get(key, (False, 0)) for op in batch.ops for key in op.writes
            }
        return True

    @staticmethod
    def _batch_drift(job: _Job) -> str:
        """Why some op of ``job`` would publish elsewhere than planned, or ``""``."""
        return next((d for op in job.batch.ops if (d := publication_drift(op, job.task_cls))), "")

    def _hw_keys(self, batch: Batch) -> set[ParamKey]:
        """The hardware settings of the batch's own targets and their qubits."""
        sync = self.session.freshness.hardware_sync_params
        sites = {site for op in batch.ops for site in (*op.sites, *op.qubits)}
        return {(site, name) for site in sites for name in sync}

    def _withdraw_one(self, batch: Batch, *, spend_attempt: bool) -> bool:
        scheduler = self.scheduler
        scheduler.cancel(batch.batch_id, self.session.now(), spend_attempt=spend_attempt)
        for op in batch.ops:
            if scheduler.status(op.op_id) == "failed":
                self.errors[op.op_id] = scheduler.failure_reason(op.op_id)
        return False

    def _upstream(self, keys: Iterable[ParamKey]) -> set[ParamKey]:
        """``keys`` and everything their stored values were computed from, directly or not."""
        wanted = set(keys)
        return wanted.union(*(self.session.store.ancestry(key) for key in wanted))

    def _sync_inputs(self, batch: Batch, *, every_target: bool = False) -> None:
        """Read from the database the batch's inputs, everything they were computed from,
        and the hardware settings of its own targets (of every target when
        ``every_target``), so a stored value anywhere upstream that cannot be trusted keeps
        the batch from running, and a changed setting recreates the session."""
        session = self.session
        project_id = session.project_id
        if project_id is None:
            return
        reachable = self._upstream(key for op in batch.ops for key in op.reads)
        reachable.update(self.hw_sync_keys if every_target else self._hw_keys(batch))
        wanted: dict[str, set[str]] = {}
        for site, name in reachable:
            wanted.setdefault(site, set()).add(name)
        session.sync_sites(project_id, {site: frozenset(names) for site, names in wanted.items()})

    def _read(
        self, expected: Iterable[tuple[ParamKey, tuple[bool, int]]]
    ) -> dict[str, tuple[dict[str, Any], frozenset[str]]] | None:
        """Read the ``expected`` keys from the database (read only): what it holds for them,
        or ``None`` when one is no longer in its expected ``(present, revision)`` state."""
        session = self.session
        return read_snapshot(session.state_store, session.project_id, session.chip_id, expected)

    def _fingerprint(self, batch: Batch) -> SessionFingerprint:
        session = self.session
        seen = session.last_revisions
        revisions = tuple(sorted((key, seen[key]) for key in self.hw_sync_keys if key in seen))
        duration = content_key(batch.ops[0].run_value("readout_duration"))
        return SessionFingerprint(session.chip_id, batch.mode, duration, self.targets, revisions)

    def _job(self, batch: Batch) -> _Job:
        session, first = self.session, batch.ops[0]
        task_cls = session.task_registry[first.task_name]
        # Concurrent batches never share a record; only their own results are merged back.
        # The copy starts without the calibration data the run collected so far, which only
        # grows and which the batch neither reads nor persists, so a batch costs the same
        # however many came before it.
        record = (
            ExecutionRecord(
                deepcopy(
                    self.record.state.model_copy(
                        update={"calib_data": CalibDataModel(qubit={}, coupling={})}
                    )
                ),
                self.record.repository,
                backend=self.record.backend,
                qids=self.record.qids,
            )
            if self.pool.max_workers > 1 or self.remote is not None
            else self.record
        )
        if self.remote is not None:
            # Its worker process builds its own context, guards and writes.
            job = _Job(batch, task_cls, None, record, Writes())
        else:
            job = self._local_job(batch, task_cls, record)
        for op in batch.ops:
            site = op.sites[0]
            held = _calib_section(self.record, site).get(site)
            job.prior[site] = dict(held) if held is not None else None
        return job

    def _local_job(self, batch: Batch, task_cls: type[BaseTask], record: ExecutionRecord) -> _Job:
        """A job run on a driver thread, on a V1 task context of its own whose store and
        history the run's interrupt closes (see :mod:`~qdash.workflow.execution.guards`)."""
        session, first = self.session, batch.ops[0]
        job: _Job | None = None

        def drift() -> str:
            return self._batch_drift(job) if job is not None else ""

        def verify() -> None:
            why = drift()
            if why:
                raise RuntimeError(f"not written: {why}")

        def expired() -> bool:
            return job is not None and (
                job.latest_start is not None and session.now() >= job.latest_start
            )

        progress = BatchProgress()
        store, history, writes = batch_guards(
            session.state_store, session.history, self.cancellation, verify=verify
        )
        context = batch_context(
            username=session.username,
            execution_id=self.record.execution_id,
            sites=[op.sites[0] for op in batch.ops],
            calib_dir=session.calib_dir,
            history=history,
            store=store,
            update_params=first.update_params,
            # Under the cancellation lock: a run interrupted meanwhile sees the batch either
            # refused there or already measuring.
            before_run=before_run_gate(
                progress,
                cancelled=self.cancellation.event.is_set,
                expired=expired,
                drift=drift,
                lock=self.cancellation.lock,
            ),
            on_note=writes.notes.__setitem__,
            upstream_task_ids=session.last_task_ids,
            task_cls=task_cls,
            invocations={
                op.sites[0]: call_invocation(
                    op.step_id, op.call_id, self.plan_digest, op.task_params(), op.update_params
                )
                for op in batch.ops
            },
        )
        job = _Job(batch, task_cls, context, record, writes, progress=progress)
        return job

    def _execute(self, job: _Job) -> _Done:
        """Run one batch on V1's task runner (on a worker thread with several workers), with
        its inputs pinned to the snapshot checked here; nothing once the run was interrupted,
        the database moved past what it was bound to, or a bound input would expire."""
        done = _Done(
            job,
            worker_id=threading.current_thread().name,
            worker_pid=os.getpid(),
            session_recreated=job.session_recreated,
        )
        context = job.context
        if context is None:
            raise RuntimeError(f"batch {job.batch.batch_id} has no task context to run on")
        if self.cancellation.event.is_set():
            done.cancelled = True
            return done
        ops = job.batch.ops
        sites = [op.sites[0] for op in ops]
        try:
            if self._read(job.expected_hw) is None:
                done.hw_stale = True
                return done
            snapshot = self._read(job.expected)
            if snapshot is None:
                done.stale = True
                return done
            # Built after the final check, with the batch's own parameters: the instance
            # that measures is the one refused or not below.
            task = job.task_cls(params=ops[0].task_params())
            if job.latest_start is not None and self.session.now() >= job.latest_start:
                done.expired = True
                return done
            # A task or backend that cannot even say what it batches (a malformed
            # BatchSpec, say) fails the batch here, before the hardware: nothing measured,
            # nothing to quarantine.
            refusal = batch_refusal(
                task,
                sites,
                self.session.backend.get_capability(BatchCapability),
                planned_disjoint=all(op.disjoint_resources for op in ops),
            )
        except Exception as err:
            done.error = err
            done.outputs = task_outputs(context, job.task_cls, sites)
            return done
        if refusal:
            # Never measured: a batch its task or backend cannot run as one call.
            done.error = RuntimeError(f"not measured: {refusal}")
            return done
        ran = run_on_v1(
            task=task,
            backend=self.session.backend,
            context=context,
            record=job.record,
            sites=sites,
            provider=self.provider,
            snapshot=snapshot,
        )
        done.results, done.error, done.outputs = dict(ran.results), ran.error, ran.outputs
        progress = job.progress
        done.expired, done.started_hardware = progress.expired, progress.started_hardware
        done.cancelled = progress.cancelled
        return done

    def _request(self, job: _Job, fingerprint: SessionFingerprint) -> DaskBatchRequest:
        """What a worker process needs to run ``job``, read now on the driver's thread,
        with a fence of its own; the fence is released when building it fails."""
        remote = self.remote
        if remote is None:
            raise RuntimeError(f"batch {job.batch.batch_id} has no worker process to run on")
        # Made only now, as the batch is sent: a batch refused or withdrawn before holds none.
        fence_path = job.fence_path = remote.fence_path()
        try:
            return self._built_request(job, fingerprint, fence_path, remote)
        except BaseException:
            remote.release(fence_path)
            raise

    def _built_request(
        self,
        job: _Job,
        fingerprint: SessionFingerprint,
        fence_path: str,
        remote: RemoteBatchExecutor,
    ) -> DaskBatchRequest:
        # dask_executor builds on this module, so it is imported where it is needed.
        from qdash.workflow.execution.dask_executor import DaskBatchRequest, PlannedOp

        session, batch, first = self.session, job.batch, job.batch.ops[0]
        # The worker's clock is not the session's: the deadline is wall-clock time.
        left = None if job.latest_start is None else job.latest_start - session.now()
        return DaskBatchRequest(
            batch_id=batch.batch_id,
            mode=batch.mode,
            task_name=first.task_name,
            sites=tuple(op.sites[0] for op in batch.ops),
            op_ids=batch.op_ids,
            task_params=first.task_params(),
            update_params=first.update_params,
            fingerprint=fingerprint,
            session_id=session.session_id,
            session_epoch=session.freshness.epoch,
            session_reuse=session.freshness.policy,
            fence_path=fence_path,
            expected=job.expected,
            expected_hw=job.expected_hw,
            execution_id=self.record.execution_id,
            username=session.username,
            chip_id=session.chip_id,
            project_id=session.project_id,
            calib_dir=session.calib_dir,
            upstream_task_ids=dict(session.last_task_ids),
            execution_state=job.record.state,
            deadline=None if left is None else time.time() + left,
            worker_factory=remote.worker_factory,
            planned=tuple(PlannedOp.of(op) for op in batch.ops),
            plan_digest=self.plan_digest,
        )

    def _execute_remote(self, job: _Job) -> _Done:
        """Run one batch in a worker process of the session's ``batch_executor``, which
        reads the database states it is bound to and measures with a session of its own;
        nothing once the run was interrupted. A worker that died, or a batch started twice,
        comes back as an ambiguous outcome, never as a retry."""
        done = _Done(job)
        remote, request = self.remote, job.request
        if remote is None or request is None:
            return done
        sent = self._send(remote, request, done)
        if sent is None:
            return done
        try:
            # Followed without the session's lock: a worker found never to end meanwhile
            # is recorded at once.
            outcome = remote.outcome(request, sent.future)
        except Exception as err:
            # The batch's outcome is unknown here: fail closed, as for a lost one.
            logger.exception("Batch %s was lost track of", request.batch_id)
            job.lost = True
            # Nor is it known whether its worker ended: the session runs nothing more until
            # an operator confirmed it did.
            self.session.holds.hold(
                request.batch_id, f"{type(err).__name__}: {err}", request.fence_path
            )
            done.error = RemoteBatchError(f"{type(err).__name__}: {err}", ambiguous=True)
            done.started_hardware = True
            return done
        self.worker_runs.append(
            WorkerRun(
                request.batch_id,
                request.op_ids,
                outcome.worker_pid,
                outcome.session_recreated,
                outcome.worker_id,
            )
        )
        done.worker_id = outcome.worker_id
        done.worker_pid = outcome.worker_pid if outcome.worker_pid >= 0 else None
        done.session_recreated = outcome.session_recreated
        if outcome.lost:
            # Its outcome never came back: every write it was planned to make may have
            # landed (see _hold_unverified).
            job.lost = True
        else:
            job.writes.attempted = {site: dict(names) for site, names in outcome.attempted.items()}
            job.writes.applied = dict(outcome.applied)
            job.writes.notes = dict(outcome.notes)
        job.remote_calib = outcome.calib_data
        # Each target's result as its worker sent it back: it reads as V1's own would.
        done.results = {op.site: op for op in outcome.ops}
        done.outputs = {site: (task_id, {}) for site, task_id in outcome.recorded_task_ids.items()}
        done.outputs.update(
            {op.site: (op.task_id, dict(op.output_parameters)) for op in outcome.ops}
        )
        if outcome.error_type is not None:
            message = f"{outcome.error_type}: {outcome.error_message}"
            done.error = RemoteBatchError(message, ambiguous=outcome.ambiguous)
        done.expired, done.stale, done.hw_stale = outcome.expired, outcome.stale, outcome.hw_stale
        done.started_hardware, done.cancelled = outcome.started_hardware, outcome.cancelled
        return done

    def _send(
        self, remote: RemoteBatchExecutor, request: DaskBatchRequest, done: _Done
    ) -> _Sent | None:
        """Send ``request``, unless the run was interrupted or a worker process was never
        seen to end: decided and sent under the session's lock that records such a worker,
        so none is recorded between the decision and the send. ``None`` when it was not
        sent, ``done`` then telling why."""
        with self.session.admitting(request) as admitted:
            if self.cancellation.event.is_set():
                done.cancelled = True
                return None
            if admitted:
                try:
                    future = remote.submit(request)
                except Exception as err:
                    # Never sent: a failure before the hardware, its fence already released.
                    logger.exception("Batch %s could not be sent", request.batch_id)
                    message = f"{type(err).__name__}: {err}"
                    done.error = RemoteBatchError(message, ambiguous=False)
                    return None
                return _Sent(future)
        # Handed over just before a worker was found never to end: never sent.
        try:
            remote.revoke(request.fence_path)
        except Exception:
            logger.exception("Batch %s was not revoked", request.batch_id)
        finally:
            remote.release(request.fence_path)
        done.withheld = True
        return None

    def _merge(self, job: _Job) -> None:
        """Merge only what this batch produced into the shared execution record."""
        if job.record is self.record:
            return
        if job.remote_calib is not None:
            self.record.merge_calib_data(job.remote_calib)
        elif job.context is not None:
            self.record.merge_calib_data(job.context.state.calib_data)

    def _complete(self, done: _Done) -> None:
        """Report a finished batch to the scheduler: one that never measured is withdrawn;
        otherwise each op ends as its V1 result says, publishing the values its write
        stored, with no further read. An op whose input was invalidated meanwhile fails, and
        what it stored is taken back."""
        scheduler, session, job = self.scheduler, self.session, done.job
        batch, now, error = job.batch, session.now(), done.error
        if done.expired or done.withheld:
            # Never measured: its ops are admitted again with what is valid now.
            scheduler.cancel(batch.batch_id, now)
            return
        if done.stale or done.hw_stale:
            # The database changed while it waited: load the change, then admit it again,
            # on a session set up again when a hardware setting changed.
            if done.hw_stale:
                session.freshness.spoil()
            self._sync_inputs(batch)
            self._withdraw_one(batch, spend_attempt=True)
            return
        if done.started_hardware:
            self.batches += 1
        self._merge(job)
        self._note_results(done)
        revoked_inputs = self._revoked_inputs(batch)
        if error is not None and ends_batch(error):
            # The device state is unknown: quarantine, never replay.
            self._quarantine(job, f"ambiguous: {error!r}")
            self._publish_notes(job, revoked_inputs)
            return
        outcomes: dict[str, OpOutcome] = {}
        for op in batch.ops:
            result = done.results.get(op.sites[0])
            # A target that completed stands even when the batch failed after it (a later
            # target's persistence): it was measured and its result persisted.
            if result is None or not result.success:
                fallback = repr(error) if error is not None else "no result"
                message = result.message if result is not None and result.message else fallback
                outcomes[op.op_id] = OpOutcome("failed", error=message)
                continue
            _, measured = done.outputs.get(op.sites[0], ("", {}))
            outcomes[op.op_id] = replace(_published(op, result), outputs=measured)
        # Completing the batch replaces them: a revoked op's are needed to take it back.
        prior = {
            key: _Prior(record, session.store.ancestry(key))
            for op in batch.ops
            if (written := _written(done.results.get(op.sites[0]))) is not None
            for name in written.updated_values
            if (record := session.store.current(key := (op.sites[0], name))) is not None
        }
        scheduler.complete_batch(batch.batch_id, outcomes, now)
        self._publish_notes(job, revoked_inputs)
        failed = False
        revoked: list[TaskRun] = []
        for op in batch.ops:
            if scheduler.status(op.op_id) != "succeeded":
                failed = True
                self.errors[op.op_id] = scheduler.failure_reason(op.op_id)
                if scheduler.revoked(op.op_id):
                    revoked.append(op)
                else:
                    self._hold_unverified(job, op)
                self._restore_record(job, op)
                continue
            # The store now holds what the database stored, at these revisions.
            written = _written(done.results[op.sites[0]])
            if written is None:
                continue
            for name in written.updated_values:
                key = (op.sites[0], name)
                session.last_revisions[key] = (True, written.revisions.get(name, 0))
                # Calibrated again and verified: a lost write before no longer matters.
                session.unverified_writes.verified(key)
        if revoked:
            self._retract_revoked(batch, revoked, done.results, prior)
        if error is not None and not failed:
            # Raised after every target completed (the execution record, say): nothing to
            # fail, but the run did not end cleanly.
            logger.warning("Batch %s completed, then raised: %r", batch.batch_id, error)
        if (failed or error is not None) and done.started_hardware:
            session.freshness.spoil()

    def _note_results(self, done: _Done) -> None:
        """Keep the task ID of each op of ``done`` that V1 recorded, and the outputs of
        each one that succeeded, for the run's summary. A recorded task result, failed or
        not, is the upstream of its target's next one (``last_task_ids``)."""
        for op in done.job.batch.ops:
            site = op.sites[0]
            result = done.results.get(site)
            recorded_id, outputs = done.outputs.get(site, ("", {}))
            task_id = result.task_id if result is not None and result.task_id else recorded_id
            if task_id:
                self.task_ids[op.op_id] = task_id
                self.session.last_task_ids[site] = task_id
            if result is not None and result.success:
                self.outputs[op.op_id] = dict(outputs)

    def _revoked_inputs(self, batch: Batch) -> frozenset[str]:
        """The running ops of ``batch`` with an input invalidated since they were bound to it,
        however each one ended: the scheduler only tells which of the successful ones
        (:meth:`Scheduler.revoked`), and forgets the inputs of all of them once they end."""
        scheduler, found = self.scheduler, set[str]()
        for op in batch.ops:
            state, bound = scheduler.state(op.op_id), scheduler.bound_inputs(op.op_id)
            if state is None:
                continue
            # Only the inputs that decided the result: it never read a shadowed alias.
            reads = scheduler.relevant_reads(
                op, lambda key, bound=bound: bound.get(key) is not None
            )
            inputs = {key: state.bound.get(key, 0) for key in reads}
            if self.session.store.revoked_by(inputs, state.bound_ancestry) is not None:
                found.add(op.op_id)
        return frozenset(found)

    def _publish_notes(self, job: _Job, revoked: Collection[str]) -> None:
        """Publish the calibration note entries of ``job``'s results, rejected ones included,
        but not those of the ops measured with a ``revoked`` input: a later execution starts
        from the published note.

        The backend's own note still holds what such an op left there, and a later result of
        the same target comes with it: those entries are left out until they are measured again.
        Best effort: a note that could not be published fails nothing."""
        session, record = self.session, self.record
        if not job.writes.notes:
            return
        capability = resolve_backend_capability(session.backend, DeferredCalibrationNoteCapability)
        for op in job.batch.ops:
            site = op.sites[0]
            note = job.writes.notes.get(site)
            if note is None:
                continue
            if op.op_id in revoked:
                session.revoked_notes.setdefault(site, []).append(note)
                continue
            note = without_entries(note, session.revoked_notes.get(site, ()))
            if not note:
                continue
            if capability is None:
                logger.warning("The backend cannot publish the note of %s", op.op_id)
                continue
            try:
                capability.publish_note(
                    note=note,
                    username=session.username,
                    chip_id=record.chip_id,
                    execution_id=record.execution_id,
                    project_id=record.project_id,
                )
            except Exception:
                logger.warning(
                    "The calibration note of %s was not published", op.op_id, exc_info=True
                )

    def _retract_revoked(
        self,
        batch: Batch,
        revoked: Sequence[TaskRun],
        results: Mapping[str, OpResult],
        prior: Mapping[ParamKey, _Prior],
    ) -> None:
        """Retract the ``revoked`` ops of ``batch``, whose values replaced the ``prior`` ones,
        and keep in the backend's parameter files what its other ops published.

        Targets may share a field, such as a MUX setting. Only the first to export a value
        records its undo, so undoing that one also undoes the others: their stored values are
        exported again where the files no longer hold them, those of the other ops last."""
        session = self.session
        updater, problem = None, None
        try:
            updater = backend_params_updater(session.backend, session.chip_id)
        except Exception as error:
            problem = error_diagnostic(error)
        retractions: dict[str, _Retraction] = {}
        files: dict[str, dict[str, frozenset[str | int]]] = {}
        undos = [results[op.sites[0]].native_export_undo for op in revoked]
        for op in reversed(revoked):
            retractions[op.op_id] = self._retract(op, results[op.sites[0]], prior)
        held = self._held_in_files(batch, revoked, results, retractions, updater)
        # The last export first: each undo then finds what its own export left.
        for index, op in reversed(list(enumerate(revoked))):
            undo, retracted = undos[index], retractions[op.op_id]
            files[op.op_id] = {}
            if undo is None or not (retracted.restored or retracted.cleared):
                continue
            left = problem
            if left is None:
                files[op.op_id], left = undo_export(
                    updater,
                    undo,
                    retracted.restored,
                    retracted.cleared,
                    retracted.kept,
                    earlier=[first for first in undos[:index] if first is not None],
                )
            if left is not None:
                logger.warning(
                    "Backend parameter files of %s were not restored: %s", op.op_id, left
                )
                self.errors[op.op_id] += f"; backend parameter files not restored: {left}"
        exported = {
            op.sites[0]: undo
            for op in batch.ops
            if self.scheduler.status(op.op_id) == "succeeded"
            and (result := results.get(op.sites[0])) is not None
            and (undo := result.native_export_undo) is not None
        }
        for op in revoked:
            site, cleared = op.sites[0], retractions[op.op_id].cleared
            written = _written(results[site])
            if written is None or not cleared:
                continue
            # A file that holds the value but not the one before got it from another target
            # that shares the field. So may one that holds both, from an op that succeeded.
            before = {name: written.previous_values[name] for name in cleared}
            void = {
                name
                for name in set(still_held(updater, site, cleared))
                & set(still_held(updater, site, before))
                if not any(
                    still_held(updater, other, {name: cleared[name]})
                    and may_have_written(updater, record, name, cleared[name])
                    for other, record in exported.items()
                )
            }
            if void:
                message = (
                    f"backend parameter files still hold a void value of {', '.join(sorted(void))}"
                )
                logger.warning("%s: %s", op.op_id, message)
                self.errors[op.op_id] += f"; {message}"
        if any(files.values()):
            self._export_again(batch, revoked, held, results, retractions, files, updater)

    def _held_in_files(
        self,
        batch: Batch,
        revoked: Sequence[TaskRun],
        results: Mapping[str, OpResult],
        retractions: Mapping[str, _Retraction],
        updater: ParamsUpdater | None,
    ) -> dict[str, dict[str, Any]]:
        """What the backend's files hold, by op and parameter, for the values of ``batch`` that
        undoing the exports of the ``revoked`` ops may take away.

        An undo changes only a field that holds what its export wrote. One that holds anything
        else is a later writer's, and is left out."""
        undone = [
            written.updated_values
            for op in reversed(revoked)
            if results[op.sites[0]].native_export_undo is not None
            and (written := _written(results[op.sites[0]])) is not None
        ]
        held: dict[str, dict[str, Any]] = {}
        if not undone:
            return held
        for op in batch.ops:
            site, retracted = op.sites[0], retractions.get(op.op_id)
            # Only qubit outputs are ever exported.
            if TargetId(site).kind == "coupling":
                continue
            if retracted is not None:
                values = {**retracted.restored, **retracted.superseded}
            elif self.scheduler.status(op.op_id) == "succeeded":
                written = _written(results.get(site))
                values = written.updated_values if written is not None else {}
            else:
                continue
            found = held[op.op_id] = {}
            for name, value in values.items():
                # A target that shares the field may have exported another value after this one.
                for item in (value, *(other[name] for other in undone if name in other)):
                    if still_held(updater, site, {name: item}):
                        found[name] = item
                        break
        return held

    def _export_again(
        self,
        batch: Batch,
        revoked: Sequence[TaskRun],
        held: Mapping[str, Mapping[str, Any]],
        results: Mapping[str, OpResult],
        retractions: Mapping[str, _Retraction],
        files: Mapping[str, Mapping[str, frozenset[str | int]]],
        updater: ParamsUpdater | None,
    ) -> None:
        """Export the values the database holds for ``batch`` to those of ``files``, which
        undoing each of the ``revoked`` ops changed, that no longer hold them.

        Only a field that lost what it ``held`` before is written: another one of the same file
        was not touched, and may hold what someone else wrote."""
        session = self.session

        def shared(op: TaskRun, undone: Iterable[str]) -> frozenset[str]:
            """The files where undoing another op of ``undone`` may have changed a field of
            ``op``: not those where its own export wrote only other fields."""
            result = results.get(op.sites[0])
            record = None if result is None else result.native_export_undo
            wrote = {} if record is None else record.files
            own = {name: undo.fields.keys() for name, undo in wrote.items() if undo.fields}
            return frozenset(
                name
                for op_id in undone
                if op_id != op.op_id
                for name, fields in files[op_id].items()
                if name not in own or fields & own[name]
            )

        # A value restored in the database may share a field cleared for another op.
        cleared = [op_id for op_id, found in retractions.items() if found.cleared]
        # Settled before the first export, which may write a field another op shares.
        lost = {
            op.op_id: {
                name
                for name, item in held.get(op.op_id, {}).items()
                if not still_held(updater, op.sites[0], {name: item})
            }
            for op in batch.ops
        }
        exports = [
            (op, lost[op.op_id] & retractions[op.op_id].restored.keys(), cleared) for op in revoked
        ]
        for op in batch.ops:
            names = lost[op.op_id]
            if op.op_id in retractions:
                names = names & retractions[op.op_id].superseded.keys()
            exports.append((op, names, list(retractions)))
        lacking: list[str] = []
        for op, names, undone in exports:
            site, where = op.sites[0], shared(op, undone)
            if not names or not where:
                continue
            target = CalibrationTarget(session.project_id, session.chip_id, site, "qubit")
            left = restore_stored(
                updater,
                where,
                site,
                sorted(names),
                lambda wanted, target=target: (
                    session.state_store.read_parameters(target, names=wanted) or {}
                ),
            )
            if left is not None:
                lacking.append(left)
        if lacking:
            message = "; ".join(lacking)
            logger.warning("Backend parameter files may lack valid values: %s", message)
            for op in revoked:
                if files[op.op_id]:
                    self.errors[op.op_id] += (
                        f"; backend parameter files may lack valid values: {message}"
                    )

    def _retract(
        self, op: TaskRun, result: OpResult, prior: Mapping[ParamKey, _Prior]
    ) -> _Retraction:
        """Take back what ``op`` published from an input invalidated meanwhile, so that no other
        session takes it for calibrated.

        Each parameter gets the value it had before, exactly, when that one can still be used;
        otherwise it is removed, and this session holds it invalid until a new value is stored.
        Either happens only while the database still holds what ``op`` stored, at that revision:
        a newer write is never touched, be it of the same value, and the next read takes it as
        any other. Provenance follows each value taken back.

        Until then, another session may still read what ``op`` stored: its writes and their
        retraction are not one transaction."""
        written, session, site = _written(result), self.session, op.sites[0]
        retraction = _Retraction()
        if written is None:
            return retraction
        kind = "coupling" if TargetId(site).kind == "coupling" else "qubit"
        target = CalibrationTarget(session.project_id, session.chip_id, site, kind)
        for name, value in sorted(written.updated_values.items()):
            key, revision = (site, name), written.revisions.get(name)
            replaced = (True, (revision or 1) - 1)
            # The session's own record says nothing of a value stored since it was read.
            before = prior.get(key) if session.last_revisions.get(key) == replaced else None
            restore = (
                name in written.previous_values
                and (before is None or before.record.is_valid(session.now()))
                # Nor may it come from a write this session never verified.
                and session.unverified_by(key, written.previous_values[name], replaced) is None
            )
            session.note_own_write(key, revision or 0)
            options = CalibrationWriteOptions(
                username=session.username,
                source="workflow",
                # A missing history snapshot must not bring the value back.
                rollback_on_history_failure=False,
                expected_parameters={name: StoredParameter(True, value)},
                expected_revisions=None if revision is None else {name: revision},
                # Nothing of the revoked value may stay merged into the one before.
                replace_existing=True,
            )
            try:
                if restore:
                    values = {name: written.previous_values[name]}
                    undone = session.state_store.apply_parameters(target, values, options)
                else:
                    undone = session.state_store.delete_parameter(target, name, options)
            except Exception:
                logger.exception("The void %s of %s was not taken back", name, op.op_id)
                retraction.failed[name] = value
                continue
            if not undone.applied:
                retraction.superseded[name] = value
                continue
            # A value the database never held, set by hand in the files, is not distrusted.
            in_files = restore or name not in written.previous_values
            (retraction.restored if in_files else retraction.cleared)[name] = value
            self._withdraw_provenance(site, name, value, result, restore_previous=restore)
            if not restore:
                session.last_revisions[key] = (False, 0)
                continue
            session.note_own_write(key, undone.revisions.get(name, 0))
            if before is not None:
                before.recommit(session.store, key)
            else:
                session._commit_stored(key, stored_parts(written.previous_values[name])[0])
        if retraction.failed:
            names = ", ".join(retraction.failed)
            self.errors[op.op_id] += f"; may still be stored in the database: {names}"
        return retraction

    def _withdraw_provenance(
        self, site: str, name: str, value: Any, result: OpResult, *, restore_previous: bool
    ) -> None:
        """Withdraw the version recorded for ``value``, which the database no longer holds."""
        session = self.session
        recorder = session.history.provenance_recorder
        if session.project_id is None or recorder is None:
            return
        fields: Mapping[str, Any] = value if isinstance(value, dict) else {}
        recorder.withdraw_parameter(
            project_id=session.project_id,
            parameter_name=name,
            # A coupling's output may be recorded on one of its qubits.
            qid=resolve_qid(site, fields.get("qid_role") or ""),
            execution_id=fields.get("execution_id") or self.record.execution_id,
            task_id=fields.get("task_id") or result.task_id,
            restore_previous=restore_previous,
        )

    def _hold_unverified(self, job: _Job, op: TaskRun) -> None:
        """Hold what ``op``'s write stored, as invalid, since the op did not succeed: an
        acknowledged write at the revisions it reported; an unacknowledged one is suspected
        and read back now (or by the next read, if this one fails)."""
        session, site = self.session, op.sites[0]
        by = f"{op.op_id}: written but not verified"
        if job.lost:
            self._hold_lost(job, op, by)
            return
        written = job.writes.applied.get(site)
        if written is not None:
            for name in sorted(written.updated_values):
                session.hold_unverified(
                    (site, name),
                    written.updated_values[name],
                    written.revisions.get(name, 0),
                    by=by,
                )
            return
        attempted = job.writes.attempted.get(site)
        if attempted is None or session.project_id is None:
            return
        session.suspect({(site, name): task_id for name, task_id in attempted.items()}, by=by)
        try:
            session.sync_sites(session.project_id, {site: frozenset(attempted)})
        except Exception:
            logger.exception("The unacknowledged write of %s was not read back", op.op_id)

    def _hold_lost(self, job: _Job, op: TaskRun, by: str) -> None:
        """Hold every write ``op`` was planned to make, in a batch whose outcome was lost
        (its worker no longer runs, so nothing lands later), as unverified: any revision
        past the one seen when it was sent, now or at any later read."""
        session, project_id = self.session, self.session.project_id
        if project_id is None or not op.writes:
            return
        for key in op.writes:
            session.unverified_writes.lose(key, by, job.write_baseline.get(key, (False, 0)))
        sites: dict[str, set[str]] = {}
        for site, name in op.writes:
            sites.setdefault(site, set()).add(name)
        try:
            session.sync_sites(project_id, {s: frozenset(names) for s, names in sites.items()})
        except Exception:
            logger.exception("The lost writes of %s were not read back", op.op_id)

    def _restore_record(self, job: _Job, op: TaskRun) -> None:
        """Put back what the run's execution record held for ``op``'s parameters before
        its batch: an op that did not succeed (a history V1 could not record, say) leaves
        no value there, though V1 merged it in first."""
        site = op.sites[0]
        if site not in job.prior:
            return
        section, previous = _calib_section(self.record, site), job.prior[site]
        if previous is None:
            section.pop(site, None)
        else:
            section[site] = dict(previous)

    def _quarantine(self, job: _Job, reason: str) -> None:
        scheduler, batch = self.scheduler, job.batch
        before = set(scheduler.tracker.quarantined)
        scheduler.complete_batch(batch.batch_id, {}, self.session.now(), ambiguous=True)
        for op in batch.ops:
            self.errors[op.op_id] = reason
            self._hold_unverified(job, op)
            self._restore_record(job, op)
        self._note_quarantine(tuple(sorted(scheduler.tracker.quarantined - before)), reason)
        self.session.freshness.spoil()

    def _abandon(self, jobs: Sequence[_Job], error: BaseException) -> None:
        """End batches whose measurement was interrupted: quarantine their resources, fail
        their V1 runs still recorded as running, and spoil the backend session."""
        for job in jobs:
            self._merge(job)
            if self.scheduler.status(job.batch.ops[0].op_id) == "running":
                self._quarantine(job, f"interrupted: {error!r}")
            self._fail_running(job, error)

    def _fail_running(self, job: _Job, error: BaseException) -> None:
        """Fail ``job``'s V1 runs still recorded as running (none twice)."""
        if job.context is None:
            # Run in a worker process: no run of it is running in this process.
            return
        failure = error if isinstance(error, Exception) else RuntimeError(f"interrupted: {error!r}")
        try:
            job.context.runner.fail_running_tasks(
                job.task_cls.name,
                job.task_cls.task_type,
                [op.sites[0] for op in job.batch.ops],
                failure,
                job.record,
                backend=self.session.backend,
            )
        except Exception:
            logger.exception("Interrupted runs of %s were not recorded", job.task_cls.name)

    def _note_quarantine(self, resources: tuple[str, ...], reason: str) -> None:
        if not resources:
            return
        event = {"resources": list(resources), "reason": reason, "store_time": self.session.now()}

        def append(model: ExecutionModel) -> None:
            existing = model.note.get(QUARANTINE_NOTE_KEY)
            events = list(existing) if isinstance(existing, list) else []
            model.note[QUARANTINE_NOTE_KEY] = [*events, event]

        record = self.record
        try:
            updated = record.repository.update_with_optimistic_lock(
                execution_id=record.execution_id,
                update_func=append,
                initial_model=record.to_datamodel(),
            )
        except Exception:
            logger.exception("Quarantine of %s was not noted on the execution", resources)
            return
        record.state.note.extra[QUARANTINE_NOTE_KEY] = deepcopy(
            updated.note.get(QUARANTINE_NOTE_KEY)
        )

    def summary(self, plan: CalibrationPlan, unfinished: tuple[str, ...]) -> RunSummary:
        scheduler = self.scheduler
        excluded = scheduler.excluded_ops
        return RunSummary(
            status_counts=scheduler.counts(),
            failed_ops=tuple(
                op.op_id
                for op in scheduler.ops()
                if scheduler.status(op.op_id) in UNSUCCESSFUL and op.op_id not in excluded
            ),
            errors=dict(self.errors),
            quarantined_resources=tuple(sorted(scheduler.tracker.quarantined)),
            batches_executed=self.batches,
            peak_concurrency=self.peak,
            sessions_recreated=self.recreated,
            worker_runs=tuple(self.worker_runs),
            op_results=tuple(self._op_result(op) for op in scheduler.ops() if not op.is_barrier),
            peak_active=self.observer.peak_active,
            task_runs=self.observer.task_runs,
            excluded_ops=excluded,
            filter_results=_filter_results(plan, scheduler.gate_decisions()),
            unfinished_ops=unfinished,
        )

    def _op_result(self, op: TaskRun) -> SessionOpResult:
        scheduler = self.scheduler
        status = scheduler.status(op.op_id)
        succeeded = status == "succeeded"
        return SessionOpResult(
            op_id=op.op_id,
            step_id=op.step_id,
            call_id=op.call_id,
            task_name=op.task_name,
            site=op.sites[0],
            status=status,
            task_id=self.task_ids.get(op.op_id, ""),
            output=self.outputs.get(op.op_id, {}) if succeeded else {},
            error=""
            if succeeded
            else self.errors.get(op.op_id) or scheduler.failure_reason(op.op_id),
        )


def _filter_results(
    plan: CalibrationPlan, decisions: Mapping[str, GateDecision]
) -> dict[str, FilterRecord]:
    """What each filter of ``plan`` decided on the targets the filters before it kept."""
    by_target = {(d.filter_id, d.target): d for d in decisions.values()}
    records: dict[str, FilterRecord] = {}
    kept: list[str] | None = None
    for planned in plan.filters:
        targets = list(planned.targets) if kept is None else kept
        decided = [by_target[planned.filter_id, target] for target in targets]
        kept = [d.target for d in decided if d.state == "eligible"]
        records[planned.filter_id] = FilterRecord(
            condition=planned.kind,
            source_step=planned.source_step,
            source_call_id=planned.source_call_id,
            metric=planned.metric,
            threshold=planned.threshold,
            input_qids=targets,
            eligible_qids=kept,
            excluded=[
                ExcludedTarget(target=d.target, reason=d.reason)
                for d in decided
                if d.state == "excluded"
            ],
            pending_qids=[d.target for d in decided if d.state == "pending"],
        )
    return records


def _written(result: OpResult | None) -> CalibrationWriteResult | None:
    """What the successful run ``result`` published to the database, if anything."""
    return result.calibration_write if result is not None and result.published else None


def _published(op: TaskRun, result: OpResult) -> OpOutcome:
    """The outcome of ``op``, whose V1 run succeeded: every parameter its write stored
    (nothing for a run that published nothing).

    Every name written is reported, planned or not, so the scheduler fails an op that wrote an
    undeclared parameter.
    """
    written = _written(result)
    if written is None:
        return OpOutcome("succeeded")
    return OpOutcome(
        "succeeded",
        published={
            (op.sites[0], name): stored_parts(value)[0]
            for name, value in written.updated_values.items()
        },
    )


def _calib_section(record: ExecutionRecord, site: str) -> dict[str, dict[str, Any]]:
    """The calib_data section of ``record`` a target's parameters are in."""
    calib = record.calib_data
    return calib.coupling if TargetId(site).kind == "coupling" else calib.qubit
