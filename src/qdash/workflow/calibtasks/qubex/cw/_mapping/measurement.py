"""Spectroscopy grid measurement and lower-drive-power retries of CheckResonatorQubitMapping.

``MappingSweep`` measures every (qubit, candidate) pair of a MUX, one pair at a
time through the task's ``measure_pair`` or, with readout groups, through the
temporary QDash-side multiplexed sweep shim in ``_multiplexed/sweep.py``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

import numpy as np

from qdash.analysis.spectroscopy import (
    MultiPowerMappingResult,
    ResonatorCandidate,
    ResonatorQubitMappingResult,
    solve_resonator_qubit_mapping_multi_power,
)
from qdash.workflow.calibtasks.qubex._multiplexed.sweep import multiplexed_qubit_spectroscopy
from qdash.workflow.calibtasks.qubex._runtime.quel3_workarounds import quel3_sweep_port_workaround
from qdash.workflow.calibtasks.qubex.cw._mapping.candidates import (
    ReadoutGroups,
    assign_readout_groups,
)
from qdash.workflow.calibtasks.qubex.cw._mapping.traces import extract_phase_traces
from qdash.workflow.logging_config import run_logger

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from qdash.workflow.calibtasks.qubex.cw._mapping.settings import MappingSettings

    PairMeasurement = Callable[[Any, str, ResonatorCandidate, Any, np.ndarray], Any]
    """``(exp, label, candidate, frequency_range, powers)`` to one ``qubit_spectroscopy``."""

logger = logging.getLogger(__name__)

TracesByPower = list[list[list[np.ndarray]]]


class MappingMeasurement(NamedTuple):
    """Measured traces of one MUX with the mapping solved from them."""

    frequencies: np.ndarray
    powers: np.ndarray
    traces_by_power: TracesByPower
    selection: MultiPowerMappingResult
    spectroscopy: dict[str, Any]


def loaded_labels(exp: Any, mux_qids: list[str], label_of: Callable[[str], str]) -> dict[str, str]:
    """Labels of the MUX qubits loaded in the experiment, keyed by qid in slot order."""
    labels_attr = getattr(exp, "qubit_labels", None)
    loaded = (
        {str(label) for label in labels_attr}
        if isinstance(labels_attr, (list, tuple, set, frozenset))
        else None
    )
    labels: dict[str, str] = {}
    for member in mux_qids:
        label = label_of(member)
        if loaded is not None and label not in loaded:
            run_logger(logger).warning(f"{label} (qid={member}) is not loaded; it is not measured")
            continue
        labels[member] = label
    if not labels:
        raise ValueError(f"No qubit of MUX {mux_qids} is loaded in the experiment")
    return labels


def has_crosstalk_ambiguity(mapping: ResonatorQubitMappingResult) -> bool:
    """Whether a qubit won a candidate but missed ``min_margin_ratio``."""
    return any(
        outcome.status == "ambiguous" and outcome.candidate_position is not None
        for outcome in mapping.outcomes.values()
    )


@dataclass(frozen=True)
class MappingSweep:
    """Measures a MUX's measured qubits against resonator candidates."""

    exp: Any
    labels: Mapping[str, str]
    """Qubit label of every measured qid, in MUX slot order."""
    frequency_range: Any
    shots: Any
    interval: Any
    simultaneous_drive: Any
    multiplex_readout: bool
    max_readout_span_ghz: float
    measure_pair: PairMeasurement
    task_name: str

    def readout_groups(self, candidates: list[ResonatorCandidate]) -> ReadoutGroups | None:
        """Return the simultaneous readout groups, or None to measure one pair at a time."""
        if not self.multiplex_readout:
            return None
        return assign_readout_groups(
            candidates, self.labels, max_span_ghz=self.max_readout_span_ghz
        )

    def measure_qubit(
        self,
        label: str,
        candidates: list[ResonatorCandidate],
        powers: np.ndarray,
        readout_groups: ReadoutGroups | None,
    ) -> Iterator[tuple[ResonatorCandidate, Any]]:
        """Yield the spectroscopy of driving ``label`` read out at each candidate, in order.

        Without readout groups every pair is measured on its own. With them, each
        group is one multiplexed measurement whose per-resonator payload has the
        same shape as ``qubit_spectroscopy``'s.
        """
        if readout_groups is None:
            for candidate in candidates:
                yield (
                    candidate,
                    self.measure_pair(self.exp, label, candidate, self.frequency_range, powers),
                )
            return
        results: dict[int, Any] = {}
        for group in readout_groups:
            by_resonator = multiplexed_qubit_spectroscopy(
                self.exp,
                label,
                [readout for _candidate, readout in group],
                power_range=powers,
                frequency_range=self.frequency_range,
                n_shots=self.shots,
                shot_interval=self.interval,
                simultaneous_drive=self.simultaneous_drive,
            )
            for candidate, readout in group:
                results[candidate.candidate_index] = by_resonator[readout.resonator_label]
        for candidate in candidates:
            yield candidate, results[candidate.candidate_index]

    def measure_power_grid(
        self,
        candidates: list[ResonatorCandidate],
        powers: np.ndarray,
        frequencies: np.ndarray | None,
        spectroscopy: dict[str, Any],
        key_suffix: str = "",
        readout_groups: ReadoutGroups | None = None,
    ) -> tuple[np.ndarray | None, TracesByPower]:
        """Measure every (qubit, candidate) pair at ``powers``.

        ``readout_groups`` reads the candidates of each group out together;
        ``None`` measures one pair at a time. Returns the swept frequencies
        (checked against ``frequencies`` when given) and one
        ``[qubit][candidate]`` grid of phase traces per power.
        """
        traces_by_power: TracesByPower = [[] for _ in powers]
        for label in self.labels.values():
            for power_grid in traces_by_power:
                power_grid.append([])
            with quel3_sweep_port_workaround(self.exp, label):
                for candidate, result in self.measure_qubit(
                    label, candidates, powers, readout_groups
                ):
                    key = f"{label}@C{candidate.candidate_index}"
                    spectroscopy[key + key_suffix] = result
                    pair_frequencies, phases = extract_phase_traces(result, powers.size)
                    if frequencies is None:
                        frequencies = pair_frequencies
                    elif pair_frequencies.shape != frequencies.shape or not np.allclose(
                        pair_frequencies, frequencies
                    ):
                        raise ValueError(f"{key} swept different frequencies from the first pair")
                    for power_grid, power_phases in zip(traces_by_power, phases, strict=True):
                        power_grid[-1].append(power_phases)
        return frequencies, traces_by_power

    def measure_retried_columns(
        self,
        *,
        candidates: list[ResonatorCandidate],
        powers: np.ndarray,
        frequencies: np.ndarray | None,
        spectroscopy: dict[str, Any],
    ) -> tuple[np.ndarray | None, TracesByPower]:
        """Read every qubit out at only the retried ``candidates``, honoring multiplex_readout."""
        return self.measure_power_grid(
            candidates,
            powers,
            frequencies,
            spectroscopy,
            readout_groups=self.readout_groups(candidates),
        )

    def measure_and_solve(
        self,
        candidates: list[ResonatorCandidate],
        settings: MappingSettings,
        readout_groups: ReadoutGroups | None,
    ) -> MappingMeasurement:
        """Measure at the settings' powers, retrying lower powers while crosstalk stays ambiguous."""
        powers = settings.powers
        spectroscopy: dict[str, Any] = {}
        measured, traces_by_power = self.measure_power_grid(
            candidates, powers, None, spectroscopy, readout_groups=readout_groups
        )
        frequencies = np.array([]) if measured is None else measured

        def solve() -> MultiPowerMappingResult:
            return solve_resonator_qubit_mapping_multi_power(
                frequencies,
                traces_by_power,
                list(self.labels),
                candidates,
                powers=powers.tolist(),
                min_response_score=settings.min_response_score,
                min_margin_ratio=settings.min_margin_ratio,
            )

        selection = solve()
        for retry_power in settings.retry_powers:
            if not has_crosstalk_ambiguity(selection.mapping):
                break
            run_logger(logger).info(
                f"[{self.task_name}] a qubit that wins a candidate is still ambiguous; "
                f"retrying at the lower drive power {retry_power:g} dB"
            )
            _, retry_grids = self.measure_power_grid(
                candidates,
                np.array([retry_power], dtype=float),
                frequencies,
                spectroscopy,
                key_suffix=f"@{retry_power:.12g}dB",  # distinct beyond the 1e-6 dB dedup
                readout_groups=readout_groups,
            )
            # Keep powers ascending so traces_by_power[-1] stays the highest power.
            order = np.argsort(np.append(powers, retry_power), kind="stable")
            powers = np.append(powers, retry_power)[order]
            traces_by_power = [[*traces_by_power, *retry_grids][index] for index in order]
            selection = solve()
        return MappingMeasurement(frequencies, powers, traces_by_power, selection, spectroscopy)

    def measure_with_pair_fallback(
        self,
        candidates: list[ResonatorCandidate],
        settings: MappingSettings,
        readout_groups: ReadoutGroups | None,
    ) -> MappingMeasurement:
        """Measure and solve; remeasure one pair at a time if multiplexing left crosstalk.

        The single-pair result replaces the multiplexed one only when it maps more
        qubits, or as many without crosstalk ambiguity.
        """
        measurement = self.measure_and_solve(candidates, settings, readout_groups)
        if (
            readout_groups is None
            or not any(len(group) > 1 for group in readout_groups)
            or not has_crosstalk_ambiguity(measurement.selection.mapping)
        ):
            return measurement
        run_logger(logger).info(
            f"[{self.task_name}] multiplexed readout left crosstalk ambiguity; "
            "falling back to single-pair readout for this MUX"
        )
        fallback = self.measure_and_solve(candidates, settings, None)
        fallback_mapped = len(fallback.selection.mapping.mapped_qids)
        mapped = len(measurement.selection.mapping.mapped_qids)
        if fallback_mapped > mapped or (
            fallback_mapped == mapped and not has_crosstalk_ambiguity(fallback.selection.mapping)
        ):
            return fallback
        return measurement
