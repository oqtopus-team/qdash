"""MUX-level resonator-to-qubit mapping by few-power 1D qubit spectroscopy."""

from __future__ import annotations

import copy
import json
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, cast

import numpy as np
from typing_extensions import override

from qdash.analysis.spectroscopy import (
    DEFAULT_MIN_WINDOW_GHZ,
    MultiPowerMappingResult,
    QubitFrequencyWindowResult,
    ResonatorCandidate,
    ResonatorQubitMappingResult,
    create_mapping_grid_figure,
    detect_telegraph_columns,
    estimate_qubit_frequency_window,
    solve_resonator_qubit_mapping_multi_power,
    withheld_mapped_qids,
)
from qdash.common.mux_mapping import MuxMapping, canonical_qid
from qdash.common.units import Unit
from qdash.common.visualization.figure_metadata import set_figure_role
from qdash.datamodel.parameter_spec import inputs, outputs
from qdash.datamodel.task import (
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
    TaskDocumentation,
)
from qdash.workflow.calibtasks.base import PostProcessResult, RunResult
from qdash.workflow.calibtasks.qubex import params
from qdash.workflow.calibtasks.qubex.base import QubexTask
from qdash.workflow.calibtasks.qubex.quel3_workarounds import quel3_sweep_port_workaround
from qdash.workflow.engine.progress import ProgressPlan
from qdash.workflow.logging_config import run_logger

if TYPE_CHECKING:
    import plotly.graph_objs as go

    from qdash.workflow.engine.backend.qubex import QubexBackend

logger = logging.getLogger(__name__)

DEFAULT_MAPPING_FREQUENCY_STEP = 0.020
DEFAULT_MAPPING_POWER_RANGE = (-15, 5, 15)
"""Drive powers as ``np.arange`` arguments in dB: -15 and 0 dB."""
DEFAULT_MAPPING_WINDOW_WIDTH = DEFAULT_MIN_WINDOW_GHZ
DEFAULT_MAPPING_SHOTS = 512
DEFAULT_MAPPING_INTERVAL = 1024.0
DEFAULT_MAPPING_MIN_RESPONSE_SCORE = 5.0
DEFAULT_MAPPING_MIN_MARGIN_RATIO = 2.0
DEFAULT_RETRY_LOWER_POWER_OFFSETS_DB = (-10.0, -20.0)
"""Retry powers in dB below the lowest measured power for crosstalk-ambiguous MUXes."""
MIN_RETRY_DRIVE_POWER_DB = -60.0
MIN_RESONATOR_CANDIDATES = 2
DUPLICATE_CANDIDATE_TOLERANCE = 0.0005
# A mapped qubit publishes over a measured, unmapped holder of its resonator once
# its score there is this many times the holder's; ``None`` always withholds.
WITHHELD_OVERRIDE_RATIO: float | None = 5.0
"""Candidates closer than this (GHz) are the same resonator stored on two qubits."""
WINDOW_EDGE_MARGIN_GHZ = 0.10
"""Padding around the detected response cluster, as in CheckQubitFrequencyWindow."""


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


