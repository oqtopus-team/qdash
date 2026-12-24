"""Grid figure and per-qubit publication of a CheckResonatorQubitMapping result."""

from __future__ import annotations

import functools
import logging
import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from qdash.plugin_sdk import run_logger, set_figure_role
from qdash_qubex.analysis.spectroscopy import (
    QubitFrequencyWindowResult,
    ResonatorCandidate,
    ResonatorQubitMappingResult,
    create_mapping_grid_figure,
    withheld_mapped_qids,
)
from qdash_qubex.tasks._runtime.raw_data import scan_raw_data
from qdash_qubex.tasks.cw._mapping.candidates import (
    DUPLICATE_CANDIDATE_TOLERANCE,
    StoredReadout,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    import numpy as np
    import plotly.graph_objs as go

    from qdash.plugin_sdk import OutputParameterModel

logger = logging.getLogger(__name__)


def withholding_policy(
    retained: Mapping[str, float | None],
    mux_qids: Sequence[str],
    min_override_ratio: float | None,
) -> Callable[[ResonatorQubitMappingResult], dict[str, str]]:
    """Return the mapped qubits that must not publish, with the reason for each.

    Unpublished qubits keep the resonator ``retained`` gives them (in GHz, from
    the current calibration), so a mapped qubit must not publish a resonator
    that one of them still holds, unless the holder was measured unmapped and
    scores ``min_override_ratio`` times below the mapped qubit on it.
    """
    # A MUX qubit without a stored resonator holds none.
    retained_by_qid = {qid: retained.get(qid) for qid in mux_qids}
    return functools.partial(
        withheld_mapped_qids,
        retained_frequencies=retained_by_qid,
        tolerance=DUPLICATE_CANDIDATE_TOLERANCE,
        min_override_ratio=min_override_ratio,
    )


def mapping_figure(
    frequencies: np.ndarray,
    powers: np.ndarray,
    traces_by_power: Sequence[Sequence[Sequence[np.ndarray | None]]],
    mapping: ResonatorQubitMappingResult,
    qubit_labels: list[str],
    candidates: list[ResonatorCandidate],
    withheld: Mapping[str, str],
    windows: Mapping[str, QubitFrequencyWindowResult],
) -> go.Figure:
    """The marked ``[qubit][candidate]`` grid figure with every power and located window."""
    figure = create_mapping_grid_figure(
        frequencies,
        traces_by_power[-1],
        mapping,
        qubit_labels,
        candidates,
        withheld=withheld,
        traces_by_power=traces_by_power,
        powers=powers.tolist(),
        windows={
            member: (window.window_min, window.window_max)
            for member, window in windows.items()
            if window.window_min is not None and window.window_max is not None
        },
    )
    set_figure_role(figure, "marked")
    return figure


def publication_error(
    qid: str,
    member: str,
    mapping: ResonatorQubitMappingResult,
    withheld_reason: str | None,
) -> str | None:
    """Why ``member``'s mapped candidate must not be published, or None when it may be."""
    outcome = mapping.outcome(member)
    candidate = mapping.mapped_candidate(member)
    if outcome is None:
        return f"Resonator mapping did not measure qid={qid}"
    if candidate is not None and withheld_reason is not None:
        return f"Resonator mapping for qid={qid} is withheld: {withheld_reason}"
    if candidate is None:
        return f"Resonator mapping is {outcome.status} for qid={qid}: {outcome.reason}"
    if not math.isfinite(candidate.frequency) or candidate.frequency <= 0.0:
        return f"Invalid mapped resonator frequency for qid={qid}: {candidate.frequency}"
    if not math.isfinite(candidate.readout_amplitude) or candidate.readout_amplitude <= 0.0:
        return f"Invalid mapped readout amplitude for qid={qid}: {candidate.readout_amplitude}"
    return None


def retained_frequencies(stored: Sequence[StoredReadout]) -> dict[str, float | None]:
    """Resonator frequency in GHz each MUX qubit held before the mapping, keyed by qid."""
    return {readout.qid: readout.readout_frequency for readout in stored}


def reassigned_to(
    member: str,
    mapping: ResonatorQubitMappingResult,
    withheld: Mapping[str, str],
    retained: Mapping[str, float | None],
) -> str | None:
    """Return the publishing qubit that took ``member``'s retained resonator, or None.

    A qubit that keeps its stored readout settings must not keep a resonator
    another qubit publishes, or both would read the same resonator downstream.
    """
    frequency = retained.get(member)
    if frequency is None:
        return None
    for other in mapping.mapped_qids:
        candidate = mapping.mapped_candidate(other)
        if other == member or other in withheld or candidate is None:
            continue
        if abs(candidate.frequency - frequency) < DUPLICATE_CANDIDATE_TOLERANCE:
            return other
    return None


def fill_outputs(
    output_parameters: dict[str, OutputParameterModel],
    candidate: ResonatorCandidate,
    window: QubitFrequencyWindowResult | None,
    execution_id: str,
) -> None:
    """Set the candidate's readout values and the window, dropping outputs that have none."""
    output_parameters["resonator_frequency"].value = candidate.frequency
    output_parameters["readout_amplitude"].value = candidate.readout_amplitude
    if candidate.optimal_power is not None and math.isfinite(candidate.optimal_power):
        output_parameters["optimal_power"].value = candidate.optimal_power
    else:
        del output_parameters["optimal_power"]
    if window is not None and window.window_min is not None and window.window_max is not None:
        output_parameters["qubit_frequency_window_min"].value = window.window_min
        output_parameters["qubit_frequency_window_max"].value = window.window_max
    else:
        del output_parameters["qubit_frequency_window_min"]
        del output_parameters["qubit_frequency_window_max"]
    for parameter in output_parameters.values():
        parameter.execution_id = execution_id


def log_outcomes(
    mapping: ResonatorQubitMappingResult,
    withheld: Mapping[str, str],
    qids: Sequence[str],
    task_name: str,
) -> None:
    """Log each measured qubit's outcome, or why its mapping is withheld."""
    for member in qids:
        outcome = mapping.outcomes[member]
        reason = withheld.get(member)
        if reason is not None:
            run_logger(logger).info(f"[{task_name}] qid={member} withheld: {reason}")
        else:
            run_logger(logger).info(
                f"[{task_name}] qid={member} {outcome.status}: {outcome.reason}"
            )


def spectroscopy_artifacts(raw: Mapping[str, Any]) -> list[Any]:
    """One raw-data artifact per measured (qubit, candidate) spectroscopy of one MUX result."""
    spectroscopy = raw.get("spectroscopy", {})
    artifacts = []
    for key, result in spectroscopy.items():
        data = getattr(result, "data", result)
        if not isinstance(data, Mapping):
            continue
        artifact = scan_raw_data(
            key,
            data.get("data", data.get("phases")),
            {
                "power_range": data.get("power_range"),
                "frequency_range": data.get("frequency_range"),
            },
            source_type="qubex.qubit_spectroscopy",
        )
        if artifact is not None:
            artifacts.append(artifact)
    return artifacts
