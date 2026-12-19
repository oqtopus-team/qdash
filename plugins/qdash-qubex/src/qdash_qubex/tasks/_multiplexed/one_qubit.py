"""Batch execution of one-qubit tasks that measure several MUXes' qubits at once.

A ``parallel_batch`` chunk runs a qubit-level task once over the active qubits of
every MUX in the chunk. Tasks built on :class:`SimultaneousQubitTask` split those
qubits into measurement groups by their local MUX slot: group ``i`` holds the
qubit at slot ``i`` of every MUX, so each group measures exactly one qubit per MUX
and the qubits of one MUX are never measured together. This grouping belongs to
these batch tasks only; ``parallel_by_round`` orders single-qubit runs into
checkerboard rounds instead. A group larger than the task's
``max_targets_per_acquisition`` is split into several Qubex calls, which bounds
the waveforms one call holds in memory.

A task either drives each group with one multi-target Qubex call
(:meth:`SimultaneousQubitTask.measure_group`) or, when Qubex cannot measure its
targets independently in one call, runs each qubit of the group in turn
(``measures_each_qubit``).

Batch execution skips ``preprocess`` and ``prepare_run``, so each qubit's inputs
are resolved from its own stored calibration (or its re-execution snapshot),
exactly as ``preprocess`` resolves them, in ``prepare_batch_inputs``; the executor
records them on the qubit's result. Every qubit's calibration context is restored
and checked before the first group is measured. A qubit whose inputs or context
cannot be resolved, whose result Qubex left out (a failed fit), or whose group's
call failed on its data fails alone or with its group; the other qubits keep their
results, and the batch does not raise, which would make the caller measure every
qubit again. A cancellation, or an error that left the hardware state unknown,
always ends the batch, however it is wrapped.
"""

from __future__ import annotations

import functools
import logging
import math
from collections.abc import Callable, Generator, Mapping
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Final, TypeVar, cast

from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterModel,
    PostProcessResult,
    RunParameterModel,
    RunResult,
    run_logger,
)
from qdash_qubex.tasks._runtime.batch_errors import CalibrationNoteSaveError, ends_batch
from qdash_qubex.tasks._runtime.parameter_overrides import overridden_control_params
from qdash_qubex.tasks._runtime.quel3_workarounds import (
    guard_quel3_execution,
    managed_modified_frequencies,
)
from qdash_qubex.tasks._runtime.raw_data import extract_qubex_raw_data
from qdash_qubex.tasks.base import QubexTask

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend

logger = logging.getLogger(__name__)

# The most qubits one Qubex call measures. Qubex builds every target's waveforms
# for the whole sweep before it runs, so a call's memory grows with its targets;
# at QuEL-3's 0.4 ns sampling one long coherence sweep takes about 120 MiB a target.
MAX_TARGETS_PER_ACQUISITION: Final = 16
LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION: Final = 8
# A group's Qubex call plus at most one retry without the qubits it got no data for.
_MAX_GROUP_ATTEMPTS: Final = 2


def optional_r2(value: Any) -> float | None:
    """An R² a Qubex result reports, as a float, or ``None`` when it reports none."""
    return None if value is None else float(value)


