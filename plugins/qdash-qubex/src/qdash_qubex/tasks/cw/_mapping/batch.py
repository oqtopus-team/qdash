"""Multi-MUX batch measurement of CheckResonatorQubitMapping.

A ``parallel_batch`` chunk hands the task one representative per MUX. Each MUX
is prepared as in a single run (``MuxMappingPlan``); with multiplexed readout,
the initial few-power sweep then runs for every MUX at once, one local MUX slot
at a time: slot 0 of every MUX, then slot 1, and so on. Each point drives the
slot's qubit of every MUX and reads out that MUX's readout-band group in one
``execute()``, so N MUXes cost about as much hardware time as one. The per-MUX
retries (lower readout power, lower drive powers, single-pair fallback) then run
on that MUX alone from the shared initial grid, exactly as in a single run.

The joint sweep is the multi-drive form of the temporary QDash-side shim
``multiplexed_qubit_spectroscopy`` in ``_multiplexed/sweep.py`` and uses the same
low-level Qubex APIs; remove or upstream them together.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np
from qxpulse import FlatTop, Gaussian, PulseSchedule

from qdash.plugin_sdk import run_logger
from qdash_qubex.tasks._multiplexed.sweep import (
    DEFAULT_QUBIT_FREQUENCY_SCAN_GAUSSIAN_DURATION,
    DEFAULT_QUBIT_FREQUENCY_SCAN_GAUSSIAN_SIGMA,
    DEFAULT_QUBIT_FREQUENCY_SCAN_INTERVAL,
    DEFAULT_QUBIT_FREQUENCY_SCAN_READOUT_DURATION,
    DEFAULT_QUBIT_FREQUENCY_SCAN_READOUT_RAMPTIME,
    DEFAULT_QUBIT_FREQUENCY_SCAN_SHOTS,
    DEFAULT_QUBIT_FREQUENCY_SCAN_SUBRANGE_WIDTH_GHZ,
    MultiplexedReadout,
    centered_readout_group,
)
from qdash_qubex.tasks._runtime.quel3_workarounds import (
    guard_quel3_execution,
    managed_modified_frequencies,
    managed_sweep_configuration,
    quel3_sweep_ports_workaround,
)
from qdash_qubex.tasks.cw._mapping.measurement import record_pair_trace

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence

    from qdash_qubex.analysis.spectroscopy import (
        ResonatorCandidate,
        ResonatorQubitMappingResult,
    )
    from qdash_qubex.tasks.cw._mapping.candidates import ReadoutGroups
    from qdash_qubex.tasks.cw._mapping.measurement import GridMeasurement, MappingSweep
    from qdash_qubex.tasks.cw._mapping.readout_retry import TracesByPower
    from qdash_qubex.tasks.cw._mapping.settings import MappingSettings

logger = logging.getLogger(__name__)

MUX_TARGETS_KEY = "qdash_mux_targets"
"""Envelope key mapping each MUX key to the label its result is stored under."""
MUX_ERRORS_KEY = "qdash_mux_errors"
"""Envelope key mapping a MUX key to why that MUX could not be measured."""


@dataclass(frozen=True)
class MuxMappingPlan:
    """One MUX prepared for measurement, as a single run prepares it."""

    qid: str
    """The representative qid the batch was called with."""
    label: str
    """Qubit label of ``qid``; the envelope stores the MUX's result under it."""
    mux_key: str
    mux_qids: list[str]
    settings: MappingSettings
    candidates: list[ResonatorCandidate]
    retained: dict[str, float | None]
    withhold: Callable[[ResonatorQubitMappingResult], dict[str, str]]
    sweep: MappingSweep
    readout_groups: ReadoutGroups | None


def is_envelope(raw: Any) -> bool:
    """Whether ``raw`` is a multi-MUX batch result rather than one MUX's result."""
    return isinstance(raw, Mapping) and MUX_TARGETS_KEY in raw


