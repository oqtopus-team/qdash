"""Spectroscopy grid measurement and drive-power retries of CheckResonatorQubitMapping.

``MappingSweep`` measures every (qubit, candidate) pair of a MUX, one pair at a
time through the task's ``measure_pair`` or, with readout groups, through the
temporary QDash-side multiplexed sweep shim in ``_multiplexed/sweep.py``. The
task measures the settings' powers first, then lower drive powers while
crosstalk stays ambiguous, then falls back to single-pair readout for the
multiplexed columns.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol

import numpy as np

from qdash.plugin_sdk import run_logger
from qdash_qubex.analysis.spectroscopy import (
    MultiPowerMappingResult,
    ResonatorCandidate,
    ResonatorQubitMappingResult,
    publishable_qids,
    replace_candidate_columns,
    solve_resonator_qubit_mapping_multi_power,
)
from qdash_qubex.tasks._multiplexed.sweep import multiplexed_qubit_spectroscopy
from qdash_qubex.tasks._runtime.quel3_workarounds import quel3_sweep_port_workaround
from qdash_qubex.tasks.cw._mapping.candidates import (
    ReadoutGroups,
    assign_readout_groups,
    restrict_readout_groups,
    singleton_candidate_indices,
)
from qdash_qubex.tasks.cw._mapping.traces import extract_phase_traces

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from qdash_qubex.tasks.cw._mapping.readout_retry import RetryMeasurement
    from qdash_qubex.tasks.cw._mapping.settings import MappingSettings

    PairMeasurement = Callable[[Any, str, ResonatorCandidate, Any, np.ndarray], Any]
    """``(exp, label, candidate, frequency_range, powers)`` to one ``qubit_spectroscopy``."""

    WithholdPolicy = Callable[[ResonatorQubitMappingResult], Mapping[str, str]]

logger = logging.getLogger(__name__)

TracesByPower = list[list[list[np.ndarray]]]


class GridMeasurement(Protocol):
    """Measure every qubit against every candidate at ``powers``.

    Records the raw spectroscopy into ``spectroscopy`` under keys ending in
    ``key_suffix`` and returns the swept frequencies with traces indexed
    ``[power][row][column]``.
    """

    def __call__(
        self,
        powers: np.ndarray,
        frequencies: np.ndarray | None,
        spectroscopy: dict[str, Any],
        key_suffix: str,
    ) -> tuple[np.ndarray | None, TracesByPower]: ...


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
    withhold: WithholdPolicy | None = None
    """Mapped qubits that must not publish; mappings are ranked by the qubits that do."""

    def publication_rank(self, mapping: ResonatorQubitMappingResult) -> tuple[int, int]:
        """``(publishable, mapped)`` qubit counts of ``mapping``, compared in that order."""
        withheld = self.withhold(mapping) if self.withhold is not None else {}
        return len(publishable_qids(mapping, withheld)), len(mapping.mapped_qids)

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

    def retried_column_measurement(self, readout_groups: ReadoutGroups | None) -> RetryMeasurement:
        """Measure retried columns, each in the readout group it was first measured in.

        Restricting the original groups keeps a column that was read out alone a
        single pair, so the single-pair fallback can still reuse its traces.
        """

        def measure(
            *,
            candidates: list[ResonatorCandidate],
            powers: np.ndarray,
            frequencies: np.ndarray | None,
            spectroscopy: dict[str, Any],
        ) -> tuple[np.ndarray | None, TracesByPower]:
            groups = (
                None
                if readout_groups is None
                else restrict_readout_groups(readout_groups, candidates)
            )
            return self.measure_power_grid(
                candidates, powers, frequencies, spectroscopy, readout_groups=groups
            )

        return measure

    def measure_initial(
        self,
        candidates: list[ResonatorCandidate],
        settings: MappingSettings,
        readout_groups: ReadoutGroups | None,
    ) -> MappingMeasurement:
        """Measure every pair at the settings' powers and solve the mapping."""
        return self._measure_initial(
            candidates, settings, self._grid_measurement(candidates, readout_groups)
        )

    def retry_lower_drive_powers(
        self,
        measurement: MappingMeasurement,
        candidates: list[ResonatorCandidate],
        settings: MappingSettings,
        readout_groups: ReadoutGroups | None,
    ) -> MappingMeasurement:
        """Add the settings' retry powers, in order, while crosstalk stays ambiguous."""
        return self._retry_lower_drive_powers(
            measurement, candidates, settings, self._grid_measurement(candidates, readout_groups)
        )

    def fall_back_to_single_pairs(
        self,
        measurement: MappingMeasurement,
        candidates: list[ResonatorCandidate],
        settings: MappingSettings,
        readout_groups: ReadoutGroups | None,
    ) -> MappingMeasurement:
        """Remeasure multiplexed columns one pair at a time if crosstalk stays ambiguous.

        Only candidates that shared a readout group are remeasured; a candidate
        read out alone was already a single pair at every measured power, so its
        traces and spectroscopy are reused. The fallback starts at the settings'
        powers and adds retry powers while crosstalk stays ambiguous. Its result
        replaces ``measurement`` only when it publishes more qubits (then maps
        more), or as many without crosstalk ambiguity.
        """
        if (
            readout_groups is None
            or not any(len(group) > 1 for group in readout_groups)
            or not has_crosstalk_ambiguity(measurement.selection.mapping)
        ):
            return measurement
        reused = [
            position
            for position, candidate in enumerate(candidates)
            if candidate.candidate_index in singleton_candidate_indices(readout_groups)
        ]
        run_logger(logger).info(
            f"[{self.task_name}] multiplexed readout left crosstalk ambiguity; "
            "falling back to single-pair readout for this MUX"
            + (
                " (reusing single-pair column(s) "
                + ", ".join(f"C{candidates[position].candidate_index}" for position in reused)
                + ")"
                if reused
                else ""
            )
        )
        measure = self._pair_measurement_reusing(measurement, candidates, reused)
        fallback = self._retry_lower_drive_powers(
            self._measure_initial(candidates, settings, measure), candidates, settings, measure
        )
        fallback_rank = self.publication_rank(fallback.selection.mapping)
        rank = self.publication_rank(measurement.selection.mapping)
        if fallback_rank > rank or (
            fallback_rank == rank and not has_crosstalk_ambiguity(fallback.selection.mapping)
        ):
            return fallback
        return measurement

    def _grid_measurement(
        self, candidates: list[ResonatorCandidate], readout_groups: ReadoutGroups | None
    ) -> GridMeasurement:
        def measure(
            powers: np.ndarray,
            frequencies: np.ndarray | None,
            spectroscopy: dict[str, Any],
            key_suffix: str,
        ) -> tuple[np.ndarray | None, TracesByPower]:
            return self.measure_power_grid(
                candidates,
                powers,
                frequencies,
                spectroscopy,
                key_suffix=key_suffix,
                readout_groups=readout_groups,
            )

        return measure

    def _pair_measurement_reusing(
        self,
        measurement: MappingMeasurement,
        candidates: list[ResonatorCandidate],
        reused: list[int],
    ) -> GridMeasurement:
        """Measure one pair at a time, taking the ``reused`` columns from ``measurement``.

        A power that ``measurement`` does not hold is measured for every column.
        """
        remeasured = [position for position in range(len(candidates)) if position not in reused]

        def measure(
            powers: np.ndarray,
            frequencies: np.ndarray | None,
            spectroscopy: dict[str, Any],
            key_suffix: str,
        ) -> tuple[np.ndarray | None, TracesByPower]:
            sources = _power_positions(measurement.powers, powers)
            if not reused or sources is None:
                return self.measure_power_grid(
                    candidates, powers, frequencies, spectroscopy, key_suffix=key_suffix
                )
            for label in self.labels.values():
                for position in reused:
                    key = f"{label}@C{candidates[position].candidate_index}{key_suffix}"
                    if key in measurement.spectroscopy:
                        spectroscopy[key] = measurement.spectroscopy[key]
            # Reused traces lie on the measurement's grid, so the fresh pairs must match it.
            measured, fresh = self.measure_power_grid(
                [candidates[position] for position in remeasured],
                powers,
                measurement.frequencies if frequencies is None else frequencies,
                spectroscopy,
                key_suffix=key_suffix,
            )
            stored = [measurement.traces_by_power[source] for source in sources]
            return measured, replace_candidate_columns(stored, fresh, remeasured)

        return measure

    def _solve(
        self,
        frequencies: np.ndarray,
        powers: np.ndarray,
        traces_by_power: TracesByPower,
        candidates: list[ResonatorCandidate],
        settings: MappingSettings,
    ) -> MultiPowerMappingResult:
        return solve_resonator_qubit_mapping_multi_power(
            frequencies,
            traces_by_power,
            list(self.labels),
            candidates,
            powers=powers.tolist(),
            min_response_score=settings.min_response_score,
            min_margin_ratio=settings.min_margin_ratio,
            withhold=self.withhold,
        )

    def _measure_initial(
        self,
        candidates: list[ResonatorCandidate],
        settings: MappingSettings,
        measure: GridMeasurement,
    ) -> MappingMeasurement:
        spectroscopy: dict[str, Any] = {}
        measured, traces_by_power = measure(settings.powers, None, spectroscopy, "")
        frequencies = np.array([]) if measured is None else measured
        selection = self._solve(frequencies, settings.powers, traces_by_power, candidates, settings)
        return MappingMeasurement(
            frequencies, settings.powers, traces_by_power, selection, spectroscopy
        )

    def _retry_lower_drive_powers(
        self,
        measurement: MappingMeasurement,
        candidates: list[ResonatorCandidate],
        settings: MappingSettings,
        measure: GridMeasurement,
    ) -> MappingMeasurement:
        frequencies, powers, traces_by_power, selection, spectroscopy = measurement
        for retry_power in settings.retry_powers:
            if not has_crosstalk_ambiguity(selection.mapping):
                break
            run_logger(logger).info(
                f"[{self.task_name}] a qubit that wins a candidate is still ambiguous; "
                f"retrying at the lower drive power {retry_power:g} dB"
            )
            _, retry_grids = measure(
                np.array([retry_power], dtype=float),
                frequencies,
                spectroscopy,
                f"@{retry_power:.12g}dB",  # distinct beyond the 1e-6 dB dedup
            )
            # Keep powers ascending so traces_by_power[-1] stays the highest power.
            order = np.argsort(np.append(powers, retry_power), kind="stable")
            powers = np.append(powers, retry_power)[order]
            traces_by_power = [[*traces_by_power, *retry_grids][index] for index in order]
            selection = self._solve(frequencies, powers, traces_by_power, candidates, settings)
        return MappingMeasurement(frequencies, powers, traces_by_power, selection, spectroscopy)


def _power_positions(measured: np.ndarray, powers: np.ndarray) -> list[int] | None:
    """Position of each of ``powers`` in ``measured``, or None if one was not measured."""
    positions: list[int] = []
    for power in powers:
        matches = np.flatnonzero(np.isclose(measured, power, rtol=0.0, atol=1e-9))
        if matches.size == 0:
            return None
        positions.append(int(matches[0]))
    return positions
