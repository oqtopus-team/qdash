"""Run a V2 plan on a real QDash backend with its plugin tasks, synchronously.

:class:`Runner` drives the same :class:`~qdash.workflow.v2.engine.Engine` the simulator
does, but each admitted batch really executes: a single op calls the task's ``run`` and
``postprocess``; a fused batch calls the task's ``batch_runner`` once for all its targets.

The runner admits one batch at a time and measures, analyzes, and commits it before it
asks for the next, so nothing admitted earlier can run after a quarantine or an expiry it
did not see. While a batch runs, the backend's calibration data provider serves exactly
the input values the engine bound to it at admission (with their units), so a task's own
``resolve_inputs`` (or its batch runner's) reads that snapshot, explicit input overrides
apply on top, and every effective input is validated against its declaration. The
backend's previous provider is restored when the run ends. Nothing here uses Prefect or a
database; connecting the backend is the caller's job.

Failure handling follows the engine's safety model:

* a task that refuses before measuring (bad parameters, an invalid effective input, a
  backend ``BeforeTaskRunHook``) fails cleanly;
* an exception while measuring leaves the device state unknown, so the batch is reported
  ``ambiguous`` and its resources are quarantined, unless the exception is one of
  ``clean_errors`` the caller declares safe; the quarantine persists across runs of the
  same runner until :meth:`Runner.release_quarantine`;
* a measurement that returns no ``RunResult``, a postprocess exception, a
  ``validation_error``, an R² at or below the task's threshold, an output that is a
  bool, not finite, or a string parsing to one, a fidelity outside ``[0, 1]``, or two
  outputs publishing the same calibration parameter fails the op without storing anything.

Accepted outputs are stored, reported, and summarized under the calibration parameter
names they publish (``publish_targets``), as V1 publishes them.

Persistence has two tiers. A :class:`CommitSink` is mandatory: it persists each accepted
result after the engine confirms the commit is not stale and before anything is stored; if
it raises, nothing is stored, the op fails, and its dependents are blocked. A
:class:`RunObserver` is best-effort (display, logging, notifications): its errors are
recorded and never change the run.
"""

from __future__ import annotations

import copy
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from functools import partial
from numbers import Real
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Protocol, cast

from qdash.plugin_sdk import (
    BeforeTaskRunHook,
    FigureArtifact,
    OutputParameterModel,
    PostProcessResult,
    RunResult,
)
from qdash.workflow.v2.adapter import check_publish_collisions, output_refs, published_names
from qdash.workflow.v2.crosstalk import CrosstalkRule, NoCrosstalk
from qdash.workflow.v2.engine import Engine
from qdash.workflow.v2.model import HardwareProfile, ParamKey, check_limit, measurement_problem
from qdash.workflow.v2.plan import resolve_param
from qdash.workflow.v2.policy import Policy, WavefrontPolicy
from qdash.workflow.v2.state import ParamStore, remember, task_id_of

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

    from qdash.plugin_sdk import BaseBackend, BaseTask, BatchRunner
    from qdash.plugin_sdk.backend import CalibrationDataProvider, TaskResultParameters
    from qdash.workflow.v2.model import Batch, Device, TaskRun
    from qdash.workflow.v2.plan import CalibrationPlan

__all__ = [
    "CommitSink",
    "RunObserver",
    "RunSummary",
    "Runner",
    "TaskResultProvider",
    "task_id_of",
]

logger = logging.getLogger(__name__)

_UNSUCCESSFUL = ("failed", "blocked", "ambiguous")


class TaskResultProvider(Protocol):
    """Where the recorded input and run parameters of earlier measurements come from,
    by task-result ID (a database, for QDash); asked only for the IDs a task looks up."""

    def get_task_result_parameters(self, task_id: str) -> TaskResultParameters | None: ...


class CommitSink(Protocol):
    """Mandatory persistence of every accepted result, at the commit boundary.

    :meth:`persist_commit` runs after the engine confirmed the result is not stale and
    before the store publishes it. If it raises, nothing is stored, the op fails with the
    error, its dependents are blocked, and observers hear ``on_task_error`` instead of
    ``on_task_result``. ``committed`` is what will be stored (empty for a call with
    ``update_params=False``); ``task_id`` is the ID every stored value will carry;
    ``result`` and ``task_result`` are the sink's own copies.
    """

    def persist_commit(
        self,
        op: TaskRun,
        target: str,
        result: PostProcessResult,
        committed: Mapping[ParamKey, Any],
        *,
        task_id: str,
        task_result: TaskResultParameters,
        now: float,
    ) -> None: ...


