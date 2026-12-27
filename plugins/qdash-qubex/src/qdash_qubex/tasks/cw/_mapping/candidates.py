"""Resonator candidates of a MUX for CheckResonatorQubitMapping.

Parses the recorded readout settings of the MUX qubits, turns them into
deduplicated resonator candidates, and, for multiplexed readout, groups the
candidates by readout band and assigns each a distinct capture channel.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from qdash.plugin_sdk import inputs, run_logger
from qdash.plugin_sdk.qubit import canonical_qid
from qdash_qubex import params
from qdash_qubex.analysis.spectroscopy import ResonatorCandidate
from qdash_qubex.tasks._multiplexed.sweep import (
    DEFAULT_MAX_READOUT_AMPLITUDE_SUM,
    MultiplexedReadout,
    group_resonators_by_readout_band,
)
from qdash_qubex.tasks._runtime.input_loading import resolve_stored_record

logger = logging.getLogger(__name__)

DUPLICATE_CANDIDATE_TOLERANCE = 0.0005
"""Candidates closer than this (GHz) are the same resonator stored on two qubits."""

ReadoutGroups = list[list[tuple[ResonatorCandidate, MultiplexedReadout]]]

_READOUT_FREQUENCY_SPEC = inputs(params.readout_frequency.optional())["readout_frequency"]
"""The GHz declaration stored readout frequencies are converted to, as task inputs are."""
"""Candidates read out together, each with the resonator channel that captures it."""


@dataclass(frozen=True)
class StoredReadout:
    """Readout settings a MUX qubit held before the mapping ran."""

    qid: str
    readout_frequency: float | None
    readout_amplitude: float | None
    optimal_power: float | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "qid": self.qid,
            "readout_frequency": self.readout_frequency,
            "readout_amplitude": self.readout_amplitude,
            "optimal_power": self.optimal_power,
        }


def _optional_number(entry: Mapping[str, Any], key: str, index: int) -> float | None:
    value = entry.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"resonator_candidates[{index}].{key} must be a number or null")  # noqa: TRY004  # malformed run parameter; parse_stored_readouts documents ValueError
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"resonator_candidates[{index}].{key} must be finite")
    return number


def parse_stored_readouts(text: str) -> list[StoredReadout]:
    """Parse the ``resonator_candidates`` run parameter.

    The value is a JSON array of objects with ``qid``, ``readout_frequency``
    (GHz), ``readout_amplitude`` (a.u.) and optionally ``optimal_power`` (dB);
    numbers may be null when the qubit has no stored value.

    Raises:
        ValueError: If the text is not such an array or a qid appears twice.
    """
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"resonator_candidates is not valid JSON: {exc}") from exc
    if not isinstance(payload, list):
        raise ValueError("resonator_candidates must be a JSON array of objects")  # noqa: TRY004  # malformed run parameter; parse_stored_readouts documents ValueError
    readouts: list[StoredReadout] = []
    seen: set[str] = set()
    for index, entry in enumerate(payload):
        if not isinstance(entry, Mapping):
            raise ValueError(f"resonator_candidates[{index}] must be an object")  # noqa: TRY004  # malformed run parameter; parse_stored_readouts documents ValueError
        qid = entry.get("qid")
        if isinstance(qid, bool) or not isinstance(qid, (str, int)) or str(qid) == "":
            raise ValueError(f"resonator_candidates[{index}].qid must be a qubit ID")
        member = canonical_qid(qid)
        if member in seen:
            raise ValueError(f"resonator_candidates lists qid={member} more than once")
        seen.add(member)
        readouts.append(
            StoredReadout(
                qid=member,
                readout_frequency=_optional_number(entry, "readout_frequency", index),
                readout_amplitude=_optional_number(entry, "readout_amplitude", index),
                optimal_power=_optional_number(entry, "optimal_power", index),
            )
        )
    return readouts


def stored_number(data: Mapping[str, Any], *names: str) -> float | None:
    """Return the first finite number stored under ``names``, or None.

    Each entry is either the number itself or a ``{"value": ...}`` mapping.
    """
    for name in names:
        entry = data.get(name)
        value = entry.get("value") if isinstance(entry, Mapping) else entry
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            return number
    return None


def stored_frequency_ghz(data: Mapping[str, Any], *names: str) -> float | None:
    """Return the first finite frequency stored under ``names``, in GHz, or None.

    Each entry is a ``{"value": ..., "unit": ...}`` record (a bare number has no
    unit) converted to GHz like a task input loaded from the database.

    Raises:
        ValueError: If a stored value has a missing, unknown or non-frequency unit,
            since its scale is then unknown.
    """
    for name in names:
        entry = data.get(name)
        record = entry if isinstance(entry, Mapping) else {"value": entry}
        if record.get("value") is None:
            continue
        try:
            model = resolve_stored_record(
                name,
                _READOUT_FREQUENCY_SPEC,
                {"value": record["value"], "unit": record.get("unit")},
            )
        except ValidationError:
            # A non-numeric or non-finite value is not a frequency; try the next name.
            continue
        if model is not None and model.value is not None:
            return float(model.value)
    return None


def read_stored_readouts(
    mux_qids: list[str], stored_calibration: Callable[[str], Mapping[str, Any]]
) -> list[StoredReadout]:
    """Return the readout settings stored on each MUX qubit that has any, in slot order.

    Frequencies are converted to GHz from their stored unit.

    Raises:
        ValueError: If a stored frequency has no convertible frequency unit.
    """
    readouts: list[StoredReadout] = []
    for member in mux_qids:
        data = stored_calibration(member)
        readout = StoredReadout(
            qid=member,
            readout_frequency=stored_frequency_ghz(
                data, "readout_frequency", "resonator_frequency"
            ),
            readout_amplitude=stored_number(data, "readout_amplitude"),
            optimal_power=stored_number(data, "optimal_power"),
        )
        if readout.readout_frequency is None and readout.readout_amplitude is None:
            continue
        readouts.append(readout)
    return readouts


def parse_mux_readouts(text: str, mux_qids: list[str]) -> list[StoredReadout]:
    """Parse a recorded ``resonator_candidates`` value that may list only MUX qubits."""
    readouts = parse_stored_readouts(text)
    outside = [readout.qid for readout in readouts if readout.qid not in mux_qids]
    if outside:
        raise ValueError(f"resonator_candidates lists qids {outside} outside MUX qubits {mux_qids}")
    return readouts


def apply_readout_override(
    representative: str,
    stored: list[StoredReadout],
    frequency: float | None,
    amplitude: float | None,
) -> list[StoredReadout]:
    """Apply the representative's explicit input overrides to the stored settings.

    A stored optimal power belongs to the stored frequency and amplitude, so it
    is dropped when the override moves either of them.
    """
    if frequency is None and amplitude is None:
        return list(stored)
    base = next(
        (readout for readout in stored if readout.qid == representative),
        StoredReadout(representative, None, None, None),
    )
    new_frequency = base.readout_frequency if frequency is None else frequency
    new_amplitude = base.readout_amplitude if amplitude is None else amplitude
    moved_frequency = frequency is not None and (
        base.readout_frequency is None
        or abs(frequency - base.readout_frequency) >= DUPLICATE_CANDIDATE_TOLERANCE
    )
    moved_amplitude = amplitude is not None and (
        base.readout_amplitude is None or not math.isclose(amplitude, base.readout_amplitude)
    )
    optimal_power = None if moved_frequency or moved_amplitude else base.optimal_power
    effective = StoredReadout(representative, new_frequency, new_amplitude, optimal_power)
    others = [readout for readout in stored if readout.qid != representative]
    return [effective, *others]


def candidates_from(readouts: list[StoredReadout]) -> list[ResonatorCandidate]:
    """Usable readout settings as candidates, sorted by frequency and deduplicated."""
    usable: list[StoredReadout] = []
    for readout in readouts:
        frequency = readout.readout_frequency
        amplitude = readout.readout_amplitude
        if frequency is None or frequency <= 0.0 or amplitude is None or amplitude <= 0.0:
            run_logger(logger).warning(
                f"qid={readout.qid} has no usable readout_frequency/"
                "readout_amplitude; it contributes no resonator candidate"
            )
            continue
        usable.append(readout)

    usable.sort(key=lambda readout: float(readout.readout_frequency or 0.0))
    unique: list[StoredReadout] = []
    for readout in usable:
        frequency = float(readout.readout_frequency or 0.0)
        previous = unique[-1] if unique else None
        if (
            previous is not None
            and abs(frequency - float(previous.readout_frequency or 0.0))
            < DUPLICATE_CANDIDATE_TOLERANCE
        ):
            run_logger(logger).warning(
                f"qid={readout.qid} stores the same resonator as "
                f"qid={previous.qid} ({frequency:.6f} GHz); keeping one candidate"
            )
            continue
        unique.append(readout)
    return [
        ResonatorCandidate(
            candidate_index=index,
            source_qid=readout.qid,
            frequency=float(readout.readout_frequency or 0.0),
            readout_amplitude=float(readout.readout_amplitude or 0.0),
            optimal_power=readout.optimal_power,
        )
        for index, readout in enumerate(unique)
    ]


def assign_readout_groups(
    candidates: list[ResonatorCandidate],
    labels: Mapping[str, str],
    *,
    max_span_ghz: float,
    max_amplitude_sum: float | None = DEFAULT_MAX_READOUT_AMPLITUDE_SUM,
) -> ReadoutGroups:
    """Group candidates by readout band and give each a distinct capture channel.

    Candidates are grouped by frequency, so any resonator order works, and a
    group is split before its summed readout amplitude exceeds
    ``max_amplitude_sum``; the amplitudes themselves are never lowered.
    Each candidate of a group captures on the resonator channel of a distinct
    loaded MUX qubit: its source qubit's channel when that is free, otherwise
    the first free one in slot order. The channel only selects the capture
    unit; the candidate's own frequency and amplitude are read out. A group
    never holds more candidates than there are channels.

    Args:
        candidates: Resonator candidates of the MUX.
        labels: Qubit label of each loaded MUX qid, in slot order.
        max_span_ghz: Largest readout frequency span of a group.
        max_amplitude_sum: Largest summed readout amplitude of a group of two or
            more candidates; ``None`` disables the cap.

    Raises:
        ValueError: If no channel is loaded, or ``max_span_ghz``,
            ``max_amplitude_sum`` or a candidate's readout amplitude is invalid.
    """
    channels = list(dict.fromkeys(labels.values()))
    if not channels:
        raise ValueError("Multiplexed readout needs at least one loaded resonator channel")
    groups = group_resonators_by_readout_band(
        candidates,
        frequency_of=lambda candidate: candidate.frequency,
        max_span_ghz=max_span_ghz,
        max_group_size=len(channels),
        amplitude_of=lambda candidate: candidate.readout_amplitude,
        max_amplitude_sum=max_amplitude_sum,
    )
    uncapped_count = len(
        group_resonators_by_readout_band(
            candidates,
            frequency_of=lambda candidate: candidate.frequency,
            max_span_ghz=max_span_ghz,
            max_group_size=len(channels),
        )
    )
    if len(groups) > uncapped_count:
        run_logger(logger).info(
            "readout amplitude cap %s splits the candidates into %d readout groups instead of %d",
            max_amplitude_sum,
            len(groups),
            uncapped_count,
        )
    readout_groups: ReadoutGroups = []
    for group in groups:
        free = list(channels)
        channel_of: dict[int, str] = {}
        for candidate in group:
            own = labels.get(candidate.source_qid)
            if own is not None and own in free:
                channel_of[candidate.candidate_index] = own
                free.remove(own)
        for candidate in group:
            if candidate.candidate_index not in channel_of:
                channel_of[candidate.candidate_index] = free.pop(0)
        readout_groups.append(
            [
                (
                    candidate,
                    MultiplexedReadout(
                        resonator_label="R" + channel_of[candidate.candidate_index],
                        readout_qubit_label=channel_of[candidate.candidate_index],
                        frequency=candidate.frequency,
                        readout_amplitude=candidate.readout_amplitude,
                    ),
                )
                for candidate in group
            ]
        )
    return readout_groups


def restrict_readout_groups(
    groups: ReadoutGroups, candidates: list[ResonatorCandidate]
) -> ReadoutGroups:
    """Keep only ``candidates`` in ``groups``, with their current readout settings.

    Candidates stay in the group and on the capture channel they were assigned,
    so a candidate measured alone is never multiplexed with another on a retry.
    Groups left empty are dropped.
    """
    by_index = {candidate.candidate_index: candidate for candidate in candidates}
    restricted: ReadoutGroups = []
    for group in groups:
        kept: list[tuple[ResonatorCandidate, MultiplexedReadout]] = []
        for candidate, readout in group:
            current = by_index.get(candidate.candidate_index)
            if current is None:
                continue
            kept.append(
                (
                    current,
                    dataclasses.replace(
                        readout,
                        frequency=current.frequency,
                        readout_amplitude=current.readout_amplitude,
                    ),
                )
            )
        if kept:
            restricted.append(kept)
    return restricted


def singleton_candidate_indices(groups: ReadoutGroups) -> set[int]:
    """Candidate indices read out alone, that is as single pairs, in ``groups``."""
    return {group[0][0].candidate_index for group in groups if len(group) == 1}


def describe_readout_groups(groups: ReadoutGroups) -> str:
    """Log text naming each group's candidates and their capture channels."""
    return " | ".join(
        ", ".join(
            f"C{candidate.candidate_index} on {readout.resonator_label}"
            for candidate, readout in group
        )
        for group in groups
    )
