"""MUX-level resonator-to-qubit mapping by few-power 1D qubit spectroscopy."""

from __future__ import annotations

import copy
import functools
import json
import logging
import math
from typing import TYPE_CHECKING, Any, ClassVar, cast

from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    ProgressPlan,
    RunParameterModel,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    TaskWarning,
    Unit,
    inputs,
    outputs,
    run_logger,
)
from qdash.plugin_sdk.qubit import canonical_qid
from qdash_qubex.analysis.spectroscopy import (
    DEFAULT_MIN_WINDOW_GHZ,
    DEFAULT_READOUT_POWER_RETRY_STEP_DB,
    QubitFrequencyWindowResult,
    ResonatorCandidate,
    ResonatorQubitMappingResult,
)
from qdash_qubex.config.mux_mapping import legacy_mux_qids
from qdash_qubex.tasks import params
from qdash_qubex.tasks._multiplexed.sweep import default_max_readout_span_ghz
from qdash_qubex.tasks._runtime.batch_strategy import CallableBatchStrategy
from qdash_qubex.tasks._runtime.figures import build_figures
from qdash_qubex.tasks.base import QubexTask
from qdash_qubex.tasks.cw._mapping.batch import (
    MuxMappingPlan,
    batch_artifacts,
    is_envelope,
    measure_mux_batch,
    mux_raw_result,
    mux_raw_results,
    swapped_parameters,
)
from qdash_qubex.tasks.cw._mapping.candidates import (
    StoredReadout,
    apply_readout_override,
    candidates_from,
    describe_readout_groups,
    parse_mux_readouts,
    read_stored_readouts,
    restrict_readout_groups,
)
from qdash_qubex.tasks.cw._mapping.measurement import MappingSweep, loaded_labels
from qdash_qubex.tasks.cw._mapping.readout_retry import (
    MappingState,
    retry_noisy_columns_at_lower_readout_power,
)
from qdash_qubex.tasks.cw._mapping.results import (
    fill_outputs,
    log_outcomes,
    mapping_figure,
    publication_error,
    reassigned_to,
    retained_frequencies,
    spectroscopy_artifacts,
    withholding_policy,
)
from qdash_qubex.tasks.cw._mapping.settings import (
    default_drive_sweep,
    validated_settings,
)
from qdash_qubex.tasks.cw._mapping.windows import estimate_mapped_windows

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from contextlib import AbstractContextManager

    import numpy as np
    import plotly.graph_objs as go

    from qdash_qubex.backend import QubexBackend
    from qdash_qubex.tasks.cw._mapping.candidates import ReadoutGroups
    from qdash_qubex.tasks.cw._mapping.measurement import GridMeasurement, MappingMeasurement
    from qdash_qubex.tasks.cw._mapping.settings import MappingSettings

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
MIN_RESONATOR_CANDIDATES = 2
# A mapped qubit publishes over a measured, unmapped holder of its resonator once
# its score there is this many times the holder's; ``None`` always withholds.
WITHHELD_OVERRIDE_RATIO: float | None = 5.0
PER_MUX_RUN_PARAMETERS = ("frequency_range", "resonator_candidates")
"""Run parameters resolved per MUX: a multi-MUX batch records and measures each MUX's own."""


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

    With ``multiplex_readout`` (Beta), the candidates of each readout-band group
    are read out together while a qubit is driven, through the temporary
    QDash-side sweep shim in ``_multiplexed/sweep.py``; the traces, solver and
    outputs are the same as with one pair at a time.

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
            "saturates the highest power), that power's assignment is used. Candidate columns "
            "that are ambiguous or show telegraph noise are first remeasured once at a lower "
            "readout power (readout_power_retry_step) at those drive powers, and that result "
            "is kept only when more qubits publish and none is lost. When a qubit still wins "
            "a candidate but stays ambiguous, typically from drive crosstalk, the MUX is then "
            "remeasured at lower drive powers (retry_lower_power_offsets_db) until it is "
            "not. Ranking counts only qubits that can publish, so a power whose extra "
            "assignment is withheld does not win. Qubits the selected power leaves unmapped "
            "are then solved again on the unused candidates at each higher power, so a weakly "
            "coupled qubit that responds only at a higher power is still mapped. Each qubit "
            "whose mapping is unambiguous gets its candidate's resonator_frequency (also "
            "published as "
            "readout_frequency), readout_amplitude and optimal_power, plus "
            "qubit_frequency_window_min and qubit_frequency_window_max when its response "
            "locates a frequency window. It does not estimate qubit frequencies. With "
            "multiplex_readout (Beta), the candidates within one readout band "
            "(max_readout_span_ghz) are read out together while each qubit is driven, "
            "instead of one pair at a time; if crosstalk stays ambiguous after the lower "
            "drive powers, only the still-ambiguous qubits are remeasured one pair at a time "
            "on the candidates that shared a band, starting at the lowest drive power and "
            "stepping down while crosstalk stays ambiguous. A higher drive power is remeasured "
            "only while a remeasured qubit shows no response, and a qubit that maps only at "
            "another already measured drive power reuses its multiplexed traces there without "
            "another sweep. The single-pair result is used only when it keeps every qubit "
            "that published before. The band defaults to 0.375 GHz on QuEL-1 and 0.95 GHz "
            "on QuEL-3."
        ),
        when_to_use=(
            "Run it after CheckResonatorSpectroscopy and before CheckQubitSpectroscopy when "
            "the MUX's resonator frequency order is unknown or suspected to be wrong. It "
            "replaces CheckQubitFrequencyWindow for mapped qubits. A qubit with no response, "
            "or whose mapping is withheld, fails and keeps its stored values. A qubit whose "
            "mapping stays ambiguous keeps its stored values too; with continue_on_ambiguous "
            "(default true) it completes with a warning so downstream tasks run on the "
            "provisional readout settings from CheckResonatorSpectroscopy, unless another "
            "published qubit takes its provisional resonator; with continue_on_ambiguous "
            "false it fails."
        ),
        prerequisites=(
            "readout_frequency (or resonator_frequency) and readout_amplitude are stored on "
            "at least two qubits of the MUX, normally by CheckResonatorSpectroscopy. The "
            "representative qubit may have none.",
        ),
        evaluation_guidance=(
            "Broadband noise across every qubit row on one candidate column, which leaves the "
            "mapping ambiguous or its margin_ratio low, is often caused by a readout_amplitude "
            "(optimal_power) set too high by the upstream CheckResonatorSpectroscopy. When "
            "provenance is enabled and available, compare that candidate's readout_amplitude "
            "and optimal_power in the provenance with prior runs of this chip. Consider lowering "
            "the readout power by 5 dB before calling the qubit dead. When you evaluate the upstream CheckResonatorSpectroscopy figures "
            "and it lists two, call qcal_evaluate with figure_indices: [1, 0] (raw first); with "
            "only one, use figure_index: 0."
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
        "readout_power_retry_step": RunParameterSpec(
            unit=Unit.dB,
            value_type="float",
            default=DEFAULT_READOUT_POWER_RETRY_STEP_DB,
            description=(
                "Readout power step in dB (at most 0) for a single automatic retry of "
                "candidate columns that are ambiguous or telegraph-noisy. Set to 0 or leave "
                "blank to disable retry."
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
        "multiplex_readout": RunParameterSpec(
            unit=Unit.none,
            value_type="bool",
            default=False,
            description=(
                "Beta. Read out every resonator candidate of a readout-band group in one "
                "measurement while driving a qubit, instead of one pair at a time. Candidates "
                "are grouped by frequency so each group spans at most max_readout_span_ghz; "
                "lower-power retries use the same groups. False measures one pair at a time."
            ),
        ),
        "max_readout_span_ghz": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=None,
            description=(
                "Largest readout frequency span in GHz of one simultaneous readout group when "
                "multiplex_readout is true. Leave blank to use the backend default, recorded "
                "before the run: 0.375 GHz fits QuEL-1's +/-200 MHz AWG range around a "
                "centered, NCO-quantized carrier, and 0.95 GHz fits QuEL-3's 1.0 GHz readout "
                "bandwidth with a 50 MHz margin."
            ),
        ),
        "continue_on_ambiguous": RunParameterSpec(
            unit=Unit.none,
            value_type="bool",
            default=True,
            description=(
                "What to do with a measured qubit whose mapping stays ambiguous. True completes "
                "it with a warning and keeps its stored readout settings, normally the "
                "provisional ones from CheckResonatorSpectroscopy, so downstream bring-up tasks "
                "still run. False fails it with a validation error. Qubits with no response or "
                "a withheld mapping fail either way, and so does an ambiguous qubit whose "
                "provisional resonator another published qubit takes."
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

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        # A batch resolves every representative on this one instance: the values
        # the previous qid auto-resolved, and each qid's resolved per-MUX values.
        self._auto_run_values: dict[str, Any] = {}
        self._batch_run_parameters: dict[str, dict[str, RunParameterModel]] = {}
        # The MUX members still running per representative, set by the executor
        # before a chunked batch; absent means every loaded member runs.
        self._batch_mux_participants: dict[str, list[str]] = {}

    def _prepare_batch_mux_participants(self, participants_by_rep: Mapping[str, list[str]]) -> None:
        """Record, per representative, the MUX members the next batch may drive.

        QDash's executor calls this before the batch run when a
        chunked batch fans results out; a member left out stopped after an earlier
        failure, so it is neither driven nor published. It still holds its stored
        resonator, which ``_prepare_mux`` keeps withheld from the other qubits.
        """
        self._batch_mux_participants = {
            rep: list(members) for rep, members in participants_by_rep.items()
        }

    def get_progress_plan(self) -> ProgressPlan:
        """One qubit spectroscopy per measured pair: 2x2 up to 4x4 in a MUX."""
        return ProgressPlan(4, 16)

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

    @override
    def resolve_run_parameters(self, backend: QubexBackend, qid: str) -> None:
        """Record the effective drive sweep, stored candidates and readout span before the run."""
        blank = {
            name
            for name in PER_MUX_RUN_PARAMETERS
            if name not in self.run_parameters or self.run_parameters[name].value is None
        }
        super().resolve_run_parameters(backend, qid)
        self._resolve_frequency_range(backend, qid)
        self._resolve_stored_readouts(backend, qid)
        self._resolve_max_readout_span(backend)
        self._auto_run_values = {name: self.run_parameters[name].value for name in blank}
        self._batch_run_parameters[qid] = {
            name: self.run_parameters[name].model_copy(deep=True) for name in PER_MUX_RUN_PARAMETERS
        }

    def _prepare_batch_inputs(self, backend: QubexBackend, qid: str) -> None:
        """Clear the per-MUX run parameters the previous batch qid resolved.

        Every representative of a batch resolves on this instance, so without
        this a second MUX would record and measure the first MUX's candidates
        and drive sweep. An explicit or replayed value differs from the
        auto-resolved one and is kept.
        """
        for name, value in self._auto_run_values.items():
            parameter = self.run_parameters.get(name)
            if parameter is not None and parameter.value == value:
                parameter.value = None

    def _run_parameters_of(self, qid: str) -> AbstractContextManager[None]:
        """Use ``qid``'s resolved per-MUX run parameters inside the block."""
        return swapped_parameters(self.run_parameters, self._batch_run_parameters.get(qid, {}))

    def _resolve_max_readout_span(self, backend: QubexBackend) -> None:
        """Record the backend's default readout span when multiplexing leaves it blank."""
        parameter = self.run_parameters.get("max_readout_span_ghz")
        if parameter is None or parameter.value is not None:
            return
        if self._run_value("multiplex_readout"):
            parameter.value = default_max_readout_span_ghz(self.get_experiment(backend))

    def _resolve_frequency_range(self, backend: QubexBackend, qid: str) -> None:
        parameter = self.run_parameters["frequency_range"]
        if parameter.value is not None:
            return
        step = float(self._run_value("frequency_step"))
        if not math.isfinite(step) or step <= 0.0:
            raise ValueError(f"frequency_step must be finite and positive, got {step}")
        exp = self.get_experiment(backend)
        parameter.value = default_drive_sweep(exp, self.get_qubit_label(backend, qid), step)

    def _mux_key(self, backend: QubexBackend, qid: str) -> str:
        """Key of ``qid``'s MUX in a batch envelope, from the pinned MUX mapping."""
        resolve = getattr(backend, "ensure_mux_mapping_compatible", None)
        if not callable(resolve):
            return str(int(qid) // 4)
        return str(resolve().mux_of(qid))

    def _mux_qids(self, backend: QubexBackend, qid: str) -> list[str]:
        """Members of ``qid``'s MUX in local slot order, from the pinned MUX mapping."""
        resolve = getattr(backend, "ensure_mux_mapping_compatible", None)
        if not callable(resolve):
            return legacy_mux_qids(qid)
        mapping = resolve()
        return list(mapping.qids_of(mapping.mux_of(qid)))

    def _stored_calibration(self, backend: QubexBackend, qid: str) -> Mapping[str, Any]:
        """Return the qubit's stored calibration values, or an empty mapping when none is bound."""
        return backend.get_qubit_calibration_data(qid)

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
            return parse_mux_readouts(str(parameter.value), mux_qids)
        readouts = read_stored_readouts(
            mux_qids, functools.partial(self._stored_calibration, backend)
        )
        parameter.value = json.dumps([readout.to_json() for readout in readouts])
        return readouts

    def _current_retained_frequencies(
        self, backend: QubexBackend, mux_qids: list[str]
    ) -> dict[str, float | None]:
        """Resonator frequency each MUX qubit holds in the current calibration, keyed by qid.

        ``resonator_candidates`` may be an explicit or replayed snapshot that no
        longer matches the calibration. A qubit that does not publish keeps what
        the calibration holds, so withholding and the ambiguous-qubit conflict
        check both read that.
        """
        current = read_stored_readouts(
            mux_qids, functools.partial(self._stored_calibration, backend)
        )
        return retained_frequencies(current)

    def _effective_readouts(self, qid: str, stored: list[StoredReadout]) -> list[StoredReadout]:
        """Apply the representative's explicit input overrides to the stored settings."""
        return apply_readout_override(
            canonical_qid(qid),
            stored,
            self._input_value("readout_frequency", None),
            self._input_value("readout_amplitude", None),
        )

    def _input_value(self, name: str, fallback: float | None) -> float | None:
        parameter = self.input_parameters.get(name)
        if parameter is None or parameter.value is None:
            return fallback
        try:
            value = float(parameter.value)
        except (TypeError, ValueError):
            return fallback
        return value if math.isfinite(value) else fallback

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

    def _max_readout_span(self, exp: Any) -> float:
        """The explicit readout span override, or the backend default when it is blank."""
        span = self._run_value("max_readout_span_ghz")
        return default_max_readout_span_ghz(exp) if span is None else float(span)

    def _sweep(
        self,
        exp: Any,
        labels: Mapping[str, str],
        withhold: Callable[[ResonatorQubitMappingResult], dict[str, str]],
    ) -> MappingSweep:
        return MappingSweep(
            exp=exp,
            labels=labels,
            frequency_range=self._frequency_range(),
            shots=self._run_value("shots"),
            interval=self._run_value("interval"),
            simultaneous_drive=self._run_value("simultaneous_drive"),
            multiplex_readout=bool(self._run_value("multiplex_readout")),
            max_readout_span_ghz=self._max_readout_span(exp),
            measure_pair=self._measure_pair,
            task_name=self.name,
            withhold=withhold,
        )

    def _measure_mapping(
        self,
        sweep: MappingSweep,
        candidates: list[ResonatorCandidate],
        settings: MappingSettings,
        readout_groups: ReadoutGroups | None,
        withhold: Callable[[ResonatorQubitMappingResult], dict[str, str]],
        initial: GridMeasurement | None = None,
    ) -> tuple[list[ResonatorCandidate], MappingMeasurement]:
        """Measure the MUX, running the retries from the cheapest to the costliest.

        A too-high stored readout power is fixed first, at the settings' powers
        only, so the lower drive powers and the single-pair fallback that follow
        (each only while crosstalk stays ambiguous) read out with the improved
        settings. ``initial`` supplies the grid at the settings' powers when a
        multi-MUX batch already swept it. Returns the candidates as last read
        out with the measurement.
        """
        measurement = (
            sweep.measure_initial(candidates, settings, readout_groups)
            if initial is None
            else sweep.measure_initial_with(candidates, settings, initial)
        )
        state = retry_noisy_columns_at_lower_readout_power(
            MappingState(
                candidates,
                measurement.traces_by_power,
                measurement.selection,
                withhold(measurement.selection.mapping),
            ),
            frequencies=measurement.frequencies,
            powers=measurement.powers,
            qids=list(sweep.labels),
            step_db=settings.readout_power_retry_step,
            thresholds=settings.thresholds,
            measure=sweep.retried_column_measurement(readout_groups),
            withhold=withhold,
            spectroscopy=measurement.spectroscopy,
            task_name=self.name,
        )
        candidates = state.candidates
        measurement = measurement._replace(
            traces_by_power=state.traces_by_power, selection=state.selection
        )
        if readout_groups is not None:
            # Carry an accepted retry's lower readout amplitude into the groups.
            readout_groups = restrict_readout_groups(readout_groups, candidates)
        measurement = sweep.retry_lower_drive_powers(
            measurement, candidates, settings, readout_groups
        )
        return candidates, sweep.fall_back_to_single_pairs(
            measurement, candidates, settings, readout_groups
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        """Measure every (qubit, candidate) pair of the MUX and solve the mapping."""
        return RunResult(raw_result=self._measure_mux(self._prepare_mux(backend, qid)))

    @functools.cached_property
    @override
    def batch_strategy(self) -> CallableBatchStrategy:
        """Maps every MUX of a batch with :meth:`_run_batch`."""
        return CallableBatchStrategy(
            self._run_batch,
            extract_raw_data=self._extract_batch_raw_data,
            prepare_inputs=self._prepare_batch_inputs,
            prepare_mux_participants=self._prepare_batch_mux_participants,
        )

    def _run_batch(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        """Map the MUX of every qid, sweeping the MUXes together where possible.

        Qids of one MUX run as :meth:`run` on the first. Several MUXes, such as
        the representatives of a ``parallel_batch`` chunk, are prepared one by
        one with their own recorded candidates and drive sweep; with
        ``multiplex_readout``, their initial sweep runs together, one local slot
        at a time (``_mapping/batch.py``), and each MUX's retries then run alone.
        Otherwise each MUX is measured in turn. The result maps each MUX key
        (``MUX_TARGETS_KEY``) to the label of its representative, which keys
        that MUX's single-run result. A MUX that cannot be prepared (for
        example with fewer than two candidates) is recorded under
        ``MUX_ERRORS_KEY`` and fails only its own qubits. A
        ``Quel3PortRestoreError`` always propagates.
        """
        try:
            qid_by_mux: dict[str, str] = {}
            for qid in qids:
                qid_by_mux.setdefault(self._mux_key(backend, qid), qid)
            if len(qid_by_mux) < 2:
                with self._run_parameters_of(qids[0]):
                    return self.run(backend, qids[0])

            def prepare(qid: str) -> MuxMappingPlan:
                with self._run_parameters_of(qid):
                    return self._prepare_mux(backend, qid, apply_inputs=False)

            return RunResult(
                raw_result=measure_mux_batch(
                    self.get_experiment(backend), qid_by_mux, prepare, self._measure_mux, self.name
                )
            )
        finally:
            # The participants belong to this batch only.
            self._batch_mux_participants = {}

    def _prepare_mux(
        self, backend: QubexBackend, qid: str, *, apply_inputs: bool = True
    ) -> MuxMappingPlan:
        """Resolve the candidates, labels, withholding and readout groups of ``qid``'s MUX.

        A multi-MUX batch passes ``apply_inputs=False``: batch execution resolves
        no per-qid inputs and rejects input overrides, so the shared input
        parameters belong to no representative in particular.
        """
        settings = validated_settings(self._run_value)
        exp = self.get_experiment(backend)
        mux_qids = self._mux_qids(backend, qid)
        stored = self._resolve_stored_readouts(backend, qid)
        candidates = candidates_from(
            self._effective_readouts(qid, stored) if apply_inputs else stored
        )
        if len(candidates) < MIN_RESONATOR_CANDIDATES:
            raise ValueError(
                f"{self.name} needs at least {MIN_RESONATOR_CANDIDATES} resonator candidates "
                f"stored on MUX qubits {mux_qids}, found {len(candidates)}; run "
                "CheckResonatorSpectroscopy first"
            )
        labels = self._driven_labels(
            loaded_labels(exp, mux_qids, functools.partial(self.get_qubit_label, backend)), qid
        )
        measured_qids = list(labels)
        run_logger(logger).info(
            f"[{self.name}] MUX qubits={measured_qids} candidates="
            + ", ".join(
                f"C{c.candidate_index}={c.frequency:.6f} GHz (from qid={c.source_qid})"
                for c in candidates
            )
        )

        # Candidates come from the recorded snapshot; what an unpublished qubit keeps
        # is what the calibration holds now, for withholding and postprocess alike.
        # Every MUX qubit counts, so an undriven stopped member still holds its own.
        retained = self._current_retained_frequencies(backend, mux_qids)
        withhold = withholding_policy(retained, mux_qids, WITHHELD_OVERRIDE_RATIO)
        sweep = self._sweep(exp, labels, withhold)
        readout_groups = sweep.readout_groups(candidates)
        if readout_groups is not None:
            run_logger(logger).info(
                f"[{self.name}] multiplexed readout groups: "
                + describe_readout_groups(readout_groups)
            )
        return MuxMappingPlan(
            qid=qid,
            label=self.get_qubit_label(backend, qid),
            mux_key=self._mux_key(backend, qid),
            mux_qids=mux_qids,
            settings=settings,
            candidates=candidates,
            retained=retained,
            withhold=withhold,
            sweep=sweep,
            readout_groups=readout_groups,
        )

    def _driven_labels(self, labels: dict[str, str], qid: str) -> dict[str, str]:
        """The loaded MUX qubits a batch may drive: only the participants it was given.

        A stopped member is never driven; it stays an unmeasured holder of its
        stored resonator, so no driven qubit can publish that resonator.
        """
        participants = self._batch_mux_participants.get(qid)
        if participants is None:
            return labels
        stopped = [member for member in labels if member not in participants]
        if stopped:
            run_logger(logger).info(
                f"[{self.name}] not driving stopped MUX qubits {stopped}; they keep their "
                "stored resonators"
            )
        driven = {member: label for member, label in labels.items() if member in participants}
        if not driven:
            raise ValueError(f"No running qubit of MUX {list(labels)} is loaded in the experiment")
        return driven

    def _measure_mux(
        self, plan: MuxMappingPlan, initial: GridMeasurement | None = None
    ) -> dict[str, Any]:
        """Measure and solve ``plan``'s MUX; the raw result one MUX's qids postprocess from."""
        settings, sweep, withhold = plan.settings, plan.sweep, plan.withhold
        labels = sweep.labels
        measured_qids = list(labels)
        candidates, measurement = self._measure_mapping(
            sweep, plan.candidates, settings, plan.readout_groups, withhold, initial
        )
        frequencies, powers, traces_by_power, selection, spectroscopy = measurement
        withheld = withhold(selection.mapping)
        mapping = selection.mapping
        if selection.selected_power is not None:
            run_logger(logger).info(
                f"[{self.name}] using the {selection.selected_power:g} dB mapping "
                f"({len(mapping.mapped_qids)} mapped) instead of the power-averaged mapping "
                f"({len(selection.mean_mapping.mapped_qids)} mapped)"
            )
        for member, index in selection.promoted_power_indices.items():
            run_logger(logger).info(
                f"[{self.name}] qid={member} is unmapped at the selected power and maps on an "
                f"unused candidate at the higher {powers[index]:g} dB drive power"
            )
        # Window estimation analyses the measured traces; its failure must not discard
        # the measurement before the executor saves it, and a qubit without a window
        # still publishes its mapping.
        try:
            windows = estimate_mapped_windows(
                frequencies,
                powers,
                traces_by_power,
                mapping,
                withheld,
                settings.window_width,
                self.name,
            )
        except Exception:
            logger.warning(
                "[%s] frequency window estimation failed; publishing mappings without windows",
                self.name,
                exc_info=True,
            )
            windows = {}
        log_outcomes(mapping, withheld, measured_qids, self.name)

        return {
            "mapping": mapping,
            "summary": mapping.summary(),
            "withheld": withheld,
            "retained_frequencies": plan.retained,
            "windows": windows,
            # The grid figure is drawn in postprocess so a plotting error cannot
            # discard the measurement; these are its inputs.
            "candidates": candidates,
            "figure_labels": [labels[member] for member in measured_qids],
            "frequency_range": frequencies,
            "power_range": powers,
            "traces_by_power": traces_by_power,
            "qubit_labels": labels,
            "spectroscopy": spectroscopy,
        }

    def _qid_raw(self, backend: QubexBackend, raw: Any, qid: str) -> dict[str, Any]:
        """The single-MUX result ``qid`` postprocesses from; a batch envelope holds several."""
        if is_envelope(raw):
            return mux_raw_result(raw, self._mux_key(backend, qid))
        return cast("dict[str, Any]", raw)

    @override
    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        """Return each measured (qubit, candidate) spectroscopy for saving before postprocess.

        Qubex returns the sweeps as plain arrays, which the generic extraction does not
        recognize, so each pair becomes one artifact named by its spectroscopy key. A
        batch envelope yields the pairs of every MUX it measured.
        """
        return [
            artifact
            for mux_raw in mux_raw_results(run_result.raw_result)
            for artifact in spectroscopy_artifacts(mux_raw)
        ]

    def _extract_batch_raw_data(
        self, backend: QubexBackend, run_result: RunResult, qids: list[str]
    ) -> dict[str, list[Any]]:
        """Each MUX's pair spectroscopy under the first batch qid of that MUX."""
        return batch_artifacts(
            run_result.raw_result,
            qids,
            functools.partial(self._mux_key, backend),
            spectroscopy_artifacts,
        )

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Publish the mapped candidate of ``qid`` or fail without outputs.

        This is called for every qubit of the MUX. Only a ``"mapped"`` qubit gets
        output parameters; a qubit with no response, an ambiguous response or no
        measurement returns the grid figure without outputs, so stored values that
        the mapping did not verify are never overwritten. Each fails with a
        validation error, except an ambiguous qubit under ``continue_on_ambiguous``,
        which completes with a warning so downstream tasks run on its provisional
        readout settings, unless a published qubit took its provisional resonator.
        A mapped
        qubit is also withheld when its resonator is still held by a qubit that
        does not publish, so two qubits never end up on one resonator. A published
        qubit also gets its frequency window when one was located.
        """
        raw = self._qid_raw(backend, run_result.raw_result, qid)
        mapping = cast("ResonatorQubitMappingResult", raw["mapping"])
        # Saved here, after the executor saved the raw data, rather than in run().
        self.save_calibration(backend)
        figures, figure_warnings = self._mapping_figures(raw, qid)
        member = canonical_qid(qid)
        candidate = mapping.mapped_candidate(member)
        withheld = cast("dict[str, str]", raw.get("withheld", {}))
        error = publication_error(qid, member, mapping, withheld.get(member))
        if error is not None or candidate is None:
            message = error or f"Resonator mapping failed for qid={qid}"
            outcome = mapping.outcome(member)
            # Read the calibration again: it may have changed while the MUX was swept.
            retained = self._current_retained_frequencies(backend, self._mux_qids(backend, qid))
            claimant = reassigned_to(member, mapping, withheld, retained)
            if claimant is not None:
                message += (
                    f"; its provisional resonator is published by qid={claimant}, so it "
                    "cannot keep the provisional readout settings"
                )
            elif (
                outcome is not None
                and outcome.status == "ambiguous"
                and bool(self._run_value("continue_on_ambiguous"))
            ):
                message += (
                    "; keeping the provisional readout settings from "
                    "CheckResonatorSpectroscopy for downstream tasks"
                )
                run_logger(logger).warning(message)
                return PostProcessResult(
                    output_parameters={},
                    figures=figures,
                    warnings=[
                        TaskWarning(code="ambiguous_resonator_mapping", message=message),
                        *figure_warnings,
                    ],
                )
            run_logger(logger).error(message)
            return PostProcessResult(
                output_parameters={},
                figures=figures,
                validation_error=message,
                warnings=figure_warnings,
            )

        output_parameters = copy.deepcopy(self.output_parameters)
        windows = cast("dict[str, QubitFrequencyWindowResult]", raw.get("windows", {}))
        fill_outputs(output_parameters, candidate, windows.get(member), execution_id)
        moved = (
            "" if candidate.source_qid == member else f" (moved from qid={candidate.source_qid})"
        )
        run_logger(logger).info(
            f"Mapped qid={qid} to resonator C{candidate.candidate_index} "
            f"{candidate.frequency:.6f} GHz{moved}, readout_amplitude="
            f"{candidate.readout_amplitude:.6f} a.u."
        )
        return PostProcessResult(
            output_parameters=output_parameters, figures=figures, warnings=figure_warnings
        )

    def _mapping_figures(
        self, raw: dict[str, Any], qid: str
    ) -> tuple[list[go.Figure], list[TaskWarning]]:
        """Draw the MUX grid figure once and share it with every qid of the MUX.

        A plotting error leaves the qid without figures and with a warning; the
        mapping result is still published.
        """
        cached = raw.get("fig")
        if cached is not None:
            return [cast("go.Figure", cached)], []
        figures, warnings = build_figures(
            lambda: [
                mapping_figure(
                    raw["frequency_range"],
                    raw["power_range"],
                    raw["traces_by_power"],
                    raw["mapping"],
                    raw["figure_labels"],
                    raw["candidates"],
                    raw.get("withheld", {}),
                    raw.get("windows", {}),
                )
            ],
            task_name=self.name,
            qid=qid,
        )
        if figures:
            raw["fig"] = figures[0]
        return figures, warnings