@dataclass(frozen=True)
class RunSummary:
    """What a :meth:`Runner.run` did.

    ``measured`` holds every accepted output by op and output name, including those of
    calls with ``update_params=False`` that were not stored; ``errors`` says why each failed
    op failed; ``observer_errors`` lists observer callbacks that raised.
    """

    status_counts: Mapping[str, int]
    final_values: Mapping[ParamKey, Any]
    failed_ops: tuple[str, ...]
    quarantined_resources: tuple[str, ...]
    batches_executed: int
    elapsed_s: float
    measured: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    """Accepted values by op and published calibration parameter name."""
    errors: Mapping[str, str] = field(default_factory=dict)
    observer_errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Fresh:
    """An observer argument built per observer, inside its error boundary."""

    make: Callable[[], Any]


@dataclass(frozen=True)
class _Accepted:
    result: PostProcessResult
    values: dict[str, Any]
    outputs: dict[ParamKey, Any]
    units: dict[ParamKey, str]


@dataclass
class _Measured:
    task: BaseTask
    runner: BatchRunner | None
    run_result: RunResult
    target: str
    task_result: TaskResultParameters


def _parameters(models: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Parameter values as plain records, deep-copied now: a list a task later changes in
    place (preparing the next target of a batch, say) must not change this record."""
    return {
        name: {"value": copy.deepcopy(model.value), "unit": str(model.unit)}
        for name, model in models.items()
    }


def _isolated(item: object, memo: dict[int, object] | None = None) -> object:
    """A private copy of a figure or raw-data item.

    Plain ``dict``, ``list``, ``tuple``, ``set`` and ``frozenset`` containers are rebuilt
    with every value isolated in turn, so one uncopyable value inside does not leave its
    copyable siblings shared. Any other value is deep-copied, except an immutable SDK
    ``FigureArtifact`` and a value that cannot be copied (a handle holding a lock, such as
    a Matplotlib figure), which are shared as they are. ``memo`` keeps shared and cyclic
    references as ``copy.deepcopy`` does.
    """
    memo = {} if memo is None else memo
    if id(item) in memo:
        return memo[id(item)]
    if isinstance(item, FigureArtifact):
        return item
    kind = type(item)
    if kind is dict:
        copied: dict[Any, Any] = {}
        memo[id(item)] = copied
        for key, value in cast("dict[Any, Any]", item).items():
            copied[key] = _isolated(value, memo)
        return copied
    if kind is list:
        items: list[Any] = []
        memo[id(item)] = items
        items.extend(_isolated(value, memo) for value in cast("list[Any]", item))
        return items
    if kind in (tuple, set, frozenset):
        rebuilt = kind(_isolated(value, memo) for value in cast("Iterable[Any]", item))
        memo[id(item)] = rebuilt
        return rebuilt
    # Copy against a scratch memo: a deepcopy that fails part-way has already recorded
    # half-built objects and truncated lists, which must never serve a later reference.
    trial = dict(memo)
    try:
        copied_item = copy.deepcopy(item, trial)
    except Exception:
        memo[id(item)] = item
        return item
    trial.pop(id(trial), None)
    memo.update(trial)
    return copied_item


def _copy_result(result: PostProcessResult) -> PostProcessResult:
    """A copy of ``result`` that an observer may change without affecting another one."""
    return result.model_copy(
        update={
            "output_parameters": {
                name: model.model_copy(deep=True)
                for name, model in result.output_parameters.items()
            },
            "figures": [_isolated(figure) for figure in result.figures],
            "raw_data": [_isolated(item) for item in result.raw_data],
            "warnings": list(result.warnings),
            "quality_metrics": dict(result.quality_metrics),
        }
    )


class _SnapshotProvider:
    """Serves one batch's admission-bound inputs as stored calibration records.

    Each record names its provenance (``task_id``), and the task results the runner
    recorded are served too, so a task that checks where its inputs came from (a Rabi fit
    and the readout conditions it was measured under) can do so without a database. A task
    result the runner does not hold is asked of ``fallback``, only when a task looks it up;
    nothing is copied up front, so building a snapshot costs nothing per recorded result.
    """

    def __init__(
        self,
        records: Mapping[str, Mapping[str, Any]],
        task_results: Mapping[str, TaskResultParameters] | None = None,
        fallback: TaskResultProvider | None = None,
    ) -> None:
        self._records = records
        self._task_results: Mapping[str, TaskResultParameters] = MappingProxyType(
            task_results if task_results is not None else {}
        )
        self._fallback = fallback

    def get_task_result_parameters(self, task_id: str) -> TaskResultParameters | None:
        # A deep copy of the one result asked for: a task that edits what it reads changes
        # nothing here.
        found = self._task_results.get(task_id)
        if found is not None:
            return copy.deepcopy(found)
        if self._fallback is None:
            return None
        external = self._fallback.get_task_result_parameters(task_id)
        return None if external is None else copy.deepcopy(external)

    def _copy(self, target: str) -> dict[str, Any]:
        # Fresh records on every call: a task that edits what it reads changes nothing here.
        return {name: dict(record) for name, record in self._records.get(target, {}).items()}

    def get_qubit_calibration_data(self, qid: str) -> Mapping[str, Any]:
        return self._copy(qid)

    def get_coupling_calibration_data(self, qid: str) -> Mapping[str, Any]:
        return self._copy(qid)


def _as_run_result(value: object) -> RunResult | None:
    """``value`` if it is a ``RunResult``; a plugin may break its annotation."""
    return value if isinstance(value, RunResult) else None


def _check_fidelity(names: Iterable[str], value: Any) -> None:
    """Refuse a fidelity outside ``[0, 1]``, as V1's ``validate_fidelity`` does, for an
    output whose name or a published name contains ``fidelity`` (any case)."""
    fidelity = next((n for n in names if "fidelity" in n.lower()), None)
    if fidelity is None or value is None:
        return
    real = not isinstance(value, bool) and isinstance(value, Real)
    if not real or not 0.0 <= float(value) <= 1.0:
        raise ValueError(f"fidelity {fidelity!r} is outside [0, 1]: {value!r}")


def _revalidated(name: str, model: OutputParameterModel) -> OutputParameterModel:
    """``model`` checked again as the SDK built it: a value or error changed after
    ``accept`` (NaN, a NumPy bool, a Decimal NaN) is refused here."""
    for field_name in ("value", "error"):
        problem = measurement_problem(getattr(model, field_name))
        if problem is not None:
            raise ValueError(f"output {name!r} {field_name} is {problem}: {model!r}")
    # A planted non-Python number would only warn on dump; it is validated right here.
    return type(model).model_validate(model.model_dump(warnings=False))


class RunObserver:
    """Best-effort callbacks a caller hooks onto :class:`Runner` to display or log a run.

    Subclass and override what you need; every method defaults to doing nothing. V2 never
    imports a database or a UI: an observer is where those connect. An observer that raises
    an ``Exception`` is logged and recorded in :attr:`RunSummary.observer_errors`; the run
    continues, and quarantine and the backend's calibration provider are kept either way.
    Persistence that must not be lost belongs in a :class:`CommitSink`.
    """

    def on_batch_start(self, batch: Batch, now: float) -> None:
        """``batch`` is prepared and about to be measured. Its inputs are checked once more
        after every observer returns, so a slow observer or one that publishes a value
        cannot let a lapsed or replaced input reach the hardware; the batch may then be
        withdrawn instead."""

    def on_task_result(
        self,
        op: TaskRun,
        target: str,
        result: PostProcessResult,
        committed: Mapping[ParamKey, Any],
        now: float,
    ) -> None:
        """``op``'s accepted result was committed (and persisted by the commit sink, if
        any); ``committed`` holds what was stored, keyed by published calibration
        parameter name (empty for a call with ``update_params=False``). ``result`` keeps
        the outputs under their own names, the figures, raw data, metrics and warnings.

        Each observer receives its own copy of ``output_parameters``, ``warnings``,
        ``quality_metrics``, the ``figures`` and ``raw_data`` lists, and every copyable value
        in them, nested containers included. Immutable ``FigureArtifact`` instances and
        external handles that cannot be copied (such as Matplotlib figures, which hold a
        lock) are shared between observers and must be treated as read-only."""

    def on_task_error(
        self, op: TaskRun, target: str, error: str, *, ambiguous: bool, now: float
    ) -> None:
        """``op`` failed, was blocked, or (``ambiguous``) left the device state unknown."""

    def on_quarantine(self, resources: tuple[str, ...], reason: str, now: float) -> None:
        """``resources`` were quarantined after an ambiguous measurement."""


@dataclass
class _Run:
    """The state of one :meth:`Runner.run`."""

    engine: Engine
    at: Callable[[], float]
    measured: dict[str, dict[str, Any]] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    observer_errors: list[str] = field(default_factory=list)


class Runner:
    """Executes plans of plugin tasks on one backend through the V2 engine.

    ``units`` gives the unit of store values seeded before the run; values the runner
    commits carry their output's unit. A runner keeps its quarantine, its clock, and the
    parameters of the measurements it committed (the provenance tasks may check) across
    :meth:`run` calls: a later run never starts before the previous one ended.

    ``task_id_factory`` names each accepted result (a UUID, say, so the store and an
    external task history share one ID); without it, a result is named after its op and
    this runner's measurement count. Every accepted result, stored or measurement-only,
    gets an ID no earlier result of this runner and no stored value had; a factory ID that
    is already taken fails the op before it is persisted. ``task_result_provider`` answers
    provenance lookups for task results this runner did not record or no longer holds.
    ``commit_sink`` is the mandatory persistence of every accepted result (see
    :class:`CommitSink`).

    Memory stays bounded on long sessions when asked: ``max_events`` bounds each run's
    engine event log, ``max_cached_task_results`` the task results kept here (the oldest
    are forgotten first and then served by ``task_result_provider``), and
    ``max_task_ids`` the task IDs remembered to refuse a repeat; a store built with
    ``max_history_per_key`` and ``max_task_ids`` bounds the parameter history too.
    ``None`` keeps everything.
    """

    def __init__(
        self,
        device: Device,
        backend: BaseBackend,
        task_registry: Mapping[str, type[BaseTask]],
        *,
        profile: HardwareProfile | None = None,
        policy: Policy | None = None,
        crosstalk: CrosstalkRule | None = None,
        store: ParamStore | None = None,
        clean_errors: tuple[type[Exception], ...] = (),
        units: Mapping[ParamKey, str] | None = None,
        observers: Sequence[RunObserver] = (),
        clock: Callable[[], float] = time.monotonic,
        task_id_factory: Callable[[], str] | None = None,
        task_result_provider: TaskResultProvider | None = None,
        commit_sink: CommitSink | None = None,
        max_events: int | None = None,
        max_cached_task_results: int | None = None,
        max_task_ids: int | None = None,
    ) -> None:
        self.device = device
        self.backend = backend
        self.task_registry = dict(task_registry)
        self.profile = profile if profile is not None else HardwareProfile("conservative")
        self.policy: Policy = policy if policy is not None else WavefrontPolicy()
        self.crosstalk: CrosstalkRule = crosstalk if crosstalk is not None else NoCrosstalk()
        self.store = store if store is not None else ParamStore()
        self.clean_errors = clean_errors
        self.units: dict[ParamKey, str] = dict(units or {})
        self.observers = tuple(observers)
        self.task_id_factory = task_id_factory
        self.task_result_provider = task_result_provider
        self.commit_sink = commit_sink
        self.max_events = max_events
        check_limit("max_events", max_events)
        check_limit("max_cached_task_results", max_cached_task_results)
        check_limit("max_task_ids", max_task_ids)
        self.max_cached_task_results = max_cached_task_results
        self.max_task_ids = max_task_ids
        self.quarantined: set[str] = set()
        self._task_results: OrderedDict[str, TaskResultParameters] = OrderedDict()
        self._measurement_seq = 0
        self._used_task_ids: OrderedDict[str, None] = OrderedDict()
        self._clock = clock
        self._clock0 = clock()
        self._offset = 0.0
        self.engine: Engine | None = None

    @property
    def task_results(self) -> dict[str, TaskResultParameters]:
        """A copy of the recorded parameters of every committed measurement still kept
        (see ``max_cached_task_results``), by :func:`task_id_of`."""
        return copy.deepcopy(self._task_results)

    def task_result(self, task_id: str) -> TaskResultParameters | None:
        """A copy of the recorded parameters of one measurement: this runner's own record,
        else what ``task_result_provider`` holds."""
        lookup = _SnapshotProvider({}, self._task_results, self.task_result_provider)
        return lookup.get_task_result_parameters(task_id)

    def now(self) -> float:
        """The runner's time on the store's clock; it only moves forward, idle time included."""
        return self._offset + (self._clock() - self._clock0)

    def release_quarantine(self, resource: str) -> None:
        """Operator action: the device behind ``resource`` was checked and may be used."""
        self.quarantined.discard(resource)

    def run(self, plan: CalibrationPlan, *, now: float | None = None) -> RunSummary:
        """Run every op of ``plan`` that can run, then report what happened.

        ``now`` moves the runner's clock forward to that store time; a ``now`` earlier than
        :meth:`now` is ignored, so time never goes back across runs.
        """
        engine = Engine(
            self.device,
            self.profile,
            store=self.store,
            crosstalk=self.crosstalk,
            max_events=self.max_events,
        )
        engine.tracker.quarantined.update(self.quarantined)
        self.engine = engine
        if now is not None and now > self.now():
            self._offset += now - self.now()
        started = self._clock()
        ctx = _Run(engine, self.now)
        executed = 0
        previous = self.backend._calibration_data_provider
        try:
            engine.submit(plan.ops, ctx.at())
            while batches := engine.dispatch(self.policy, ctx.at(), max_batches=1):
                (batch,) = batches
                self.backend.bind_calibration_data_provider(self._snapshot(engine, batch))
                pending = self._hardware(ctx, batch)
                if pending is None:
                    continue
                executed += 1
                self._analyze(ctx, pending)
                self._report_unsuccessful(ctx)
        finally:
            # Keep the quarantine first: neither reporting nor restoring the provider may
            # lose it. Report every op that ended unsuccessfully, also when the run is
            # leaving on an exception (which then propagates unchanged).
            self.quarantined = set(engine.tracker.quarantined)
            try:
                self._report_unsuccessful(ctx)
            finally:
                if previous is not None:
                    self.backend.bind_calibration_data_provider(previous)
                else:
                    self.backend._calibration_data_provider = None
        statuses = {op.op_id: engine.status(op.op_id) for op in engine.ops()}
        return RunSummary(
            status_counts=engine.counts(),
            final_values=self.store.values(),
            failed_ops=tuple(i for i, s in statuses.items() if s in _UNSUCCESSFUL),
            quarantined_resources=tuple(sorted(engine.tracker.quarantined)),
            batches_executed=executed,
            elapsed_s=self._clock() - started,
            measured=ctx.measured,
            errors=ctx.errors,
            observer_errors=tuple(ctx.observer_errors),
        )

    def _notify(self, ctx: _Run, callback: str, *args: Any, **kwargs: Any) -> None:
        """Call ``callback`` on every observer; an observer's ``Exception`` is logged and
        recorded, never allowed to change the run."""
        for observer in self.observers:
            self._notify_one(ctx, observer, callback, *args, **kwargs)

    @staticmethod
    def _notify_one(
        ctx: _Run, observer: RunObserver, callback: str, *args: Any, **kwargs: Any
    ) -> None:
        try:
            resolved = [arg.make() if isinstance(arg, _Fresh) else arg for arg in args]
            getattr(observer, callback)(*resolved, **kwargs)
        except Exception as err:
            logger.exception("run observer %s failed", type(observer).__name__)
            ctx.observer_errors.append(f"{type(observer).__name__}: {err!r}")

    def _error(self, ctx: _Run, op: TaskRun, error: str, *, ambiguous: bool = False) -> None:
        ctx.errors[op.op_id] = error
        target = op.sites[0] if op.sites else ""
        self._notify(ctx, "on_task_error", op, target, error, ambiguous=ambiguous, now=ctx.at())

    def _report_unsuccessful(self, ctx: _Run) -> None:
        """Report, exactly once, every op that ended unsuccessfully and was not reported yet
        (an op blocked by an upstream failure, a barrier included). Only the ops that ended
        since the last report are looked at, never the whole plan."""
        engine = ctx.engine
        for op_id in engine.drain_unsuccessful():
            if op_id in ctx.errors:
                continue
            state = engine.state(op_id)
            if state is None:
                continue
            status = state.status
            reason = engine.failure_reason(op_id) or status
            self._error(ctx, state.op, reason, ambiguous=status == "ambiguous")

    def _snapshot(self, engine: Engine, batch: Batch) -> CalibrationDataProvider:
        records: dict[str, dict[str, Any]] = {}
        for op in batch.ops:
            for key, version in engine.bound_versions(op.op_id).items():
                if version == 0:
                    continue
                record = self.store.record(key, version)
                if record is None or record.value is None:
                    continue
                site, name = key
                records.setdefault(site, {})[name] = {
                    "value": record.value,
                    "unit": self.units.get(key, ""),
                    "task_id": task_id_of(record),
                    "calibrated_at": "",
                    "execution_id": "",
                }
        return _SnapshotProvider(records, self._task_results, self.task_result_provider)

    def _task_cls(self, op: TaskRun) -> type[BaseTask]:
        task_cls = self.task_registry.get(op.task_name)
        if task_cls is None:
            raise ValueError(f"task {op.task_name!r} is not registered")
        return task_cls

    @staticmethod
    def _validate_inputs(task: BaseTask, inputs: Mapping[str, Any]) -> None:
        for name, declaration in type(task).input_spec.items():
            model = inputs.get(name)
            declaration.validate_effective_value(name, model.value if model is not None else None)

    def _prepare_single(self, task: BaseTask, op: TaskRun) -> None:
        backend, qid = self.backend, op.sites[0]
        task.resolve_inputs(backend, qid)
        for name, value in task.input_overrides.items():
            task.input_parameters[name].value = value
        self._validate_inputs(task, task.input_parameters)
        task.resolve_run_parameters(backend, qid)
        task.prepare_run(backend, qid)

    def _start(
        self, ops: tuple[TaskRun, ...]
    ) -> tuple[BaseTask, BatchRunner | None, dict[str, TaskResultParameters]]:
        """Build the task and prepare every target; raises if the batch cannot start.

        Returns the task, its batch runner (``None`` for a single op), and for a fused batch
        each target's own input and run parameters, captured right after that target was
        prepared. The backend's ``BeforeTaskRunHook`` runs last, immediately before
        measuring.
        """
        backend, first = self.backend, ops[0]
        targets = [op.sites[0] for op in ops]
        task = self._task_cls(first)(
            params={"run": dict(first.run_params), "input": dict(first.input_params)}
        )
        runner: BatchRunner | None = None
        prepared: dict[str, TaskResultParameters] = {}
        if len(ops) == 1:
            self._prepare_single(task, first)
        else:
            runner = task.batch_runner
            if runner is None:
                raise ValueError(f"{first.task_name} has no batch runner to fuse {targets}")
            if any(op.input_params for op in ops):
                raise ValueError("a fused batch cannot apply input overrides")
            task_cls = type(task)
            for target in targets:
                runner.resolve_inputs(backend, target)
                resolved = runner.input_parameters(target)
                if resolved is None:
                    # The runner keeps its inputs to itself: resolve them the task's way,
                    # from the same snapshot, to validate what this target will measure with.
                    probe = task_cls(params={"run": dict(first.run_params)})
                    probe.resolve_inputs(backend, target)
                    resolved = probe.input_parameters
                self._validate_inputs(task, resolved)
                task.resolve_run_parameters(backend, target)
                runner.record_run_parameters(target)
                prepared[target] = {
                    "input_parameters": _parameters(resolved),
                    "run_parameters": _parameters(task.run_parameters),
                }
            runner.prepare_mux_participants({})
        hook = backend.get_capability(BeforeTaskRunHook)
        if hook is not None:
            for target in targets:
                hook.before_task_run(first.task_name, target)
        return task, runner, prepared

    def _hardware(self, ctx: _Run, batch: Batch) -> dict[str, _Measured] | None:
        """Measure ``batch``; ``None`` when the hardware was never touched (the batch was
        refused or withdrawn before measuring), else the ops left to analyze."""
        engine, at = ctx.engine, ctx.at
        backend, ops = self.backend, batch.ops
        targets = [op.sites[0] for op in ops]
        op_ids = [op.op_id for op in ops]
        try:
            task, runner, prepared = self._start(ops)
        except BaseException as err:
            # Refused before measuring, so the device was not touched: a clean failure.
            engine.finish_hardware(batch.batch_id, at(), failed=op_ids)
            for op in ops:
                self._error(ctx, op, f"not started: {err!r}")
            if not isinstance(err, Exception):
                raise
            return None
        self._notify(ctx, "on_batch_start", batch, at())
        # The final check, after every hook and observer: preparation or a slow observer may
        # have outlasted an input, or published a newer value than the one the batch is bound
        # to. Withdraw without measuring; a replaced value spends an attempt.
        if not engine.batch_bound_inputs_valid(batch.batch_id, at()):
            engine.cancel(
                batch.batch_id, at(), spend_attempt=engine.batch_inputs_changed(batch.batch_id)
            )
            for op in ops:
                if engine.status(op.op_id) == "failed":
                    self._error(ctx, op, engine.failure_reason(op.op_id))
            return None
        try:
            raw_result = (
                runner.run(backend, targets)
                if runner is not None
                else task.run(backend, targets[0])
            )
        except self.clean_errors as err:
            engine.finish_hardware(batch.batch_id, at(), failed=op_ids)
            for op in ops:
                self._error(ctx, op, f"measurement failed: {err!r}")
            return {}
        except BaseException as err:
            # The measurement may have left the device in an unknown state, also when it
            # was interrupted: quarantine, then let an interrupt propagate.
            before = set(engine.tracker.quarantined)
            engine.finish_hardware(batch.batch_id, at(), ambiguous=True)
            for op in ops:
                self._error(ctx, op, f"ambiguous: {err!r}", ambiguous=True)
            added = tuple(sorted(engine.tracker.quarantined - before))
            self._notify(ctx, "on_quarantine", added, repr(err), at())
            if not isinstance(err, Exception):
                raise
            return {}
        run_result = _as_run_result(raw_result)
        if run_result is None:
            engine.finish_hardware(batch.batch_id, at(), failed=op_ids)
            for op in ops:
                self._error(
                    ctx, op, f"measurement returned {type(raw_result).__name__}, not RunResult"
                )
            return {}
        recorded: dict[str, TaskResultParameters] = {}
        unreadable: dict[str, Exception] = {}
        for op, target in zip(ops, targets, strict=True):
            try:
                recorded[op.op_id] = self._recorded(task, runner, target, prepared)
            except Exception as err:
                unreadable[op.op_id] = err
        # Only the targets whose provenance cannot be read fail; the others go on to
        # analysis, so no measured op is left waiting.
        engine.finish_hardware(batch.batch_id, at(), failed=list(unreadable))
        for op in ops:
            if op.op_id in unreadable:
                self._error(ctx, op, f"provenance unavailable: {unreadable[op.op_id]!r}")
        return {
            op.op_id: _Measured(task, runner, run_result, target, recorded[op.op_id])
            for op, target in zip(ops, targets, strict=True)
            if op.op_id in recorded
        }

    @staticmethod
    def _recorded(
        task: BaseTask,
        runner: BatchRunner | None,
        target: str,
        prepared: Mapping[str, TaskResultParameters],
    ) -> TaskResultParameters:
        """The input and run parameters ``target`` was measured with, as a deep copy.

        A fused target keeps what was captured when it was prepared, with the run
        parameters its batch runner reports it changed during the run applied on top.
        """
        if runner is None:
            return copy.deepcopy(
                {
                    "input_parameters": _parameters(task.input_parameters),
                    "run_parameters": _parameters(task.run_parameters),
                }
            )
        recorded = copy.deepcopy(prepared[target])
        changed = runner.post_run_parameters(target)
        if changed is not None:
            recorded["run_parameters"] = {
                **recorded["run_parameters"],
                **copy.deepcopy(_parameters(changed)),
            }
        return recorded

    def _postprocess(self, measured: _Measured) -> PostProcessResult:
        backend = self.backend
        if measured.runner is not None:
            result = measured.runner.postprocess(backend, measured.target, measured.run_result)
            if result is not None:
                return result
        return measured.task.postprocess(backend, measured.target, measured.run_result)

    def _accepted(self, op: TaskRun, entry: _Measured) -> _Accepted:
        """The accepted result, its values by name, the store writes they make, and their
        units; raises when the analysis failed, was rejected, or produced an invalid value."""
        result = self._postprocess(entry)
        if not isinstance(result, PostProcessResult):
            raise TypeError(f"postprocess returned {type(result).__name__}")
        if result.validation_error is not None:
            raise ValueError(f"rejected: {result.validation_error}")
        r2 = result.quality_metrics.get("r2")
        if r2 is not None and entry.task.r2_is_lower_than_threshold(r2):
            raise ValueError(f"R²={r2} is at or below the threshold {entry.task.r2_threshold}")
        task_cls = type(entry.task)
        names = {name: published_names(task_cls, name) for name in result.output_parameters}
        check_publish_collisions(task_cls.name, names)
        values: dict[str, Any] = {}
        outputs: dict[ParamKey, Any] = {}
        owners: dict[ParamKey, str] = {}
        units: dict[ParamKey, str] = {}
        for name, model in result.output_parameters.items():
            checked = _revalidated(name, model)
            _check_fidelity((name, *names[name]), checked.value)
            # Declaration and planned destinations are checked even for a missing value: a
            # drifted or undeclared output is a configuration error either way.
            keys = self._stored_keys(op, entry.target, task_cls, name) if op.update_params else ()
            if checked.value is None:
                continue
            for published in names[name]:
                values[published] = checked.value
            for key in keys:
                if key in owners:
                    raise ValueError(
                        f"outputs {owners[key]!r} and {name!r} of {task_cls.name} both "
                        f"resolve to {key!r} on {entry.target}"
                    )
                owners[key] = name
                outputs[key] = checked.value
                units[key] = str(model.unit)
        return _Accepted(result, values, outputs, units)

    @staticmethod
    def _stored_keys(
        op: TaskRun, target: str, task_cls: type[BaseTask], name: str
    ) -> tuple[ParamKey, ...]:
        """The store keys output ``name`` writes on ``target``; raises when the output is
        undeclared or its declaration no longer matches what the plan expects of it."""
        if name not in task_cls.output_spec:
            raise ValueError(
                f"{task_cls.name} returned output {name!r}, which its output_spec does not "
                "declare: declare it, or call the task with update_params=False"
            )
        keys = tuple(
            key for ref in output_refs(task_cls, name) for key in resolve_param(target, ref)
        )
        drift = "the task's output declaration changed after the plan was built; rebuild the plan"
        if op.output_writes:
            planned = dict(op.output_writes)
            if name not in planned:
                raise ValueError(f"{op.op_id} was not planned to store output {name!r}: {drift}")
            if keys != planned[name]:
                raise ValueError(
                    f"{task_cls.name} output {name!r} now publishes to {list(keys)}, but "
                    f"{op.op_id} was planned to write {list(planned[name])}: {drift}"
                )
            return keys
        unplanned = sorted(key for key in keys if key not in op.writes)
        if unplanned:
            raise ValueError(
                f"{task_cls.name} output {name!r} publishes to {unplanned}, which {op.op_id} "
                f"was not planned to write: {drift}"
            )
        return keys

    def _analyze(self, ctx: _Run, pending: dict[str, _Measured]) -> None:
        """Analyze and commit every op of the batch that left its hardware phase."""
        engine, at = ctx.engine, ctx.at
        while started := engine.start_analyses(at()):
            for op in started:
                entry = pending.pop(op.op_id)
                try:
                    accepted = self._accepted(op, entry)
                    task_id = self._new_task_id(op)
                except Exception as err:
                    engine.finish_analyze(op.op_id, at(), outcome="failed")
                    self._error(ctx, op, f"analysis failed: {err!r}")
                    continue
                ctx.measured[op.op_id] = accepted.values
                engine.finish_analyze(op.op_id, at(), outputs=accepted.outputs)
                when = at()
                persist = (
                    partial(self._persist, op, entry, accepted, task_id, when)
                    if self.commit_sink is not None
                    else None
                )
                if not engine.commit(op.op_id, when, persist=persist, task_id=task_id):
                    status = engine.status(op.op_id)
                    if status in _UNSUCCESSFUL:
                        reason = engine.failure_reason(op.op_id)
                        self._error(ctx, op, reason, ambiguous=status == "ambiguous")
                    continue
                self.units.update(accepted.units)
                remember(
                    self._task_results,
                    task_id,
                    copy.deepcopy(entry.task_result),
                    self.max_cached_task_results,
                )
                committed = MappingProxyType(dict(accepted.outputs))
                for observer in self.observers:
                    # Each observer gets its own copy: one that edits the result (to save a
                    # figure, say) cannot change what the next one receives. The copy is made
                    # inside the observer's error boundary, so it can never stop the run.
                    self._notify_one(
                        ctx,
                        observer,
                        "on_task_result",
                        op,
                        entry.target,
                        _Fresh(partial(_copy_result, accepted.result)),
                        committed,
                        when,
                    )

    def _new_task_id(self, op: TaskRun) -> str:
        """A fresh ID for ``op``'s accepted result, reserved for good: the factory's, else
        the op and this runner's measurement count. Raises before anything is persisted or
        stored when the factory gives an empty ID or one already used."""
        if self.task_id_factory is None:
            # Skip any ID the store already holds (a seeded record may carry one).
            while True:
                self._measurement_seq += 1
                task_id: object = f"{op.op_id}#m{self._measurement_seq}"
                if not self._task_id_taken(task_id):
                    break
        else:
            task_id = self.task_id_factory()
        if not isinstance(task_id, str) or not task_id:
            raise ValueError(f"task_id_factory returned {task_id!r}, not a non-empty str")
        if self._task_id_taken(task_id):
            raise ValueError(
                f"task ID {task_id!r} already names an earlier result or a stored value"
            )
        remember(self._used_task_ids, task_id, None, self.max_task_ids)
        return task_id

    def _task_id_taken(self, task_id: str) -> bool:
        return (
            task_id in self._used_task_ids
            or task_id in self._task_results
            or self.store.has_task_id(task_id)
        )

    def _persist(
        self,
        op: TaskRun,
        entry: _Measured,
        accepted: _Accepted,
        task_id: str,
        now: float,
        committed: Mapping[ParamKey, Any],
    ) -> None:
        sink = self.commit_sink
        if sink is None:
            return
        sink.persist_commit(
            op,
            entry.target,
            _copy_result(accepted.result),
            committed,
            task_id=task_id,
            task_result=copy.deepcopy(entry.task_result),
            now=now,
        )
