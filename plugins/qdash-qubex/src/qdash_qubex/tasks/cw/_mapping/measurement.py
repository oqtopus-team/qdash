"""Spectroscopy grid measurement and drive-power retries of CheckResonatorQubitMapping.

``MappingSweep`` measures every (qubit, candidate) pair of a MUX, one pair at a
time through the task's ``measure_pair`` or, with readout groups, through the
temporary QDash-side multiplexed sweep shim in ``_multiplexed/sweep.py``. The
task measures the settings' powers first, then lower drive powers while
crosstalk stays ambiguous, then falls back to single-pair readout for the
crosstalk-ambiguous qubits on the multiplexed columns.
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
    solve_resonator_qubit_mapping_multi_power,
)
from qdash_qubex.tasks._multiplexed.sweep import multiplexed_qubit_spectroscopy
from qdash_qubex.tasks._runtime.quel3_workarounds import (
    guard_quel3_execution,
    quel3_sweep_port_workaround,
)
from qdash_qubex.tasks.cw._mapping.candidates import (
    ReadoutGroups,
    assign_readout_groups,
    restrict_readout_groups,
    singleton_candidate_indices,
)
from qdash_qubex.tasks.cw._mapping.traces import extract_phase_traces

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

    from qdash_qubex.tasks.cw._mapping.readout_retry import (
        RetryMeasurement,
        TracesByPower,
    )
    from qdash_qubex.tasks.cw._mapping.settings import MappingSettings

    PairMeasurement = Callable[[Any, str, ResonatorCandidate, Any, np.ndarray], Any]
    """``(exp, label, candidate, frequency_range, powers)`` to one ``qubit_spectroscopy``."""

    WithholdPolicy = Callable[[ResonatorQubitMappingResult], Mapping[str, str]]

logger = logging.getLogger(__name__)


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


def crosstalk_ambiguous_qids(mapping: ResonatorQubitMappingResult) -> list[str]:
    """Qubits that won a candidate but missed ``min_margin_ratio``."""
    return [
        qid
        for qid, outcome in mapping.outcomes.items()
        if outcome.status == "ambiguous" and outcome.candidate_position is not None
    ]


def has_crosstalk_ambiguity(mapping: ResonatorQubitMappingResult) -> bool:
    """Whether a qubit won a candidate but missed ``min_margin_ratio``."""
    return bool(crosstalk_ambiguous_qids(mapping))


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

    def publishable(self, mapping: ResonatorQubitMappingResult) -> set[str]:
        """Mapped qubits of ``mapping`` that are not withheld."""
        withheld = self.withhold(mapping) if self.withhold is not None else {}
        return publishable_qids(mapping, withheld)

    def publication_rank(self, mapping: ResonatorQubitMappingResult) -> tuple[int, int]:
        """``(publishable, mapped)`` qubit counts of ``mapping``, compared in that order."""
        return len(self.publishable(mapping)), len(mapping.mapped_qids)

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
                with guard_quel3_execution(f"mapping {label}"):
                    measured = self.measure_pair(
                        self.exp, label, candidate, self.frequency_range, powers
                    )
                yield candidate, measured
            return
        results: dict[int, Any] = {}
        for group in readout_groups:
            with guard_quel3_execution(f"mapping {label}"):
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
        labels: Sequence[str] | None = None,
    ) -> tuple[np.ndarray | None, TracesByPower]:
        """Measure every (qubit, candidate) pair at ``powers``.

        ``readout_groups`` reads the candidates of each group out together;
        ``None`` measures one pair at a time. ``labels`` drives only those
        qubits, in that order; ``None`` drives every measured qubit. Returns the
        swept frequencies (checked against ``frequencies`` when given) and one
        ``[qubit][candidate]`` grid of phase traces per power.
        """
        traces_by_power: TracesByPower = [[] for _ in powers]
        for label in self.labels.values() if labels is None else labels:
            for power_grid in traces_by_power:
                power_grid.append([])
            with quel3_sweep_port_workaround(self.exp, label):
                for candidate, result in self.measure_qubit(
                    label, candidates, powers, readout_groups
                ):
                    frequencies = record_pair_trace(
                        label,
                        candidate,
                        result,
                        powers,
                        frequencies,
                        spectroscopy,
                        key_suffix,
                        traces_by_power,
                    )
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

    def measure_initial_with(
        self,
        candidates: list[ResonatorCandidate],
        settings: MappingSettings,
        measure: GridMeasurement,
    ) -> MappingMeasurement:
        """Solve the mapping from ``measure`` at the settings' powers.

        A multi-MUX batch passes the grid it already swept together with other
        MUXes, so the retries that follow start from it.
        """
        return self._measure_initial(candidates, settings, measure)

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
        """Remeasure crosstalk-ambiguous qubits one pair at a time on multiplexed columns.

        Only the rows of qubits that won a candidate but stayed ambiguous are
        remeasured, and only on the candidates that shared a readout group. Mapped
        and silent qubits, and candidates read out alone, were measured well
        enough, so their traces and spectroscopy are reused from ``measurement``.

        Higher drive power adds drive crosstalk, so the fallback starts at the
        lowest of the settings' powers and adds the retry powers, one at a time,
        only while crosstalk stays ambiguous. The settings' higher powers are then
        remeasured only while a remeasured qubit shows no response. A qubit that
        published from ``measurement`` but not from the fallback gets back any
        power ``measurement`` already holds, without a sweep.

        The result replaces ``measurement`` only when it keeps every qubit that
        published from ``measurement`` and publishes more qubits (then maps more),
        or as many without crosstalk ambiguity.
        """
        if (
            readout_groups is None
            or not any(len(group) > 1 for group in readout_groups)
            or not has_crosstalk_ambiguity(measurement.selection.mapping)
        ):
            return measurement
        ambiguous = set(crosstalk_ambiguous_qids(measurement.selection.mapping))
        remeasured = [qid for qid in self.labels if qid in ambiguous]
        rows = [row for row, qid in enumerate(self.labels) if qid in ambiguous]
        singletons = singleton_candidate_indices(readout_groups)
        reused = [
            position
            for position, candidate in enumerate(candidates)
            if candidate.candidate_index in singletons
        ]
        run_logger(logger).info(
            "[%s] multiplexed readout left crosstalk ambiguity; "
            "falling back to single-pair readout for %s%s",
            self.task_name,
            ", ".join(self.labels[q] for q in remeasured),
            (
                " (reusing single-pair column(s) "
                + ", ".join(f"C{candidates[position].candidate_index}" for position in reused)
                + ")"
                if reused
                else ""
            ),
        )
        measure = self._pair_measurement_reusing(measurement, candidates, rows, reused)
        fallback = self._retry_lower_drive_powers(
            self._measure_at(settings.powers[:1], candidates, settings, measure),
            candidates,
            settings,
            measure,
        )
        fallback = self._retry_higher_drive_powers(
            fallback, candidates, settings, measure, remeasured
        )
        fallback = self._reuse_measured_powers(
            fallback,
            measurement,
            candidates,
            settings,
            _unmeasured_cells(rows, [c for c in range(len(candidates)) if c not in reused]),
        )
        dropped = self.publishable(measurement.selection.mapping) - self.publishable(
            fallback.selection.mapping
        )
        if dropped:
            run_logger(logger).info(
                "[%s] keeping the multiplexed mapping: single-pair readout "
                "would stop publishing %s",
                self.task_name,
                ", ".join(self.labels[qid] for qid in sorted(dropped)),
            )
            return measurement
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
        rows: list[int],
        reused: list[int],
    ) -> GridMeasurement:
        """Measure ``rows`` one pair at a time, taking every other cell from ``measurement``.

        The ``reused`` columns are taken from ``measurement`` in every row too. A
        power that ``measurement`` does not hold is measured for every cell.
        """
        columns = [position for position in range(len(candidates)) if position not in reused]
        labels = list(self.labels.values())
        remeasured = {(row, column) for row in rows for column in columns}

        def measure(
            powers: np.ndarray,
            frequencies: np.ndarray | None,
            spectroscopy: dict[str, Any],
            key_suffix: str,
        ) -> tuple[np.ndarray | None, TracesByPower]:
            sources = _power_positions(measurement.powers, powers)
            if sources is None:
                return self.measure_power_grid(
                    candidates, powers, frequencies, spectroscopy, key_suffix=key_suffix
                )
            for row, label in enumerate(labels):
                for column, candidate in enumerate(candidates):
                    key = f"{label}@C{candidate.candidate_index}{key_suffix}"
                    if (row, column) not in remeasured and key in measurement.spectroscopy:
                        spectroscopy[key] = measurement.spectroscopy[key]
            # Reused traces lie on the measurement's grid, so the fresh pairs must match it.
            measured, fresh = self.measure_power_grid(
                [candidates[column] for column in columns],
                powers,
                measurement.frequencies if frequencies is None else frequencies,
                spectroscopy,
                key_suffix=key_suffix,
                labels=[labels[row] for row in rows],
            )
            stored = [measurement.traces_by_power[source] for source in sources]
            return measured, _replace_cells(stored, fresh, rows, columns)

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
        return self._measure_at(settings.powers, candidates, settings, measure)

    def _measure_at(
        self,
        powers: np.ndarray,
        candidates: list[ResonatorCandidate],
        settings: MappingSettings,
        measure: GridMeasurement,
    ) -> MappingMeasurement:
        spectroscopy: dict[str, Any] = {}
        measured, traces_by_power = measure(powers, None, spectroscopy, "")
        frequencies = np.array([]) if measured is None else measured
        selection = self._solve(frequencies, powers, traces_by_power, candidates, settings)
        return MappingMeasurement(frequencies, powers, traces_by_power, selection, spectroscopy)

    def _add_power(
        self,
        measurement: MappingMeasurement,
        power: float,
        candidates: list[ResonatorCandidate],
        settings: MappingSettings,
        measure: GridMeasurement,
    ) -> MappingMeasurement:
        """Measure one more drive power and solve the mapping over every measured power.

        The new spectroscopy goes into a copy, so a rejected power leaves
        ``measurement`` untouched.
        """
        spectroscopy = dict(measurement.spectroscopy)
        _, [grid] = measure(
            np.array([power], dtype=float),
            measurement.frequencies,
            spectroscopy,
            f"@{power:.12g}dB",  # distinct beyond the 1e-6 dB dedup
        )
        return self._add_grid(
            measurement._replace(spectroscopy=spectroscopy), power, grid, candidates, settings
        )

    def _add_grid(
        self,
        measurement: MappingMeasurement,
        power: float,
        grid: list[list[np.ndarray | None]],
        candidates: list[ResonatorCandidate],
        settings: MappingSettings,
    ) -> MappingMeasurement:
        """Add the ``grid`` measured at ``power`` and solve the mapping over every power."""
        frequencies, powers, traces_by_power, _selection, spectroscopy = measurement
        # Keep powers ascending so traces_by_power[-1] stays the highest power.
        order = np.argsort(np.append(powers, power), kind="stable")
        powers = np.append(powers, power)[order]
        traces_by_power = [[*traces_by_power, grid][index] for index in order]
        selection = self._solve(frequencies, powers, traces_by_power, candidates, settings)
        return MappingMeasurement(frequencies, powers, traces_by_power, selection, spectroscopy)

    def _retry_lower_drive_powers(
        self,
        measurement: MappingMeasurement,
        candidates: list[ResonatorCandidate],
        settings: MappingSettings,
        measure: GridMeasurement,
    ) -> MappingMeasurement:
        for retry_power in settings.retry_powers:
            if not has_crosstalk_ambiguity(measurement.selection.mapping):
                break
            run_logger(logger).info(
                f"[{self.task_name}] a qubit that wins a candidate is still ambiguous; "
                f"retrying at the lower drive power {retry_power:g} dB"
            )
            measurement = self._add_power(measurement, retry_power, candidates, settings, measure)
        return measurement

    def _retry_higher_drive_powers(
        self,
        fallback: MappingMeasurement,
        candidates: list[ResonatorCandidate],
        settings: MappingSettings,
        measure: GridMeasurement,
        remeasured: list[str],
    ) -> MappingMeasurement:
        """Remeasure the settings' higher powers while a ``remeasured`` qubit shows no response.

        A power is kept only when it introduces no crosstalk ambiguity and does not
        lower the publication rank; otherwise the higher powers are not tried.
        """
        for power in (float(power) for power in settings.powers[1:]):
            mapping = fallback.selection.mapping
            if has_crosstalk_ambiguity(mapping) or not any(
                mapping.outcomes[qid].status == "no_response" for qid in remeasured
            ):
                break
            run_logger(logger).info(
                "[%s] a remeasured qubit shows no response; "
                "retrying at the higher drive power %g dB",
                self.task_name,
                power,
            )
            added = self._add_power(fallback, power, candidates, settings, measure)
            if self._worsens(mapping, added.selection.mapping):
                break
            fallback = added
        return fallback

    def _reuse_measured_powers(
        self,
        fallback: MappingMeasurement,
        measurement: MappingMeasurement,
        candidates: list[ResonatorCandidate],
        settings: MappingSettings,
        unmeasured: Callable[[list[list[np.ndarray | None]]], list[list[np.ndarray | None]]],
    ) -> MappingMeasurement:
        """Add ``measurement``'s other powers while a qubit that published there is lost.

        A qubit outside the remeasured rows can rely on a power the fallback did
        not reach, such as a lower retry power or a higher initial one. Each such
        power, in ascending order, takes ``measurement``'s grid without a sweep;
        ``unmeasured`` blanks the remeasured rows' multiplexed cells, whose
        crosstalk the fallback exists to avoid. A power is kept only when it
        recovers a lost qubit, introduces no crosstalk ambiguity and does not
        lower the publication rank. A kept power also brings along the raw
        spectroscopy of the cells it did not blank, in a new dictionary, so the
        published raw data covers every trace the solve used; a rejected power
        leaves both measurements' spectroscopy untouched.
        """
        before = self.publishable(measurement.selection.mapping)
        for index in np.argsort(measurement.powers, kind="stable"):
            power = float(measurement.powers[index])
            mapping = fallback.selection.mapping
            lost = before - self.publishable(mapping)
            if not lost:
                break
            if _power_positions(fallback.powers, np.array([power])) is not None:
                continue
            grid = unmeasured(measurement.traces_by_power[index])
            added = self._add_grid(fallback, power, grid, candidates, settings)
            recovered = lost & self.publishable(added.selection.mapping)
            if not recovered or self._worsens(mapping, added.selection.mapping):
                continue
            run_logger(logger).info(
                "[%s] %s map(s) only with the %g dB drive power; reusing that measured "
                "power without the remeasured qubits' multiplexed traces",
                self.task_name,
                ", ".join(self.labels[qid] for qid in sorted(recovered)),
                power,
            )
            fallback = added._replace(
                spectroscopy=self._reused_spectroscopy(
                    added.spectroscopy, measurement.spectroscopy, grid, candidates, power
                )
            )
        return fallback

    def _reused_spectroscopy(
        self,
        current: Mapping[str, Any],
        source: Mapping[str, Any],
        grid: list[list[np.ndarray | None]],
        candidates: list[ResonatorCandidate],
        power: float,
    ) -> dict[str, Any]:
        """``current`` plus ``source``'s raw spectroscopy of every cell ``grid`` kept at ``power``.

        A retry power's sweep is stored under its own ``@<power>dB`` key; an initial
        power shares the unsuffixed key of its multi-power sweep. An entry already in
        ``current`` is never replaced.
        """
        spectroscopy = dict(current)
        for row, label in enumerate(self.labels.values()):
            for column, candidate in enumerate(candidates):
                if grid[row][column] is None:
                    continue
                key = f"{label}@C{candidate.candidate_index}"
                for source_key in (f"{key}@{power:.12g}dB", key):
                    if source_key in source:
                        spectroscopy.setdefault(source_key, source[source_key])
                        break
        return spectroscopy

    def _worsens(
        self, mapping: ResonatorQubitMappingResult, added: ResonatorQubitMappingResult
    ) -> bool:
        """Whether ``added`` introduces crosstalk ambiguity or lowers the publication rank."""
        return has_crosstalk_ambiguity(added) or self.publication_rank(
            added
        ) < self.publication_rank(mapping)


def record_pair_trace(
    label: str,
    candidate: ResonatorCandidate,
    result: Any,
    powers: np.ndarray,
    frequencies: np.ndarray | None,
    spectroscopy: dict[str, Any],
    key_suffix: str,
    traces_by_power: TracesByPower,
) -> np.ndarray:
    """Record one (qubit, candidate) spectroscopy into the current row of ``traces_by_power``.

    Stores ``result`` under ``<label>@C<index><key_suffix>`` and appends its phase
    trace at each power to the last row. Returns the swept frequencies, checked
    against ``frequencies`` when given.
    """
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
    return frequencies


def _unmeasured_cells(
    rows: list[int], columns: list[int]
) -> Callable[[list[list[np.ndarray | None]]], list[list[np.ndarray | None]]]:
    """Return a copy of a grid with the ``rows`` x ``columns`` cells marked unmeasured."""

    def blank(grid: list[list[np.ndarray | None]]) -> list[list[np.ndarray | None]]:
        blanked = [list(row) for row in grid]
        for row in rows:
            for column in columns:
                blanked[row][column] = None
        return blanked

    return blank


def _replace_cells(
    traces_by_power: TracesByPower,
    fresh_by_power: TracesByPower,
    rows: list[int],
    columns: list[int],
) -> TracesByPower:
    """Copy of ``traces_by_power`` with the ``rows`` x ``columns`` cells from ``fresh_by_power``.

    ``fresh_by_power`` is indexed ``[power][i][j]`` for ``rows[i]`` and ``columns[j]``.
    """
    if len(fresh_by_power) != len(traces_by_power):
        raise ValueError("fresh traces must cover the same drive powers")
    replaced: TracesByPower = []
    for grid, fresh_grid in zip(traces_by_power, fresh_by_power, strict=True):
        new_grid = [list(row) for row in grid]
        for row, fresh_row in zip(rows, fresh_grid, strict=True):
            for column, trace in zip(columns, fresh_row, strict=True):
                new_grid[row][column] = trace
        replaced.append(new_grid)
    return replaced


def _power_positions(measured: np.ndarray, powers: np.ndarray) -> list[int] | None:
    """Position of each of ``powers`` in ``measured``, or None if one was not measured."""
    positions: list[int] = []
    for power in powers:
        matches = np.flatnonzero(np.isclose(measured, power, rtol=0.0, atol=1e-9))
        if matches.size == 0:
            return None
        positions.append(int(matches[0]))
    return positions