class CheckResonatorQubitMapping(QubexTask):
    """Map the resonators of a MUX to its qubits.

    CheckResonatorSpectroscopy writes one resonator frequency, readout amplitude
    and optimal power to each qubit of a MUX from an assumed frequency order.
    This MUX-level task verifies that order: it drives each qubit at a few drive
    powers (default -15 and 0 dB) with a coarse 1D frequency sweep while reading
    out at each resonator candidate, one pair at a time, and assigns each qubit
    the candidate whose readout shows its response. Only verified mappings are
    written. The traces of each mapped pair also give the qubit's frequency
    window for CheckQubitSpectroscopy, so no separate CheckQubitFrequencyWindow
    run is needed.

    Note: task_type remains "qubit" for frontend compatibility, but
    is_mux_level=True indicates this task runs once per MUX.
    """

    name: str = "CheckResonatorQubitMapping"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "MUX-level check of which resonator reads which qubit. It takes the readout "
            "settings stored on the MUX's qubits as resonator candidates, runs a coarse 1D "
            "qubit spectroscopy at a few drive powers (default -15 and 0 dB) for every qubit "
            "and candidate pair one at a time, and solves the one-to-one assignment with the "
            "strongest responses averaged over powers. When a single power, tried from the "
            "lowest, maps more qubits than the average (for example because crosstalk "
            "saturates the highest power), that power's assignment is used. When a qubit wins a "
            "candidate but stays ambiguous, typically from drive crosstalk, the MUX is "
            "remeasured at lower drive powers (retry_lower_power_offsets_db) until it is "
            "not. Each qubit whose mapping is unambiguous gets its candidate's resonator_frequency (also published as "
            "readout_frequency), readout_amplitude and optimal_power, plus "
            "qubit_frequency_window_min and qubit_frequency_window_max when its response "
            "locates a frequency window. It does not estimate qubit frequencies."
        ),
        when_to_use=(
            "Run it after CheckResonatorSpectroscopy and before CheckQubitSpectroscopy when "
            "the MUX's resonator frequency order is unknown or suspected to be wrong. It "
            "replaces CheckQubitFrequencyWindow for mapped qubits. A qubit with no response "
            "or an ambiguous response fails and keeps its stored values."
        ),
        prerequisites=(
            "readout_frequency (or resonator_frequency) and readout_amplitude are stored on "
            "at least two qubits of the MUX, normally by CheckResonatorSpectroscopy. The "
            "representative qubit may have none.",
        ),
    )
    is_mux_level: bool = True
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        # Optional: the candidates come from every MUX qubit, so the representative
        # may have no stored resonator. An explicit override replaces its candidate.
        params.readout_frequency.optional(fallback_parameter_names=("resonator_frequency",)),
        params.readout_amplitude.optional(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "frequency_range": RunParameterSpec(
            unit=Unit.GHz,
            value_type="np.arange",
            default=None,
            description=(
                "Drive frequency range as [start, stop, step] in GHz. Leave blank to use the "
                "connected control box's qubex default band with frequency_step as the step."
            ),
        ),
        "resonator_candidates": RunParameterSpec(
            unit=Unit.none,
            value_type="str",
            default=None,
            description=(
                "Readout settings of the MUX qubits as a JSON array of objects with qid, "
                "readout_frequency (GHz), readout_amplitude (a.u.) and optional "
                "optimal_power (dB). Leave blank to read them from the stored calibration "
                "before the run; the resolved list is recorded, so a re-execution measures "
                "the same candidates."
            ),
        ),
        "frequency_step": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=DEFAULT_MAPPING_FREQUENCY_STEP,
            description=(
                "Drive frequency step in GHz used when frequency_range is blank. The default "
                "0.020 GHz is coarse because the high-power response is broad."
            ),
        ),
        "power_range": RunParameterSpec(
            unit=Unit.dB,
            value_type="np.arange",
            default=DEFAULT_MAPPING_POWER_RANGE,
            description=(
                "Few-power drive sweep as [start, stop, step] in dB (stop is exclusive), every "
                "power at most 0 dB (control amplitude 1.0). The default [-15, 5, 15] measures "
                "-15 and 0 dB; the mapping uses scores averaged over powers unless a single "
                "power maps more qubits."
            ),
        ),
        "drive_power": RunParameterSpec(
            unit=Unit.dB,
            value_type="float",
            default=None,
            description=(
                "Single drive power in dB, at most 0 dB. When set, only this power is measured "
                "instead of power_range. Leave blank to use power_range."
            ),
        ),
        "retry_lower_power_offsets_db": RunParameterSpec(
            unit=Unit.dB,
            value_type="list",
            default=DEFAULT_RETRY_LOWER_POWER_OFFSETS_DB,
            description=(
                "Negative offsets in dB from the lowest measured power, tried in order (floored "
                "at -60 dB) while a qubit that wins a candidate stays ambiguous. Ignored when "
                "drive_power is set; an empty list disables the retry."
            ),
        ),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=DEFAULT_MAPPING_SHOTS,
            description="Number of shots per drive frequency",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=DEFAULT_MAPPING_INTERVAL,
            description="Time interval between shots",
        ),
        "simultaneous_drive": RunParameterSpec(
            unit=Unit.au,
            value_type="bool",
            default=True,
            description=(
                "Whether control and readout pulses start together. "
                "False starts readout after the control pulse ends."
            ),
        ),
        "min_response_score": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=DEFAULT_MAPPING_MIN_RESPONSE_SCORE,
            description=(
                "Minimum trace score of a significant response. The score is the area of the "
                "robust phase z-score above 3 sigma, so pure noise scores near 0."
            ),
        ),
        "min_margin_ratio": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=DEFAULT_MAPPING_MIN_MARGIN_RATIO,
            description=(
                "Minimum ratio by which a qubit's selected assignment must beat every "
                "alternative that moves the qubit. Lower margins are reported as ambiguous."
            ),
        ),
        "window_width": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=DEFAULT_MAPPING_WINDOW_WIDTH,
            description=(
                "Minimum width in GHz of the qubit frequency window published for each mapped "
                "qubit, centered on its response (default 1.2 GHz, as in "
                "CheckQubitFrequencyWindow)."
            ),
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.resonator_frequency.publish(
            "resonator_frequency", "readout_frequency"
        ).with_description("Resonator frequency of the candidate mapped to this qubit"),
        params.readout_amplitude.with_description(
            "Readout amplitude stored with the candidate mapped to this qubit"
        ),
        params.optimal_power.with_description(
            "Optimal readout power stored with the candidate mapped to this qubit; "
            "omitted when the candidate has none."
        ),
        params.qubit_frequency_window_min.with_description(
            "Lower bound of the CheckQubitSpectroscopy search range, from the mapped pair's "
            "traces; omitted when no frequency window is located."
        ),
        params.qubit_frequency_window_max.with_description(
            "Upper bound of the CheckQubitSpectroscopy search range, from the mapped pair's "
            "traces; omitted when no frequency window is located."
        ),
    )

    def get_progress_plan(self) -> ProgressPlan:
        """One qubit spectroscopy per measured pair: 2x2 up to 4x4 in a MUX."""
        return ProgressPlan(4, 16)

    # ------------------------------------------------------------------ settings

    def _run_value(self, name: str) -> Any:
        parameter = self.run_parameters.get(name)
        if parameter is None:
            # Snapshots recorded before the parameter existed use its default.
            parameter = self.run_spec[name].create_model()
        return None if parameter.value is None else parameter.get_value()

    def _frequency_range(self) -> Any:
        """Return the drive sweep, or None to let qubex choose its default band."""
        parameter = self.run_parameters["frequency_range"]
        return None if parameter.value is None else parameter.get_value()

    def _drive_powers(self) -> np.ndarray:
        """Return the measured drive powers in dB, ascending and without duplicates.

        An explicit ``drive_power`` measures that single power instead of
        ``power_range``, as runs recorded before ``power_range`` existed did.
        """
        drive_power = self._run_value("drive_power")
        if drive_power is not None:
            name, raw = "drive_power", np.array([float(drive_power)])
        else:
            power_range = self._run_value("power_range")
            name = "power_range"
            raw = np.asarray([] if power_range is None else power_range, dtype=float).ravel()
        if raw.size == 0:
            raise ValueError(f"{name} must contain at least one drive power")
        if not np.all(np.isfinite(raw)) or np.any(raw > 0.0):
            raise ValueError(
                f"{name} must be finite and at most 0 dB (amplitude 1.0), got {raw.tolist()}"
            )
        return np.unique(raw)

    def _retry_powers(self, powers: np.ndarray) -> list[float]:
        """Return the lower drive powers to retry, in order and not yet measured."""
        offsets = [
            float(offset) for offset in self._run_value("retry_lower_power_offsets_db") or []
        ]
        if not all(math.isfinite(offset) and offset < 0.0 for offset in offsets):
            raise ValueError(
                f"retry_lower_power_offsets_db must be finite and negative, got {offsets}"
            )
        retry: list[float] = []
        for offset in offsets:
            power = max(float(powers.min()) + offset, MIN_RETRY_DRIVE_POWER_DB)
            if not any(math.isclose(power, p, abs_tol=1e-6) for p in [*powers, *retry]):
                retry.append(power)
        return retry

    def _validated_settings(self) -> tuple[np.ndarray, list[float], float, float, float]:
        """Return ``(powers, retry_powers, min_response_score, min_margin_ratio, window_width)``.

        ``retry_powers`` is empty when an explicit ``drive_power`` is set.
        """
        powers = self._drive_powers()
        retry_powers = self._retry_powers(powers)
        if self._run_value("drive_power") is not None:
            retry_powers = []
        min_response_score = float(self._run_value("min_response_score"))
        if not math.isfinite(min_response_score) or min_response_score <= 0.0:
            raise ValueError(
                f"min_response_score must be finite and positive, got {min_response_score}"
            )
        min_margin_ratio = float(self._run_value("min_margin_ratio"))
        if not math.isfinite(min_margin_ratio) or min_margin_ratio < 1.0:
            raise ValueError(
                f"min_margin_ratio must be finite and at least 1.0, got {min_margin_ratio}"
            )
        window_width = float(self._run_value("window_width"))
        if not math.isfinite(window_width) or window_width <= 0.0:
            raise ValueError(f"window_width must be finite and positive, got {window_width}")
        return powers, retry_powers, min_response_score, min_margin_ratio, window_width

    @override
    def resolve_run_parameters(self, backend: QubexBackend, qid: str) -> None:
        """Record the effective drive sweep and stored candidates before the run."""
        super().resolve_run_parameters(backend, qid)
        self._resolve_frequency_range(backend, qid)
        self._resolve_stored_readouts(backend, qid)

    def _resolve_frequency_range(self, backend: QubexBackend, qid: str) -> None:
        parameter = self.run_parameters["frequency_range"]
        if parameter.value is not None:
            return
        step = float(self._run_value("frequency_step"))
        if not math.isfinite(step) or step <= 0.0:
            raise ValueError(f"frequency_step must be finite and positive, got {step}")

        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        system = exp.ctx.experiment_system
        box = system.get_control_box_for_qubit(label)
        start, stop, _default_step = box.traits.default_control_frequency_range
        effective_stop = float(stop)
        get_readout_box = getattr(system, "get_readout_box_for_qubit", None)
        if callable(get_readout_box):
            readout_box = get_readout_box(label)
            readout_start = float(readout_box.traits.default_readout_frequency_range[0])
            if math.isfinite(readout_start):
                effective_stop = max(effective_stop, readout_start)
        parameter.value = (float(start), effective_stop, step)

    # ------------------------------------------------------------------ candidates

    def _mux_qids(self, backend: QubexBackend, qid: str) -> list[str]:
        """Members of ``qid``'s MUX in local slot order, from the pinned MUX mapping."""
        resolve = getattr(backend, "ensure_mux_mapping_compatible", None)
        mapping = resolve() if callable(resolve) else None
        if not isinstance(mapping, MuxMapping):
            mapping = MuxMapping.legacy()
        return list(mapping.qids_of(mapping.mux_of(qid)))

    def _stored_calibration(self, backend: QubexBackend, qid: str) -> Mapping[str, Any]:
        """Return the qubit's stored calibration values, or an empty mapping."""
        project_id = backend.config.get("project_id")
        chip_id = backend.config.get("chip_id")
        if not project_id or not chip_id:
            return {}
        from qdash.repository.qubit import MongoQubitCalibrationRepository

        return MongoQubitCalibrationRepository().get_calibration_data(
            project_id=project_id, chip_id=chip_id, qid=qid
        )

    @staticmethod
    def _stored_value(data: Mapping[str, Any], *names: str) -> float | None:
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

    def _resolve_stored_readouts(self, backend: QubexBackend, qid: str) -> list[StoredReadout]:
        """Return the MUX qubits' stored readout settings, recording them once.

        A recorded value (from a snapshot or an explicit override) is used as is,
        so a re-execution never reads the current calibration. Otherwise the
        stored calibration of every MUX qubit is read and recorded as JSON.
        """
        parameter = self.run_parameters.get("resonator_candidates")
        if parameter is None:
            # Snapshots recorded before this parameter existed.
            parameter = self.run_spec["resonator_candidates"].create_model()
            self.run_parameters["resonator_candidates"] = parameter
        mux_qids = self._mux_qids(backend, qid)
        if parameter.value is not None and str(parameter.value).strip():
            readouts = parse_stored_readouts(str(parameter.value))
            outside = [readout.qid for readout in readouts if readout.qid not in mux_qids]
            if outside:
                raise ValueError(
                    f"resonator_candidates lists qids {outside} outside MUX qubits {mux_qids}"
                )
            return readouts

        readouts = []
        for member in mux_qids:
            data = self._stored_calibration(backend, member)
            readout = StoredReadout(
                qid=member,
                readout_frequency=self._stored_value(
                    data, "readout_frequency", "resonator_frequency"
                ),
                readout_amplitude=self._stored_value(data, "readout_amplitude"),
                optimal_power=self._stored_value(data, "optimal_power"),
            )
            if readout.readout_frequency is None and readout.readout_amplitude is None:
                continue
            readouts.append(readout)
        parameter.value = json.dumps([readout.to_json() for readout in readouts])
        return readouts

    def _effective_readouts(self, qid: str, stored: list[StoredReadout]) -> list[StoredReadout]:
        """Apply the representative's explicit input overrides to the stored settings.

        A stored optimal power belongs to the stored frequency and amplitude, so it
        is dropped when the override moves either of them.
        """
        representative = canonical_qid(qid)
        frequency = self._input_value("readout_frequency", None)
        amplitude = self._input_value("readout_amplitude", None)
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

    @staticmethod
    def _candidates_from(readouts: list[StoredReadout]) -> list[ResonatorCandidate]:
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

    def _input_value(self, name: str, fallback: float | None) -> float | None:
        parameter = self.input_parameters.get(name)
        if parameter is None or parameter.value is None:
            return fallback
        try:
            value = float(parameter.value)
        except (TypeError, ValueError):
            return fallback
        return value if math.isfinite(value) else fallback

    @staticmethod
    def _loaded_qubit_labels(exp: Any) -> set[str] | None:
        labels = getattr(exp, "qubit_labels", None)
        if isinstance(labels, (list, tuple, set, frozenset)):
            return {str(label) for label in labels}
        return None

    # ------------------------------------------------------------------ measurement

    @staticmethod
    def _as_phase(values: Any) -> np.ndarray:
        """Return phases in rad; complex IQ signals are converted with ``np.angle``."""
        array = np.asarray(values)
        if np.iscomplexobj(array):
            return np.asarray(np.angle(array), dtype=float)
        return np.asarray(array, dtype=float)

    @classmethod
    def _extract_1d_trace(cls, result: Any) -> tuple[np.ndarray, np.ndarray]:
        """Return ``(frequencies, phases)`` of a single-power qubit spectroscopy.

        ``qubit_spectroscopy`` returns ``data`` with shape ``(n_powers, n_freqs)``;
        with one power the trace is its only row. A complex trace is read as IQ
        signals and converted to phase rather than dropping its imaginary part.
        """
        data = getattr(result, "data", result)
        if not isinstance(data, Mapping):
            raise TypeError("qubit_spectroscopy returned no data mapping")
        frequencies = np.asarray(data["frequency_range"], dtype=float).ravel()
        if "data" in data:
            phases = np.atleast_2d(cls._as_phase(data["data"]))[0]
        elif "phases" in data:
            phases = cls._as_phase(data["phases"]).ravel()
        else:
            raise ValueError("qubit_spectroscopy result has no phase data")
        if phases.size != frequencies.size:
            raise ValueError(
                f"qubit_spectroscopy returned {phases.size} phases for "
                f"{frequencies.size} frequencies"
            )
        return frequencies, phases

    @classmethod
    def _extract_traces(cls, result: Any, expected_powers: int) -> tuple[np.ndarray, np.ndarray]:
        """Return ``(frequencies, phases)`` with phases shaped ``(expected_powers, n_freqs)``.

        A 1D trace is read as a single power row. Complex traces are read as IQ
        signals and converted to phase.
        """
        data = getattr(result, "data", result)
        if not isinstance(data, Mapping):
            raise TypeError("qubit_spectroscopy returned no data mapping")
        frequencies = np.asarray(data["frequency_range"], dtype=float).ravel()
        if "data" in data:
            phases = np.atleast_2d(cls._as_phase(data["data"]))
        elif "phases" in data:
            phases = np.atleast_2d(cls._as_phase(data["phases"]))
        else:
            raise ValueError("qubit_spectroscopy result has no phase data")
        if phases.shape != (expected_powers, frequencies.size):
            raise ValueError(
                f"qubit_spectroscopy returned phases of shape {phases.shape}, expected "
                f"({expected_powers}, {frequencies.size})"
            )
        return frequencies, phases

    def _measure_pair(
        self,
        exp: Any,
        label: str,
        candidate: ResonatorCandidate,
        frequency_range: Any,
        power_range: np.ndarray,
    ) -> Any:
        """Drive one qubit while reading out at one candidate, without multiplexing."""
        with self._modified_qubit_readout_frequencies(
            exp,
            qubit_label=label,
            frequency_overrides={"R" + label: candidate.frequency},
        ):
            return exp.qubit_spectroscopy(
                label,
                frequency_range=frequency_range,
                power_range=power_range,
                readout_amplitude=candidate.readout_amplitude,
                readout_frequency=candidate.frequency,
                n_shots=self._run_value("shots"),
                shot_interval=self._run_value("interval"),
                plot=False,
                save_image=False,
                simultaneous_drive=self._run_value("simultaneous_drive"),
            )

    def _measure_power_grid(
        self,
        exp: Any,
        labels: Mapping[str, str],
        candidates: list[ResonatorCandidate],
        frequency_range: Any,
        powers: np.ndarray,
        frequencies: np.ndarray | None,
        spectroscopy: dict[str, Any],
        key_suffix: str = "",
    ) -> tuple[np.ndarray | None, list[list[list[np.ndarray]]]]:
        """Measure every (qubit, candidate) pair at ``powers``.

        Returns the swept frequencies (checked against ``frequencies`` when
        given) and one ``[qubit][candidate]`` grid of phase traces per power.
        """
        traces_by_power: list[list[list[np.ndarray]]] = [[] for _ in powers]
        for label in labels.values():
            for power_grid in traces_by_power:
                power_grid.append([])
            with quel3_sweep_port_workaround(exp, label):
                for candidate in candidates:
                    result = self._measure_pair(exp, label, candidate, frequency_range, powers)
                    key = f"{label}@C{candidate.candidate_index}"
                    spectroscopy[key + key_suffix] = result
                    pair_frequencies, phases = self._extract_traces(result, powers.size)
                    if frequencies is None:
                        frequencies = pair_frequencies
                    elif pair_frequencies.shape != frequencies.shape or not np.allclose(
                        pair_frequencies, frequencies
                    ):
                        raise ValueError(f"{key} swept different frequencies from the first pair")
                    for power_grid, power_phases in zip(traces_by_power, phases, strict=True):
                        power_grid[-1].append(power_phases)
        return frequencies, traces_by_power

    @staticmethod
    def _has_crosstalk_ambiguity(mapping: ResonatorQubitMappingResult) -> bool:
        """Whether a qubit won a candidate but missed ``min_margin_ratio``."""
        return any(
            outcome.status == "ambiguous" and outcome.candidate_position is not None
            for outcome in mapping.outcomes.values()
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        """Measure every (qubit, candidate) pair of the MUX and solve the mapping."""
        powers, retry_powers, min_response_score, min_margin_ratio, window_width = (
            self._validated_settings()
        )
        exp = self.get_experiment(backend)
        mux_qids = self._mux_qids(backend, qid)
        stored = self._resolve_stored_readouts(backend, qid)
        candidates = self._candidates_from(self._effective_readouts(qid, stored))
        if len(candidates) < MIN_RESONATOR_CANDIDATES:
            raise ValueError(
                f"{self.name} needs at least {MIN_RESONATOR_CANDIDATES} resonator candidates "
                f"stored on MUX qubits {mux_qids}, found {len(candidates)}; run "
                "CheckResonatorSpectroscopy first"
            )

        loaded = self._loaded_qubit_labels(exp)
        labels: dict[str, str] = {}
        for member in mux_qids:
            label = self.get_qubit_label(backend, member)
            if loaded is not None and label not in loaded:
                run_logger(logger).warning(
                    f"{label} (qid={member}) is not loaded; it is not measured"
                )
                continue
            labels[member] = label
        if not labels:
            raise ValueError(f"No qubit of MUX {mux_qids} is loaded in the experiment")
        measured_qids = list(labels)

        run_logger(logger).info(
            f"[{self.name}] MUX qubits={measured_qids} candidates="
            + ", ".join(
                f"C{c.candidate_index}={c.frequency:.6f} GHz (from qid={c.source_qid})"
                for c in candidates
            )
        )

        frequency_range = self._frequency_range()
        spectroscopy: dict[str, Any] = {}
        measured, traces_by_power = self._measure_power_grid(
            exp, labels, candidates, frequency_range, powers, None, spectroscopy
        )
        frequencies = np.array([]) if measured is None else measured

        def solve() -> MultiPowerMappingResult:
            return solve_resonator_qubit_mapping_multi_power(
                frequencies,
                traces_by_power,
                measured_qids,
                candidates,
                powers=powers.tolist(),
                min_response_score=min_response_score,
                min_margin_ratio=min_margin_ratio,
            )

        selection = solve()
        for retry_power in retry_powers:
            if not self._has_crosstalk_ambiguity(selection.mapping):
                break
            run_logger(logger).info(
                f"[{self.name}] a qubit that wins a candidate is still ambiguous; "
                f"retrying at the lower drive power {retry_power:g} dB"
            )
            _, retry_grids = self._measure_power_grid(
                exp,
                labels,
                candidates,
                frequency_range,
                np.array([retry_power], dtype=float),
                frequencies,
                spectroscopy,
                key_suffix=f"@{retry_power:.12g}dB",  # distinct beyond the 1e-6 dB dedup
            )
            # Keep powers ascending so traces_by_power[-1] stays the highest power.
            order = np.argsort(np.append(powers, retry_power), kind="stable")
            powers = np.append(powers, retry_power)[order]
            traces_by_power = [[*traces_by_power, *retry_grids][index] for index in order]
            selection = solve()
        mapping = selection.mapping
        if selection.selected_power is not None:
            run_logger(logger).info(
                f"[{self.name}] using the {selection.selected_power:g} dB mapping "
                f"({len(mapping.mapped_qids)} mapped) instead of the power-averaged mapping "
                f"({len(selection.mean_mapping.mapped_qids)} mapped)"
            )
        # Unpublished qubits keep their stored resonator, so a mapped qubit must not
        # publish a resonator that one of them still holds, unless the holder was
        # measured unmapped and scores far below the mapped qubit on it.
        retained: dict[str, float | None] = {}
        retained.update(dict.fromkeys(mux_qids))
        retained.update({readout.qid: readout.readout_frequency for readout in stored})
        withheld = withheld_mapped_qids(
            mapping,
            retained,
            tolerance=DUPLICATE_CANDIDATE_TOLERANCE,
            min_override_ratio=WITHHELD_OVERRIDE_RATIO,
        )
        windows = self._estimate_windows(
            frequencies, powers, traces_by_power, mapping, withheld, window_width
        )
        figure = create_mapping_grid_figure(
            frequencies,
            traces_by_power[-1],
            mapping,
            [labels[member] for member in measured_qids],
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
        for member in measured_qids:
            outcome = mapping.outcomes[member]
            reason = withheld.get(member)
            if reason is not None:
                run_logger(logger).info(f"[{self.name}] qid={member} withheld: {reason}")
            else:
                run_logger(logger).info(
                    f"[{self.name}] qid={member} {outcome.status}: {outcome.reason}"
                )

        self.save_calibration(backend)
        return RunResult(
            raw_result={
                "mapping": mapping,
                "summary": mapping.summary(),
                "withheld": withheld,
                "windows": windows,
                "fig": figure,
                "frequency_range": frequencies,
                "power_range": powers,
                "traces_by_power": traces_by_power,
                "qubit_labels": labels,
                "spectroscopy": spectroscopy,
            }
        )

    def _estimate_windows(
        self,
        frequencies: np.ndarray,
        powers: np.ndarray,
        traces_by_power: list[list[list[np.ndarray]]],
        mapping: ResonatorQubitMappingResult,
        withheld: Mapping[str, str],
        window_width: float,
    ) -> dict[str, QubitFrequencyWindowResult]:
        """Locate the frequency window of each published qubit from its mapped pair.

        Powers at which the mapped candidate's column was suppressed as telegraph
        noise are left out, because their traces would place the window on
        readout jumps instead of the qubit response. Only windows that were
        located are returned; a qubit without one still publishes its mapping.
        """
        telegraph_by_power = [
            detect_telegraph_columns(frequencies, grid) for grid in traces_by_power
        ]
        windows: dict[str, QubitFrequencyWindowResult] = {}
        for row, member in enumerate(mapping.qids):
            outcome = mapping.outcomes[member]
            column = outcome.candidate_position
            if outcome.status != "mapped" or column is None or member in withheld:
                continue
            clean = [index for index, flags in enumerate(telegraph_by_power) if not flags[column]]
            if not clean:
                run_logger(logger).warning(
                    f"[{self.name}] qid={member} has no frequency window: candidate "
                    f"C{column} is telegraph noise at every power"
                )
                continue
            window = estimate_qubit_frequency_window(
                frequencies,
                powers[clean],
                np.vstack([traces_by_power[index][row][column] for index in clean]),
                margin_ghz=WINDOW_EDGE_MARGIN_GHZ,
                min_window_ghz=window_width,
            )
            if window.succeeded and window.window_min is not None and window.window_max is not None:
                windows[member] = window
                run_logger(logger).info(f"[{self.name}] qid={member} {window.reason}")
            else:
                run_logger(logger).warning(
                    f"[{self.name}] qid={member} has no frequency window: {window.reason}"
                )
        return windows

    # ------------------------------------------------------------------ results

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Publish the mapped candidate of ``qid`` or fail without outputs.

        This is called for every qubit of the MUX. Only a ``"mapped"`` qubit gets
        output parameters; a qubit with no response, an ambiguous response or no
        measurement returns the grid figure and a validation error, so stored
        values that the mapping did not verify are never overwritten. A mapped
        qubit is also withheld when its resonator is still held by a qubit that
        does not publish, so two qubits never end up on one resonator. A published
        qubit also gets its frequency window when one was located.
        """
        raw = run_result.raw_result
        mapping = cast("ResonatorQubitMappingResult", raw["mapping"])
        figure = cast("go.Figure", raw["fig"])
        figures = [figure]
        member = canonical_qid(qid)

        outcome = mapping.outcome(member)
        error: str | None = None
        candidate = mapping.mapped_candidate(member)
        withheld_reason = raw.get("withheld", {}).get(member)
        if outcome is None:
            error = f"Resonator mapping did not measure qid={qid}"
        elif candidate is not None and withheld_reason is not None:
            error = f"Resonator mapping for qid={qid} is withheld: {withheld_reason}"
        elif candidate is None:
            error = f"Resonator mapping is {outcome.status} for qid={qid}: {outcome.reason}"
        elif not math.isfinite(candidate.frequency) or candidate.frequency <= 0.0:
            error = f"Invalid mapped resonator frequency for qid={qid}: {candidate.frequency}"
        elif not math.isfinite(candidate.readout_amplitude) or candidate.readout_amplitude <= 0.0:
            error = f"Invalid mapped readout amplitude for qid={qid}: {candidate.readout_amplitude}"
        if error is not None or candidate is None:
            message = error or f"Resonator mapping failed for qid={qid}"
            run_logger(logger).error(message)
            return PostProcessResult(
                output_parameters={}, figures=figures, validation_error=message
            )

        output_parameters = copy.deepcopy(self.output_parameters)
        output_parameters["resonator_frequency"].value = candidate.frequency
        output_parameters["readout_amplitude"].value = candidate.readout_amplitude
        if candidate.optimal_power is not None and math.isfinite(candidate.optimal_power):
            output_parameters["optimal_power"].value = candidate.optimal_power
        else:
            del output_parameters["optimal_power"]
        window = cast("dict[str, QubitFrequencyWindowResult]", raw.get("windows", {})).get(member)
        if window is not None and window.window_min is not None and window.window_max is not None:
            output_parameters["qubit_frequency_window_min"].value = window.window_min
            output_parameters["qubit_frequency_window_max"].value = window.window_max
        else:
            del output_parameters["qubit_frequency_window_min"]
            del output_parameters["qubit_frequency_window_max"]
        for parameter in output_parameters.values():
            parameter.execution_id = execution_id

        moved = (
            "" if candidate.source_qid == member else f" (moved from qid={candidate.source_qid})"
        )
        run_logger(logger).info(
            f"Mapped qid={qid} to resonator C{candidate.candidate_index} "
            f"{candidate.frequency:.6f} GHz{moved}, readout_amplitude="
            f"{candidate.readout_amplitude:.6f} a.u."
        )
        return PostProcessResult(output_parameters=output_parameters, figures=figures)
