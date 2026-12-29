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
  ``validation_error``, an R² at or below the task's threshold, or an output that is a
  bool, not finite, or a string parsing to one fails the op without storing anything.
"""

from __future__ import annotations

import math
import numbers
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Any, cast

from qdash.plugin_sdk import BeforeTaskRunHook, OutputParameterModel, PostProcessResult, RunResult
from qdash.workflow.v2.adapter import output_ref
from qdash.workflow.v2.crosstalk import CrosstalkRule, NoCrosstalk
from qdash.workflow.v2.engine import Engine
from qdash.workflow.v2.model import HardwareProfile, ParamKey
from qdash.workflow.v2.plan import resolve_param
from qdash.workflow.v2.policy import Policy, WavefrontPolicy
from qdash.workflow.v2.state import ParamStore

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.plugin_sdk import BaseBackend, BaseTask, BatchRunner
    from qdash.plugin_sdk.backend import CalibrationDataProvider
    from qdash.workflow.v2.model import Batch, Device, TaskRun
    from qdash.workflow.v2.plan import CalibrationPlan

__all__ = ["RunSummary", "Runner"]

_UNSUCCESSFUL = ("failed", "blocked", "ambiguous")


@dataclass(frozen=True)
class RunSummary:
    """What a :meth:`Runner.run` did.

    ``measured`` holds every accepted output by op and output name, including those of
    calls with ``update_params=False`` that were not stored; ``errors`` says why each failed
    op failed.
    """

    status_counts: Mapping[str, int]
    final_values: Mapping[ParamKey, Any]
    failed_ops: tuple[str, ...]
    quarantined_resources: tuple[str, ...]
    batches_executed: int
    elapsed_s: float
    measured: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    errors: Mapping[str, str] = field(default_factory=dict)


@dataclass
class _Measured:
    task: BaseTask
    runner: BatchRunner | None
    run_result: RunResult
    target: str


class _SnapshotProvider:
    """Serves one batch's admission-bound inputs as stored calibration records."""

    def __init__(self, records: Mapping[str, Mapping[str, Any]]) -> None:
        self._records = records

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


def _is_bool(value: object) -> bool:
    cls = type(value)
    return isinstance(value, bool) or (
        cls.__module__.startswith("numpy") and cls.__name__ in ("bool", "bool_")
    )


def _output_problem(value: object) -> str | None:
    """Why a stored output value is unacceptable, or ``None``.

    Bools (Python or NumPy), non-finite numbers of any numeric type (``float``,
    ``np.floating``, ``Decimal``), numbers that are not real, and strings that parse to a
    non-finite number are refused, as the SDK's ``ParameterModel`` refuses them.
    """
    if value is None:
        return None
    if _is_bool(value):
        return "a bool"
    if isinstance(value, str):
        try:
            parsed = float(value)
        except ValueError:
            return None
        return None if math.isfinite(parsed) else "a string that parses to a non-finite number"
    complex_type = type(value).__module__.startswith("numpy") and "complex" in type(value).__name__
    if complex_type or (isinstance(value, numbers.Complex) and not isinstance(value, numbers.Real)):
        return "not a real number"
    if isinstance(value, numbers.Number | Decimal) or type(value).__module__.startswith("numpy"):
        try:
            numeric = float(cast("Any", value))
        except (TypeError, ValueError, OverflowError):
            return "not a real number"
        return None if math.isfinite(numeric) else "not finite"
    return None


def _revalidated(name: str, model: OutputParameterModel) -> OutputParameterModel:
    """``model`` checked again as the SDK built it: a value or error changed after
    ``accept`` (NaN, a NumPy bool, a Decimal NaN) is refused here."""
    for field_name in ("value", "error"):
        problem = _output_problem(getattr(model, field_name))
        if problem is not None:
            raise ValueError(f"output {name!r} {field_name} is {problem}: {model!r}")
    # A planted non-Python number would only warn on dump; it is validated right here.
    return type(model).model_validate(model.model_dump(warnings=False))