def envelope(
    results: Mapping[str, tuple[str, dict[str, Any]]], errors: Mapping[str, str]
) -> dict[str, Any]:
    """Multi-MUX batch result from ``{mux_key: (label, raw)}`` and per-MUX errors."""
    raw: dict[str, Any] = dict(results.values())
    raw[MUX_TARGETS_KEY] = {mux_key: label for mux_key, (label, _raw) in results.items()}
    if errors:
        raw[MUX_ERRORS_KEY] = dict(errors)
    return raw


def mux_raw_result(raw: Mapping[str, Any], mux_key: str) -> dict[str, Any]:
    """The single-MUX result of ``mux_key`` inside a batch envelope.

    Raises:
        ValueError: When the MUX failed before measuring or is not in the batch,
            so the caller records the qid as failed.
    """
    error = raw.get(MUX_ERRORS_KEY, {}).get(mux_key)
    if error is not None:
        raise ValueError(error)
    label = raw[MUX_TARGETS_KEY].get(mux_key)
    if label is None or label not in raw:
        raise ValueError(f"MUX {mux_key} was not measured in this batch")
    return raw[label]


def mux_raw_results(raw: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every single-MUX result in ``raw``: itself, or each MUX of a batch envelope."""
    if not is_envelope(raw):
        return [dict(raw)]
    return [raw[label] for label in raw[MUX_TARGETS_KEY].values() if label in raw]


def batch_artifacts(
    raw: Mapping[str, Any],
    qids: Sequence[str],
    mux_key_of: Callable[[str], str],
    artifacts_of: Callable[[Mapping[str, Any]], list[Any]],
) -> dict[str, list[Any]]:
    """Each MUX's artifacts under the first of ``qids`` in that MUX; other qids get none.

    A result that is not an envelope belongs to one MUX, so the first qid takes it.
    A MUX that failed before measuring saves nothing.
    """
    artifacts: dict[str, list[Any]] = {qid: [] for qid in qids}
    if not is_envelope(raw):
        if qids:
            artifacts[qids[0]] = artifacts_of(raw)
        return artifacts
    claimed: set[str] = set()
    for qid in qids:
        mux_key = mux_key_of(qid)
        if mux_key in claimed:
            continue
        claimed.add(mux_key)
        label = raw[MUX_TARGETS_KEY].get(mux_key)
        if label is not None and label in raw:
            artifacts[qid] = artifacts_of(raw[label])
    return artifacts


@contextmanager
def swapped_parameters(
    parameters: dict[str, Any], replacements: Mapping[str, Any]
) -> Generator[None, None, None]:
    """Put ``replacements`` into ``parameters`` inside the block and restore them after."""
    saved = {name: parameters.get(name) for name in replacements}
    parameters.update(replacements)
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                parameters.pop(name, None)
            else:
                parameters[name] = value


def measure_mux_batch(
    exp: Any,
    qid_by_mux: Mapping[str, str],
    prepare: Callable[[str], MuxMappingPlan],
    measure: Callable[[MuxMappingPlan, GridMeasurement | None], dict[str, Any]],
    task_name: str,
) -> dict[str, Any]:
    """Prepare and measure the MUX of each representative; the batch envelope.

    A MUX whose preparation raises ``ValueError`` (for example too few
    candidates) is recorded under ``MUX_ERRORS_KEY`` and fails only its own
    qubits. Every other error, a ``Quel3PortRestoreError`` above all, propagates.
    """
    plans: list[MuxMappingPlan] = []
    errors: dict[str, str] = {}
    for mux_key, qid in qid_by_mux.items():
        try:
            plans.append(prepare(qid))
        except ValueError as error:
            run_logger(logger).error(f"[{task_name}] MUX {mux_key} (qid={qid}): {error}")
            errors[mux_key] = str(error)
    initial = joint_initial_measurements(exp, plans)
    if initial is None and len(plans) > 1:
        run_logger(logger).info(
            f"[{task_name}] measuring {len(plans)} MUXes one after another: "
            f"{joint_sweep_blocker(exp, plans) or 'their drive sweeps do not line up'}"
        )
    elif initial is not None:
        run_logger(logger).info(
            f"[{task_name}] sweeping MUXes {[plan.mux_key for plan in plans]} together, "
            "one local slot at a time"
        )
    results = {
        plan.mux_key: (
            plan.label,
            measure(plan, None if initial is None else initial[plan.mux_key]),
        )
        for plan in plans
    }
    return envelope(results, errors)


def supports_joint_mapping_sweep(exp: Any) -> bool:
    """Whether ``exp`` provides the Qubex primitives the joint multi-MUX sweep uses.

    The class is inspected first, so a ``MagicMock`` experiment, which answers
    every attribute, measures each MUX on its own.
    """
    if not callable(getattr(type(exp), "qubit_spectroscopy", None)):
        return False
    ctx = getattr(exp, "ctx", None)
    system_manager = getattr(ctx, "system_manager", None)
    measurement = getattr(ctx, "measurement", None)
    return (
        callable(getattr(system_manager, "plan_frequency_sweep", None))
        and callable(getattr(system_manager, "modified_sweep_configuration", None))
        and callable(getattr(ctx, "modified_frequencies", None))
        and callable(getattr(measurement, "execute", None))
    )


def joint_sweep_blocker(exp: Any, plans: Sequence[MuxMappingPlan]) -> str | None:
    """Why ``plans`` cannot share the initial sweep, or ``None`` when they can.

    Drive-plan alignment is checked later, once Qubex has planned the sweeps.
    """
    if len(plans) < 2:
        return "fewer than two MUXes"
    if any(plan.readout_groups is None for plan in plans):
        return "multiplex_readout is off"
    if not supports_joint_mapping_sweep(exp):
        return "the experiment lacks the low-level Qubex sweep primitives"
    powers = plans[0].settings.powers
    if any(
        plan.settings.powers.shape != powers.shape or not np.allclose(plan.settings.powers, powers)
        for plan in plans
    ):
        return "the MUXes use different drive powers"
    sweeps = [plan.sweep for plan in plans]
    first = sweeps[0]
    if any(
        (sweep.shots, sweep.interval, sweep.simultaneous_drive)
        != (first.shots, first.interval, first.simultaneous_drive)
        for sweep in sweeps
    ):
        return "the MUXes use different shot settings"
    return None


def _drive_frequencies(exp: Any, label: str, frequency_range: Any) -> np.ndarray:
    """``frequency_range`` as an array, or ``label``'s control box default band."""
    if frequency_range is None:
        box = exp.ctx.experiment_system.get_control_box_for_qubit(label)
        start, stop, step = box.traits.default_control_frequency_range
        return np.arange(start, stop, step)
    return np.asarray(frequency_range, dtype=float).ravel()


def _segment_layout(plan: Sequence[Any]) -> tuple[int, ...]:
    return tuple(len(segment.values) for segment in plan)


@dataclass(frozen=True)
class _Participant:
    """One MUX's driven qubit and readout group in one joint measurement."""

    mux_key: str
    label: str
    group: list[tuple[ResonatorCandidate, MultiplexedReadout]]
    drive_plan: Sequence[Any]


def joint_initial_measurements(
    exp: Any, plans: Sequence[MuxMappingPlan]
) -> dict[str, GridMeasurement] | None:
    """Sweep every MUX's initial grid together, one local slot at a time.

    Returns one ``GridMeasurement`` per MUX key that replays the joint sweep at
    the settings' powers, or ``None`` when the MUXes cannot share it (see
    ``joint_sweep_blocker``, or drive plans whose segments do not line up point
    for point); the caller then measures each MUX on its own.

    A ``Quel3PortRestoreError`` from the port workaround propagates: the swept
    ports are in an unknown state and the batch must abort.
    """
    if joint_sweep_blocker(exp, plans) is not None:
        return None
    system_manager = exp.ctx.system_manager
    drive_plans: dict[tuple[str, str], Sequence[Any]] = {}
    for plan in plans:
        for label in plan.sweep.labels.values():
            drive_plans[(plan.mux_key, label)] = system_manager.plan_frequency_sweep(
                label,
                _drive_frequencies(exp, label, plan.sweep.frequency_range),
                subrange_width=DEFAULT_QUBIT_FREQUENCY_SCAN_SUBRANGE_WIDTH_GHZ,
            )
    if len({_segment_layout(drive_plan) for drive_plan in drive_plans.values()}) != 1:
        return None

    powers = plans[0].settings.powers
    payloads: dict[str, dict[str, dict[int, Any]]] = {plan.mux_key: {} for plan in plans}
    rows = max(len(plan.sweep.labels) for plan in plans)
    groups = max(len(plan.readout_groups or []) for plan in plans)
    for row in range(rows):
        for group_index in range(groups):
            participants: list[_Participant] = []
            for plan in plans:
                labels = list(plan.sweep.labels.values())
                plan_groups = plan.readout_groups or []
                if row < len(labels) and group_index < len(plan_groups):
                    participants.append(
                        _Participant(
                            plan.mux_key,
                            labels[row],
                            plan_groups[group_index],
                            drive_plans[(plan.mux_key, labels[row])],
                        )
                    )
            if not participants:
                continue
            measured = _measure_slot(exp, participants, powers, plans[0].sweep)
            for participant in participants:
                by_candidate = payloads[participant.mux_key].setdefault(participant.label, {})
                for candidate, readout in participant.group:
                    by_candidate[candidate.candidate_index] = measured[
                        (participant.mux_key, readout.resonator_label)
                    ]
    return {plan.mux_key: _replayed_grid(plan, payloads[plan.mux_key], powers) for plan in plans}


def _measure_slot(
    exp: Any, participants: Sequence[_Participant], powers: np.ndarray, sweep: MappingSweep
) -> dict[tuple[str, str], dict[str, Any]]:
    """Drive every participant's qubit while reading out its group, in one execute per point.

    Returns the ``qubit_spectroscopy``-shaped payload of every read-out resonator,
    keyed by ``(mux_key, resonator_label)``.
    """
    ctx = exp.ctx
    shots = DEFAULT_QUBIT_FREQUENCY_SCAN_SHOTS if sweep.shots is None else sweep.shots
    interval = DEFAULT_QUBIT_FREQUENCY_SCAN_INTERVAL if sweep.interval is None else sweep.interval
    readouts = [
        (participant.mux_key, readout)
        for participant in participants
        for _candidate, readout in participant.group
    ]
    logical_readout_frequencies = {
        readout.resonator_label: readout.frequency for _, readout in readouts
    }
    drive_labels = [participant.label for participant in participants]
    signals: dict[tuple[str, str], list[list[complex]]] = {
        (mux_key, readout.resonator_label): [] for mux_key, readout in readouts
    }
    layout = participants[0].drive_plan
    with ExitStack() as stack:
        stack.enter_context(quel3_sweep_ports_workaround(exp, drive_labels))
        for participant in participants:
            frequencies = [readout.frequency for _candidate, readout in participant.group]
            stack.enter_context(
                centered_readout_group(
                    exp,
                    [readout.resonator_label for _candidate, readout in participant.group],
                    (min(frequencies) + max(frequencies)) / 2,
                )
            )
        for power in powers:
            amplitude = float(np.sqrt(10 ** (power / 10)))
            for power_rows in signals.values():
                power_rows.append([])
            for segment_index, segment in enumerate(layout):
                with ExitStack() as segment_stack:
                    for participant in participants:
                        segment_stack.enter_context(
                            managed_sweep_configuration(
                                ctx.system_manager,
                                participant.drive_plan[segment_index].configuration,
                                context="a multi-MUX mapping sweep",
                            )
                        )
                    for point in range(len(segment.values)):
                        schedule = _schedule(
                            drive_labels,
                            [readout for _, readout in readouts],
                            amplitude,
                            simultaneous_drive=bool(sweep.simultaneous_drive),
                        )
                        drive_frequencies = {
                            participant.label: float(
                                participant.drive_plan[segment_index].values[point]
                            )
                            for participant in participants
                        }
                        with (
                            guard_quel3_execution("a multi-MUX mapping sweep"),
                            managed_modified_frequencies(
                                ctx,
                                {**drive_frequencies, **logical_readout_frequencies},
                                context="a multi-MUX mapping sweep",
                            ),
                        ):
                            result = ctx.measurement.execute(
                                schedule=schedule,
                                shot_averaging=True,
                                readout_duration=ctx.readout_duration,
                                readout_pre_margin=ctx.readout_pre_margin,
                                readout_post_margin=ctx.readout_post_margin,
                                n_shots=shots,
                                shot_interval=interval,
                            )
                        for mux_key, readout in readouts:
                            capture = result.data[readout.readout_qubit_label][-1]
                            signals[(mux_key, readout.resonator_label)][-1].append(capture.kerneled)

    swept = {
        participant.mux_key: np.concatenate(
            [np.asarray(segment.values, dtype=float) for segment in participant.drive_plan]
        )
        for participant in participants
    }
    return {
        key: {
            "frequency_range": swept[key[0]],
            "power_range": powers,
            "data": np.vstack([_normalized_phases(np.asarray(row)) for row in power_rows]),
        }
        for key, power_rows in signals.items()
    }


def _schedule(
    drive_labels: Sequence[str],
    readouts: Sequence[MultiplexedReadout],
    amplitude: float,
    *,
    simultaneous_drive: bool,
) -> Any:
    """Gaussian drives on ``drive_labels`` with flat-top readouts, as Qubex's qubit scan."""
    with PulseSchedule(
        [*drive_labels, *(readout.resonator_label for readout in readouts)]
    ) as schedule:
        for label in drive_labels:
            schedule.add(
                label,
                Gaussian(
                    duration=DEFAULT_QUBIT_FREQUENCY_SCAN_GAUSSIAN_DURATION,
                    amplitude=amplitude,
                    sigma=DEFAULT_QUBIT_FREQUENCY_SCAN_GAUSSIAN_SIGMA,
                ),
            )
        if not simultaneous_drive:
            schedule.barrier()
        for readout in readouts:
            schedule.add(
                readout.resonator_label,
                FlatTop(
                    duration=DEFAULT_QUBIT_FREQUENCY_SCAN_READOUT_DURATION,
                    amplitude=readout.readout_amplitude,
                    tau=DEFAULT_QUBIT_FREQUENCY_SCAN_READOUT_RAMPTIME,
                ),
            )
    return schedule


def _normalized_phases(signals: np.ndarray) -> np.ndarray:
    """Phase of IQ signals around their median, as ``multiplexed_qubit_spectroscopy`` returns."""
    phases = np.angle(signals)
    phases -= np.median(phases) - np.pi
    phases %= 2 * np.pi
    phases -= np.pi
    return np.asarray(phases, dtype=float)


def _replayed_grid(
    plan: MuxMappingPlan, payloads: Mapping[str, Mapping[int, Any]], measured: np.ndarray
) -> GridMeasurement:
    """A ``GridMeasurement`` that returns ``plan``'s share of the joint sweep.

    It answers only the settings' powers; the retries measure anything else on
    the MUX alone.
    """

    def measure(
        powers: np.ndarray,
        frequencies: np.ndarray | None,
        spectroscopy: dict[str, Any],
        key_suffix: str,
    ) -> tuple[np.ndarray | None, TracesByPower]:
        if powers.shape != measured.shape or not np.allclose(powers, measured):
            raise ValueError(
                f"the joint sweep measured drive powers {measured.tolist()}, "
                f"not {np.asarray(powers).tolist()}"
            )
        traces_by_power: TracesByPower = [[] for _ in powers]
        for label in plan.sweep.labels.values():
            for power_grid in traces_by_power:
                power_grid.append([])
            for candidate in plan.candidates:
                frequencies = record_pair_trace(
                    label,
                    candidate,
                    payloads[label][candidate.candidate_index],
                    powers,
                    frequencies,
                    spectroscopy,
                    key_suffix,
                    traces_by_power,
                )
        return frequencies, traces_by_power

    return measure