def _mux_places(backend: Any, qids: list[str]) -> dict[str, tuple[int, int] | None]:
    """Each qid's MUX and local slot, or ``None`` for a qubit outside every MUX.

    The Qubex backend checks the chip's mapping against Qubex's layout; a backend
    without that check, such as the emulator running these tasks, uses Qubex's
    own layout (MUX ``i // 4``, slot ``i % 4``).
    """
    ensure_mapping = getattr(backend, "ensure_mux_mapping_compatible", None)
    if not callable(ensure_mapping):
        return {qid: (int(qid) // 4, int(qid) % 4) for qid in qids}
    mapping = ensure_mapping()
    places: dict[str, tuple[int, int] | None] = {}
    for qid in qids:
        mux_id = mapping.find_mux(qid)
        places[qid] = None if mux_id is None else (mux_id, mapping.slot_of(qid))
    return places


def plan_mux_slot_groups(backend: QubexBackend, qids: list[str]) -> list[list[str]]:
    """Split ``qids`` into groups that are measured together, in run order.

    Group ``i`` holds the qubit at local slot ``i`` of every MUX, ordered by MUX, so
    no two qubits of one MUX are measured together. A MUX with only some of its
    qubits takes part in the groups of those slots. A qubit outside every MUX is
    measured on its own, after the MUX groups, because its neighbors are unknown.
    No qid is dropped.
    """
    places = _mux_places(backend, qids)
    slots: dict[int, list[tuple[int, str]]] = {}
    standalone: list[str] = []
    for qid in qids:
        place = places[qid]
        if place is None:
            standalone.append(qid)
            continue
        mux_id, slot = place
        slots.setdefault(slot, []).append((mux_id, qid))
    groups = [[qid for _, qid in sorted(slots[slot])] for slot in sorted(slots)]
    return [*groups, *([qid] for qid in standalone)]


def split_acquisitions(groups: list[list[str]], max_targets: int) -> list[list[str]]:
    """Split each group into consecutive parts of at most ``max_targets`` qubits.

    Parts of one group are as even as possible and keep its order; a part is a
    subset of its group, so it keeps the group's crosstalk isolation.

    Raises:
        ValueError: If ``max_targets`` is not a positive integer.
    """
    if type(max_targets) is not int or max_targets < 1:
        raise ValueError(f"max_targets must be a positive integer, got {max_targets!r}")
    parts: list[list[str]] = []
    for group in groups:
        if not group:
            continue
        count = math.ceil(len(group) / max_targets)
        size, extra = divmod(len(group), count)
        start = 0
        for index in range(count):
            end = start + size + (1 if index < extra else 0)
            parts.append(group[start:end])
            start = end
    return parts


def has_label(result: Any, label: str) -> bool:
    """Whether a Qubex result whose ``data`` is keyed by target holds ``label``.

    A result without label-keyed ``data`` counts as holding it.
    """
    data = getattr(result, "data", None)
    return not isinstance(data, Mapping) or label in data


@dataclass
class QubitGroupResults:
    """The raw result of a batch: each qid's Qubex result and each skipped qid's reason.

    A qid's result is the result of the multi-target Qubex call that measured its
    group (or a result built for that qid alone), so ``postprocess`` reads it as
    the result of a run of that qid.
    """

    results: dict[str, Any] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)


def label_view(value: Any, label: str, labels: frozenset[str]) -> Any:
    """The part of a multi-target Qubex result that belongs to ``label``.

    Label-keyed mappings, and results whose ``data`` is label-keyed, keep the
    entry of ``label``; a mapping keyed by other targets only contributes nothing.
    Other mappings and sequences are filtered element by element.
    """
    if isinstance(value, Mapping):
        if label in value:
            return value[label]
        if any(key in labels for key in value):
            return None
        return {key: label_view(item, label, labels) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [label_view(item, label, labels) for item in value]
    data = getattr(value, "data", None)
    if isinstance(data, Mapping):
        return label_view(data, label, labels)
    return value


# Bound to the whole method type so the decorated method keeps its parameter names,
# which ``TaskProtocol.postprocess`` takes by keyword.
_Postprocess = TypeVar("_Postprocess", bound=Callable[..., PostProcessResult])


def per_qubit_postprocess(method: _Postprocess) -> _Postprocess:
    """Postprocess one qid of a batch as if it had run alone.

    A batch qid sees its own result and its own resolved inputs; a qid the batch
    skipped fails with the reason it was skipped. A result of a single run passes
    through unchanged.
    """

    @functools.wraps(method)
    def postprocess(
        self: SimultaneousQubitTask,
        backend: QubexBackend,
        execution_id: str,
        run_result: RunResult,
        qid: str,
    ) -> PostProcessResult:
        batch = run_result.raw_result
        if not isinstance(batch, QubitGroupResults):
            return method(self, backend, execution_id, run_result, qid)
        error = batch.errors.get(qid)
        if error is None and qid not in batch.results:
            error = f"{self.name} produced no result for qid {qid}"
        if error is not None:
            return PostProcessResult(output_parameters={}, validation_error=error)
        single = RunResult(raw_result=batch.results[qid], r2=run_result.r2)
        # A note save here follows the batch's measurement, as in ``batch_run``.
        with self._batch_scope(), self.qubit_inputs(qid):
            try:
                return method(self, backend, execution_id, single, qid)
            except (KeyError, IndexError) as missing:
                if ends_batch(missing):
                    raise
                # A part of the qid's result Qubex left out fails only this qid.
                return PostProcessResult(
                    output_parameters={},
                    validation_error=(
                        f"{self.name} result for {batch.labels[qid]} lacks {missing!r}"
                    ),
                )

    return cast("_Postprocess", postprocess)


def _qids_lacking_data(error: Exception, qids: list[str], labels: Mapping[str, str]) -> set[str]:
    """The qids whose label a ``KeyError`` from their group's Qubex call names.

    Qubex reads each target's data by its label, so such a ``KeyError`` means it
    got no data for that target.
    """
    if not isinstance(error, KeyError) or not error.args:
        return set()
    return {qid for qid in qids if labels[qid] == error.args[0]}


class SimultaneousQubitTask(QubexTask):
    """A Qubex one-qubit task whose ``batch_run`` measures MUX groups together.

    A subclass either implements :meth:`measure_group`, which measures one group
    of qubits with one multi-target Qubex call and returns each qid's result, or
    sets ``measures_each_qubit`` to run each qubit of a group in turn. It
    decorates its ``postprocess`` with :func:`per_qubit_postprocess`.
    """

    # Whether ``run`` reports an R² per qid; a batch then reports one for each qid too.
    batch_reports_r2: ClassVar[bool] = True
    # Run each qubit of a group on its own with ``run``, for a task whose Qubex
    # routine cannot measure its targets independently in one call.
    measures_each_qubit: ClassVar[bool] = False
    max_targets_per_acquisition: ClassVar[int] = MAX_TARGETS_PER_ACQUISITION
    # The Qubex ``Experiment`` attribute holding the calibrated pulse each qubit's
    # group sequence repeats; a qubit without one fails before any measurement.
    group_pulse: ClassVar[str | None] = None

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._batch_inputs: dict[str, dict[str, InputParameterModel]] = {}
        # Inputs ``prepare_batch_inputs`` resolved, and why it could not, by qid.
        self._prepared_inputs: dict[str, dict[str, InputParameterModel]] = {}
        self._input_errors: dict[str, str] = {}
        # Each qid's run parameters as recorded for it, which a re-execution may
        # take from that qid's own snapshot.
        self._prepared_runs: dict[str, dict[str, RunParameterModel]] = {}
        self._batch_runs: dict[str, dict[str, RunParameterModel]] = {}
        # Set while ``batch_run`` runs or a batch result is postprocessed, when
        # every note save follows a measurement.
        self._in_batch = False

    def measure_group(self, backend: QubexBackend, qids: list[str]) -> dict[str, Any]:
        """Measure ``qids`` together and return each qid's raw result."""
        raise NotImplementedError

    def group_r2(self, backend: QubexBackend, qid: str, result: Any) -> float | None:
        """``qid``'s R² in its group result, as ``run`` reports it."""
        label = self.get_qubit_label(backend, qid)
        return optional_r2(result.data[label].r2)

    def missing_result(self, backend: QubexBackend, qid: str, result: Any) -> str | None:
        """Why ``qid``'s group result holds nothing of it, or ``None`` when it does.

        Qubex leaves a target whose fit failed out of a multi-target result.
        """
        label = self.get_qubit_label(backend, qid)
        return None if has_label(result, label) else f"Qubex returned no result for {label}"

    def save_after_batch(self, backend: QubexBackend, r2: Mapping[str, float | None]) -> None:
        """Save the calibration note once after the batch, as ``run`` saves it."""
        self.save_calibration(backend)

    @override
    def save_calibration(self, backend: QubexBackend) -> None:
        """Save the calibration note; in a batch, a failed write never re-measures.

        Within ``batch_run`` and the postprocessing of a batch result every save
        follows a completed measurement: ``save_after_batch``, the save at the end
        of each ``run`` of a qubit measured on its own, and a save in
        ``postprocess``. A failed write (``OSError``) then becomes
        :class:`CalibrationNoteSaveError`, which QDash does not retry MUX by MUX.
        A single run and its postprocessing keep the error as raised.
        """
        if not self._in_batch:
            super().save_calibration(backend)
            return
        try:
            super().save_calibration(backend)
        except OSError as error:
            raise CalibrationNoteSaveError(
                f"{self.name} measured its batch but could not save the calibration note: {error}"
            ) from error

    def input_value(self, qid: str, name: str) -> Any:
        """A batch qid's resolved input value."""
        return self._batch_inputs[qid][name].value

    def check_qubit(self, backend: QubexBackend, qid: str) -> None:
        """Reject a qubit before any group is measured.

        Runs with the qubit's inputs in place and its calibration context restored.
        The default requires the ``group_pulse`` of the qubit, when one is set.

        Raises:
            ValueError: If the qubit cannot be measured.
        """
        if self.group_pulse is None:
            return
        label = self.get_qubit_label(backend, qid)
        try:
            getattr(self.get_experiment(backend), self.group_pulse)[label]
        except KeyError as missing:
            raise ValueError(f"no calibrated {self.group_pulse} for {label}") from missing

    def apply_input_amplitudes(
        self, backend: QubexBackend, qids: list[str], names: tuple[str, ...]
    ) -> list[str]:
        """Write each qubit's input amplitudes into the Qubex params, as ``run`` does.

        Returns the qubit labels of ``qids`` in order.
        """
        exp = self.get_experiment(backend)
        labels = [self.get_qubit_label(backend, qid) for qid in qids]
        for qid, label in zip(qids, labels, strict=True):
            for name in names:
                getattr(exp.params, name)[label] = self.input_value(qid, name)
        return labels

    def repeat_pulse_group(self, backend: QubexBackend, qids: list[str]) -> dict[str, Any]:
        """Repeat each qubit's calibrated ``group_pulse`` in one sequence, as ``run`` does."""
        if self.group_pulse is None:
            raise NotImplementedError(f"{self.name} sets no group_pulse")
        exp = self.get_experiment(backend)
        labels = self.apply_input_amplitudes(backend, qids, ("readout_amplitude",))
        pulses = getattr(exp, self.group_pulse)
        result = exp.repeat_sequence(
            sequence={label: pulses[label] for label in labels},
            repetitions=self.run_parameters["repetitions"].get_value(),
            n_shots=self.run_parameters["shots"].get_value(),
            shot_interval=self.run_parameters["interval"].get_value(),
        )
        return dict.fromkeys(qids, result)

    @contextmanager
    def qubit_inputs(self, qid: str) -> Generator[None, None, None]:
        """Let single-qubit code read ``qid``'s batch inputs and run parameters.

        The shared ones are restored afterwards.
        """
        shared, shared_runs = self.input_parameters, self.run_parameters
        self.input_parameters = self._batch_inputs.get(qid, shared)
        self.run_parameters = self._batch_runs.get(qid, shared_runs)
        try:
            yield
        finally:
            self.input_parameters, self.run_parameters = shared, shared_runs

    @contextmanager
    def _group_run_parameters(self, qids: list[str]) -> Generator[None, None, None]:
        """Let a group call read the run parameters its qids share."""
        shared = self.run_parameters
        self.run_parameters = self._batch_runs.get(qids[0], shared)
        try:
            yield
        finally:
            self.run_parameters = shared

    def _run_parameter_key(self, qid: str) -> str:
        runs = self._batch_runs.get(qid, self.run_parameters)
        return repr(sorted((name, model.model_dump()) for name, model in runs.items()))

    def _split_by_run_parameters(self, qids: list[str]) -> list[list[str]]:
        """``qids`` in parts whose qids share their run parameters, in order.

        A re-execution replays each qid's own snapshot, so qids of one group may
        have been recorded with different shots or sweeps; each part is measured
        with the run parameters recorded for its qids.
        """
        parts: dict[str, list[str]] = {}
        for qid in qids:
            parts.setdefault(self._run_parameter_key(qid), []).append(qid)
        return list(parts.values())

    @override
    def resolve_run_parameters(self, backend: QubexBackend, qid: str) -> None:
        """Resolve ``qid``'s run parameters and keep them as they are recorded for it."""
        super().resolve_run_parameters(backend, qid)
        self._prepared_runs[qid] = {
            name: model.model_copy(deep=True) for name, model in self.run_parameters.items()
        }

    @override
    def prepare_batch_inputs(self, backend: QubexBackend, qid: str) -> None:
        """Resolve ``qid``'s inputs before its run parameters are recorded.

        The executor calls this right after it applies ``qid``'s snapshot, so a
        re-execution resolves the qid's own snapshot inputs, never current values.
        A qid whose inputs cannot be resolved fails in ``batch_run``.
        """
        self._input_errors.pop(qid, None)
        try:
            self._prepared_inputs[qid] = self._resolve_qubit_inputs(backend, qid)
        except ValueError as error:
            if ends_batch(error):
                raise
            self._prepared_inputs.pop(qid, None)
            self._input_errors[qid] = str(error)

    def batch_input_parameters(self, qid: str) -> dict[str, InputParameterModel] | None:
        """The inputs ``prepare_batch_inputs`` resolved for ``qid``, for its result record."""
        return self._prepared_inputs.get(qid)

    def _resolve_qubit_inputs(
        self, backend: QubexBackend, qid: str
    ) -> dict[str, InputParameterModel]:
        """Resolve ``qid``'s inputs as a run of it would.

        A fresh execution resolves them from the qid's stored calibration; a
        re-execution starts from the snapshot inputs applied for the qid, which
        ``preprocess`` then leaves as they are.

        Raises:
            ValueError: If a task check in ``preprocess`` fails, or an input is
                missing or out of bounds.
        """
        shared = self.input_parameters
        declarations = type(self).input_spec
        if self.input_parameters_from_snapshot:
            self.input_parameters = {
                name: model.model_copy(deep=True) for name, model in shared.items()
            }
        else:
            self.input_parameters = {
                name: spec.create_model() for name, spec in declarations.items()
            }
        try:
            self.preprocess(backend, qid)
            for name, declaration in declarations.items():
                declaration.validate_effective_value(name, self.input_parameters[name].value)
            return self.input_parameters
        finally:
            self.input_parameters = shared

    def _prepare_group(
        self, backend: QubexBackend, group: list[str], errors: dict[str, str]
    ) -> list[str]:
        """Restore each qubit's calibration context; a qubit that cannot is skipped."""
        ready: list[str] = []
        for qid in group:
            try:
                with self.qubit_inputs(qid):
                    self.prepare_run(backend, qid)
                    self.check_qubit(backend, qid)
            except ValueError as error:
                if ends_batch(error):
                    raise
                errors[qid] = f"{self.name} context for qid {qid}: {error}"
                run_logger(logger).error(errors[qid])
                continue
            ready.append(qid)
        return ready

    def _take_batch_inputs(self, backend: QubexBackend, batch: QubitGroupResults) -> None:
        """Collect each qid's resolved inputs; a qid without them fails.

        A qid ``prepare_batch_inputs`` did not see, as when ``batch_run`` is called
        directly, is resolved here, unless its inputs come from a snapshot, which
        only the executor applies per qid.
        """
        prepared, input_errors = self._prepared_inputs, self._input_errors
        self._batch_inputs = {}
        self._batch_runs = {
            qid: runs for qid, runs in self._prepared_runs.items() if qid in batch.labels
        }
        for qid in batch.labels:
            error = input_errors.get(qid)
            if error is None and qid in prepared:
                self._batch_inputs[qid] = prepared[qid]
                continue
            if error is None and self.input_parameters_from_snapshot:
                error = "its snapshot inputs were not applied before the batch"
            if error is None:
                try:
                    self._batch_inputs[qid] = self._resolve_qubit_inputs(backend, qid)
                    continue
                except ValueError as resolve_error:
                    if ends_batch(resolve_error):
                        raise
                    error = str(resolve_error)
            batch.errors[qid] = f"{self.name} inputs for {batch.labels[qid]}: {error}"
            run_logger(logger).error(batch.errors[qid])

    def _guard(self, backend: QubexBackend, labels: object) -> AbstractContextManager[None]:
        """:func:`guard_quel3_execution` for a measurement of ``labels``."""
        return guard_quel3_execution(f"{self.name} of {labels}", owner=self.get_experiment(backend))

    @override
    def batch_run(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        """Measure ``qids`` group by group, each qubit from its own stored calibration.

        Groups come from :func:`plan_mux_slot_groups`, split by
        ``max_targets_per_acquisition``. Every qubit of every group is prepared and
        checked before the first group is measured, so a qubit missing a
        prerequisite fails up front instead of failing the batch midway. Each
        group runs under :func:`guard_quel3_execution`, so a hardware state error
        ends the batch, as does a cancellation. A qubit the measurement left
        without a result fails alone; a group whose call failed on its data
        (a ``KeyError``, ``IndexError`` or ``ValueError``) fails with its qubits
        only, and the groups already measured keep their results.
        """
        with self._batch_scope():
            return self._run_groups(backend, qids)

    @contextmanager
    def _batch_scope(self) -> Generator[None, None, None]:
        """Mark note saves as following a batch measurement, restoring the previous state."""
        previous, self._in_batch = self._in_batch, True
        try:
            yield
        finally:
            self._in_batch = previous

    def _run_groups(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        batch = QubitGroupResults(labels={qid: self.get_qubit_label(backend, qid) for qid in qids})
        self._take_batch_inputs(backend, batch)
        self._prepared_inputs, self._input_errors, self._prepared_runs = {}, {}, {}

        r2: dict[str, float | None] = {}
        groups = split_acquisitions(
            plan_mux_slot_groups(backend, list(self._batch_inputs)),
            self.max_targets_per_acquisition,
        )
        ready_groups = [self._prepare_group(backend, group, batch.errors) for group in groups]
        for ready in ready_groups:
            if not ready:
                continue
            if self.measures_each_qubit:
                labels = [batch.labels[qid] for qid in ready]
                run_logger(logger).info(f"[batch_run] {self.name} measuring {labels} in turn")
                self._measure_each(backend, ready, batch, r2)
                continue
            for part in self._split_by_run_parameters(ready):
                with self._group_run_parameters(part):
                    self._measure_together(backend, part, batch, r2)
        # ``run`` saves the note itself when each qubit runs on its own.
        if batch.results and not self.measures_each_qubit:
            self.save_after_batch(backend, r2)
        return RunResult(raw_result=batch, r2=r2 if self.batch_reports_r2 else None)

    def _measure_together(
        self,
        backend: QubexBackend,
        qids: list[str],
        batch: QubitGroupResults,
        r2: dict[str, float | None],
    ) -> None:
        """Measure one group with one Qubex call and keep each qubit's result.

        A call that fails on its data (``KeyError``, ``IndexError``, ``ValueError``)
        measured nothing usable. When Qubex names a qubit of the group it got no
        data for, that qubit fails and the rest of the group is measured once more
        without it; a group is retried at most once, so a failing retry fails its
        remaining qubits. Any other such failure fails the whole group. Groups
        measured before keep their results either way.
        """
        pending = list(qids)
        for attempt in range(_MAX_GROUP_ATTEMPTS):
            labels = [batch.labels[qid] for qid in pending]
            run_logger(logger).info(f"[batch_run] {self.name} measuring {labels} together")
            try:
                with self._guard(backend, labels):
                    measured = self.measure_group(backend, pending)
            except (KeyError, IndexError, ValueError) as error:
                if ends_batch(error):
                    raise
                retry = attempt + 1 < _MAX_GROUP_ATTEMPTS
                lacking = _qids_lacking_data(error, pending, batch.labels) if retry else set()
                for qid in lacking or pending:
                    self._fail_qubit(batch, qid, f"its group's measurement failed: {error!r}")
                pending = [qid for qid in pending if qid not in lacking] if lacking else []
                if not pending:
                    return
                continue
            for qid in pending:
                self._accept_group_result(backend, qid, measured.get(qid), batch, r2)
            return

    def _fail_qubit(self, batch: QubitGroupResults, qid: str, reason: str) -> None:
        batch.errors[qid] = f"{self.name} of {batch.labels[qid]}: {reason}"
        run_logger(logger).error(batch.errors[qid])

    def _accept_group_result(
        self,
        backend: QubexBackend,
        qid: str,
        result: Any,
        batch: QubitGroupResults,
        r2: dict[str, float | None],
    ) -> None:
        """Keep ``qid``'s part of its group result, or fail ``qid`` when it has none."""
        if result is None:
            self._fail_qubit(batch, qid, "the measurement returned no result")
            return
        try:
            reason = self.missing_result(backend, qid, result)
            value = (
                self.group_r2(backend, qid, result)
                if reason is None and self.batch_reports_r2
                else None
            )
        except (KeyError, IndexError) as missing:
            if ends_batch(missing):
                raise
            reason = f"Qubex returned no result for {missing!r}"
            value = None
        if reason is None:
            reason = self._persist_qubit_result(backend, qid, result)
        if reason is not None:
            self._fail_qubit(batch, qid, reason)
            return
        batch.results[qid] = result
        if self.batch_reports_r2:
            r2[qid] = value

    def persist_qubit_result(self, backend: QubexBackend, qid: str, result: Any) -> None:
        """Save what ``qid``'s accepted group result leaves outside QDash, such as a file.

        Runs once the measurement is over; the default saves nothing. Any error
        it raises fails only ``qid``.
        """

    def _persist_qubit_result(self, backend: QubexBackend, qid: str, result: Any) -> str | None:
        """Why ``qid``'s result could not be saved, or ``None`` once it is.

        The hardware has already been measured, so a failed save, whatever its
        error, must never make the caller measure again.
        """
        try:
            self.persist_qubit_result(backend, qid, result)
        except Exception as error:
            if ends_batch(error):
                raise
            return f"its result could not be saved: {error}"
        return None

    def _measure_each(
        self,
        backend: QubexBackend,
        qids: list[str],
        batch: QubitGroupResults,
        r2: dict[str, float | None],
    ) -> None:
        """Run each of ``qids`` on its own, as a run of that qid would.

        A qubit whose run fails as a run of it alone would (a context check, a
        failed fit, a result without it) fails alone; a hardware state error, which
        :func:`guard_quel3_execution` raises, ends the batch.
        """
        for qid in qids:
            with self.qubit_inputs(qid):
                try:
                    with self._guard(backend, batch.labels[qid]):
                        run_result = self.run(backend, qid)
                except (KeyError, IndexError) as missing:
                    if ends_batch(missing):
                        raise
                    self._fail_qubit(batch, qid, f"Qubex returned no result for {missing!r}")
                    continue
                except ValueError as error:
                    if ends_batch(error):
                        raise
                    self._fail_qubit(batch, qid, str(error))
                    continue
            batch.results[qid] = run_result.raw_result
            if self.batch_reports_r2:
                r2[qid] = optional_r2((run_result.r2 or {}).get(qid))

    @override
    def extract_batch_raw_data(
        self, backend: QubexBackend, run_result: RunResult, qids: list[str]
    ) -> dict[str, list[Any]]:
        """Each qid's NetCDF artifacts from the part of its group result that is its own."""
        batch = run_result.raw_result
        if not isinstance(batch, QubitGroupResults):
            return super().extract_batch_raw_data(backend, run_result, qids)
        labels = frozenset(batch.labels.values())
        return {
            qid: (
                extract_qubex_raw_data(label_view(batch.results[qid], batch.labels[qid], labels))
                if qid in batch.results
                else []
            )
            for qid in qids
        }

    def frequency_overrides(self, backend: QubexBackend, qids: list[str]) -> dict[str, float]:
        """The control frequencies that differ from Qubex's, by qubit label.

        ``run`` applies a stored control_frequency that differs from the Qubex
        default with ``modified_frequencies``; a group applies its qubits' at once.
        """
        overrides: dict[str, float] = {}
        for qid in qids:
            with self.qubit_inputs(qid):
                if self._is_frequency_overridden(backend, qid):
                    label = self.get_qubit_label(backend, qid)
                    overrides[label] = self._get_calibration_value("control_frequency")
        return overrides

    @contextmanager
    def group_frequency_overrides(
        self, backend: QubexBackend, qids: list[str]
    ) -> Generator[None, None, None]:
        """Apply every group qubit's control frequency override, as ``run`` applies one."""
        overrides = self.frequency_overrides(backend, qids)
        if not overrides:
            yield
            return
        with managed_modified_frequencies(
            self.get_experiment(backend),
            overrides,
            context=f"control frequency overrides of {sorted(overrides)}",
        ):
            yield

    @contextmanager
    def group_parameter_overrides(
        self, backend: QubexBackend, qids: list[str]
    ) -> Generator[None, None, None]:
        """Apply each qubit's amplitudes and control frequency, as ``_apply_parameter_overrides``."""
        exp = self.get_experiment(backend)
        with ExitStack() as stack:
            for qid in qids:
                with self.qubit_inputs(qid):
                    readout = (
                        self._get_calibration_value("readout_amplitude")
                        if "readout_amplitude" in self.input_parameters
                        else None
                    )
                    control = (
                        self._get_calibration_value("control_amplitude")
                        if "control_amplitude" in self.input_parameters
                        else None
                    )
                stack.enter_context(
                    overridden_control_params(
                        exp,
                        self.get_qubit_label(backend, qid),
                        readout_amplitude=readout,
                        control_amplitude=control,
                        control_frequency=None,
                    )
                )
            stack.enter_context(self.group_frequency_overrides(backend, qids))
            yield