class Runner:
    """Executes plans of plugin tasks on one backend through the V2 engine.

    ``units`` gives the unit of store values seeded before the run; values the runner
    commits carry their output's unit. A runner keeps its quarantine and its clock across
    :meth:`run` calls: a later run never starts before the previous one ended.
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
        clock: Callable[[], float] = time.monotonic,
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
        self.quarantined: set[str] = set()
        self._clock = clock
        self._clock0 = clock()
        self._offset = 0.0
        self.engine: Engine | None = None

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
        engine = Engine(self.device, self.profile, store=self.store, crosstalk=self.crosstalk)
        engine.tracker.quarantined.update(self.quarantined)
        self.engine = engine
        if now is not None and now > self.now():
            self._offset += now - self.now()
        started = self._clock()
        at = self.now
        measured: dict[str, dict[str, Any]] = {}
        errors: dict[str, str] = {}
        executed = 0
        previous = self.backend._calibration_data_provider
        try:
            engine.submit(plan.ops, at())
            while batches := engine.dispatch(self.policy, at(), max_batches=1):
                (batch,) = batches
                self.backend.bind_calibration_data_provider(self._snapshot(engine, batch))
                pending = self._hardware(engine, batch, at, errors)
                if pending is None:
                    continue
                executed += 1
                self._analyze(engine, at, pending, measured, errors)
        finally:
            # Keep the quarantine first: restoring the provider must not be able to lose it.
            self.quarantined = set(engine.tracker.quarantined)
            if previous is not None:
                self.backend.bind_calibration_data_provider(previous)
            else:
                self.backend._calibration_data_provider = None
        statuses = {op.op_id: engine.status(op.op_id) for op in engine.ops()}
        for op_id, status in statuses.items():
            if status in _UNSUCCESSFUL and op_id not in errors:
                errors[op_id] = engine.failure_reason(op_id) or status
        return RunSummary(
            status_counts=engine.counts(),
            final_values=self.store.values(),
            failed_ops=tuple(i for i, s in statuses.items() if s in _UNSUCCESSFUL),
            quarantined_resources=tuple(sorted(engine.tracker.quarantined)),
            batches_executed=executed,
            elapsed_s=self._clock() - started,
            measured=measured,
            errors=errors,
        )

    def _snapshot(self, engine: Engine, batch: Batch) -> CalibrationDataProvider:
        records: dict[str, dict[str, Any]] = {}
        for op in batch.ops:
            for (site, name), value in engine.bound_inputs(op.op_id).items():
                if value is not None:
                    unit = self.units.get((site, name), "")
                    records.setdefault(site, {})[name] = {"value": value, "unit": unit}
        return _SnapshotProvider(records)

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

    def _start(self, ops: tuple[TaskRun, ...]) -> tuple[BaseTask, BatchRunner | None]:
        """Build the task and prepare every target; raises if the batch cannot start.

        The backend's ``BeforeTaskRunHook`` runs last, immediately before measuring.
        """
        backend, first = self.backend, ops[0]
        targets = [op.sites[0] for op in ops]
        task = self._task_cls(first)(
            params={"run": dict(first.run_params), "input": dict(first.input_params)}
        )
        runner: BatchRunner | None = None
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
            runner.prepare_mux_participants({})
        hook = backend.get_capability(BeforeTaskRunHook)
        if hook is not None:
            for target in targets:
                hook.before_task_run(first.task_name, target)
        return task, runner

    def _hardware(
        self, engine: Engine, batch: Batch, at: Callable[[], float], errors: dict[str, str]
    ) -> dict[str, _Measured] | None:
        """Measure ``batch``; ``None`` when the hardware was never touched (the batch was
        refused or withdrawn before measuring), else the ops left to analyze."""
        backend, ops = self.backend, batch.ops
        targets = [op.sites[0] for op in ops]
        op_ids = [op.op_id for op in ops]
        try:
            task, runner = self._start(ops)
        except BaseException as err:
            # Refused before measuring, so the device was not touched: a clean failure.
            for op_id in op_ids:
                errors[op_id] = f"not started: {err!r}"
            engine.finish_hardware(batch.batch_id, at(), failed=op_ids)
            if not isinstance(err, Exception):
                raise
            return None
        if not engine.batch_bound_inputs_valid(batch.batch_id, at()):
            # Preparation outlasted an input, or a newer value replaced the one the batch is
            # bound to: withdraw without measuring. A replaced value spends an attempt.
            engine.cancel(
                batch.batch_id, at(), spend_attempt=engine.batch_inputs_changed(batch.batch_id)
            )
            return None
        try:
            raw_result = (
                runner.run(backend, targets)
                if runner is not None
                else task.run(backend, targets[0])
            )
        except self.clean_errors as err:
            for op_id in op_ids:
                errors[op_id] = f"measurement failed: {err!r}"
            engine.finish_hardware(batch.batch_id, at(), failed=op_ids)
            return {}
        except BaseException as err:
            # The measurement may have left the device in an unknown state, also when it
            # was interrupted: quarantine, then let an interrupt propagate.
            for op_id in op_ids:
                errors[op_id] = f"ambiguous: {err!r}"
            engine.finish_hardware(batch.batch_id, at(), ambiguous=True)
            if not isinstance(err, Exception):
                raise
            return {}
        run_result = _as_run_result(raw_result)
        if run_result is None:
            for op_id in op_ids:
                errors[op_id] = f"measurement returned {type(raw_result).__name__}, not RunResult"
            engine.finish_hardware(batch.batch_id, at(), failed=op_ids)
            return {}
        engine.finish_hardware(batch.batch_id, at())
        return {
            op.op_id: _Measured(task, runner, run_result, target)
            for op, target in zip(ops, targets, strict=True)
        }

    def _postprocess(self, measured: _Measured) -> PostProcessResult:
        backend = self.backend
        if measured.runner is not None:
            result = measured.runner.postprocess(backend, measured.target, measured.run_result)
            if result is not None:
                return result
        return measured.task.postprocess(backend, measured.target, measured.run_result)

    def _accepted(
        self, op: TaskRun, entry: _Measured
    ) -> tuple[dict[str, Any], dict[ParamKey, Any], dict[ParamKey, str]]:
        """Accepted output values by name, the store writes they make, and their units;
        raises when the analysis failed, was rejected, or produced an invalid value."""
        result = self._postprocess(entry)
        if not isinstance(result, PostProcessResult):
            raise TypeError(f"postprocess returned {type(result).__name__}")
        if result.validation_error is not None:
            raise ValueError(f"rejected: {result.validation_error}")
        r2 = result.quality_metrics.get("r2")
        if r2 is not None and entry.task.r2_is_lower_than_threshold(r2):
            raise ValueError(f"R²={r2} is at or below the threshold {entry.task.r2_threshold}")
        values: dict[str, Any] = {}
        for name, model in result.output_parameters.items():
            checked = _revalidated(name, model)
            if checked.value is not None:
                values[name] = checked.value
        outputs: dict[ParamKey, Any] = {}
        units: dict[ParamKey, str] = {}
        for name, value in values.items():
            for key in resolve_param(entry.target, output_ref(type(entry.task), name)):
                if key in op.writes:
                    outputs[key] = value
                    units[key] = str(result.output_parameters[name].unit)
        return values, outputs, units

    def _analyze(
        self,
        engine: Engine,
        at: Callable[[], float],
        pending: dict[str, _Measured],
        measured: dict[str, dict[str, Any]],
        errors: dict[str, str],
    ) -> None:
        """Analyze and commit every op of the batch that left its hardware phase."""
        while started := engine.start_analyses(at()):
            for op in started:
                try:
                    values, outputs, units = self._accepted(op, pending.pop(op.op_id))
                except Exception as err:
                    errors[op.op_id] = f"analysis failed: {err!r}"
                    engine.finish_analyze(op.op_id, at(), outcome="failed")
                    continue
                measured[op.op_id] = values
                engine.finish_analyze(op.op_id, at(), outputs=outputs)
                if engine.commit(op.op_id, at()):
                    self.units.update(units)
