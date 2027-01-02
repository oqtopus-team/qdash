import logging
from collections.abc import Mapping
from contextlib import ExitStack
from functools import cached_property
from typing import Any, ClassVar

from qubex.contrib.experiment import estimate_qubit_frequency_from_chevron_adaptive
from qubex.experiment.experiment_constants import DEFAULT_INTERVAL, DEFAULT_SHOTS
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    ProgressPlan,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    inputs,
    outputs,
    run_logger,
)
from qdash_qubex import params
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks._multiplexed.chevron import (
    multiplexed_adaptive_chevron,
    temporary_readout_amplitudes,
)
from qdash_qubex.tasks._multiplexed.sweep import (
    max_readout_span_ghz,
    record_default_max_readout_span,
)
from qdash_qubex.tasks._runtime.batch_runner import CallableBatchRunner, multiplexed_batch_spec
from qdash_qubex.tasks._runtime.quel3_workarounds import guard_quel3_execution
from qdash_qubex.tasks.base import (
    QubexTask,
    readout_duration_run_parameter,
)
from qdash_qubex.tasks.cw.check_control_amplitude import retry_amplitudes
from qdash_qubex.tasks.one_qubit_coarse._adaptive_chevron import (
    Attempt,
    AttemptLog,
    ChevronInputs,
    adaptive_result_data,
    attempt_log_message,
    attempt_summary,
    build_figures,
    empty_attempt_result,
    fitted_outputs,
    measurement_units,
    merge_unit_result,
    merged_result,
    parse_retry_power_offsets,
    resolve_chevron_inputs,
    select_attempt,
    target_amplitude_scale_bounds,
    validation_error,
)

logger = logging.getLogger(__name__)

DEFAULT_MINIMUM_PEAK_BACKGROUND_RMS_RATIO = 5.0
CONTROL_AMPLITUDE_MIN = 1e-4
CONTROL_AMPLITUDE_MAX = 1.0
DEFAULT_RETRY_POWER_OFFSETS_DB = (10.0, 20.0)
# Run parameters added after snapshots of this task were first recorded.
SNAPSHOT_DEFAULTED_RUN_PARAMETERS = (
    "retry_power_offsets_db",
    "multiplex_qubits",
    "max_readout_span_ghz",
    "allow_adjacent_multiplex",
)


class CheckAdaptiveChevron(QubexTask):
    """Estimate qubit frequency and control amplitude with an adaptive Chevron."""

    name: str = "CheckAdaptiveChevron"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Measures a coarse chevron (drive detuning versus pulse duration) over a wide "
            "window, extends the search to the side bands when the peak is weak, then "
            "remeasures a regular chevron with a rescaled amplitude. Qubex's matched-transform "
            "analysis gives qubit_frequency (also published as control_frequency) and "
            "control_amplitude. When a result fails validation (weak peak or a spurious "
            "low-amplitude arc), the measurement is repeated at higher drive powers "
            "(retry_power_offsets_db), stopping at the first pass. With multiplex_qubits (Beta), "
            "the qubits of one MUX are measured together, a readout-band pair at a time."
        ),
        when_to_use=(
            "Run it at the end of bring-up when the qubit frequency is known only to tens of "
            "MHz. Use CheckChevron instead when the frequency is already within its fixed ±50 "
            "MHz window."
        ),
        prerequisites=(
            (
                "control_frequency (or coarse_qubit_frequency), readout_frequency (or "
                "resonator_frequency), readout_amplitude, and coarse_control_amplitude are "
                "stored, normally by CheckQubitSpectroscopy and CheckControlAmplitude."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.control_frequency.required(fallback_parameter_names=("coarse_qubit_frequency",)),
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
        params.readout_amplitude,
        params.coarse_control_amplitude.required(
            greater_than_or_equal=CONTROL_AMPLITUDE_MIN, less_than_or_equal=CONTROL_AMPLITUDE_MAX
        ).with_description("Coarse control pulse amplitude"),
    )
    # Kept as entries, in declared order: readout_duration comes from a shared helper; the
    # threshold is read raw so an invalid value is rejected, and parse_retry_power_offsets
    # raises ValueError for every invalid offset.
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=DEFAULT_SHOTS // 4,
            description="Number of shots for adaptive chevron search and final sweeps",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=DEFAULT_INTERVAL,
            description="Time interval between shots",
        ),
        "minimum_peak_background_rms_ratio": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=DEFAULT_MINIMUM_PEAK_BACKGROUND_RMS_RATIO,
            description="Minimum final peak/background RMS ratio required to accept the result",
        ),
        "retry_power_offsets_db": RunParameterSpec(
            unit=Unit.dB,
            value_type="list",
            default=DEFAULT_RETRY_POWER_OFFSETS_DB,
            description=(
                "Drive-power offsets in dB above coarse_control_amplitude, tried in order "
                "only while no attempt passes validation. Amplitudes are capped at 1.0 a.u. "
                "and repeated amplitudes are skipped. Empty measures once."
            ),
        ),
        "multiplex_qubits": RunParameterSpec(
            unit=Unit.none,
            value_type="bool",
            default=False,
            description=(
                "Beta. Measure the qubits of one MUX together, a readout-band pair at a time "
                "(diagonal MUX slots first), through a temporary QDash-side shim. Steps then "
                "run this call as one batch per MUX; drive-power retries rerun only the "
                "qubits that failed. False measures one qubit at a time."
            ),
        ),
        "max_readout_span_ghz": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=None,
            description=(
                "Largest readout frequency span in GHz of qubits measured together when "
                "multiplex_qubits is true; a wider pair is measured one qubit at a time. Leave "
                "blank to use the backend default, recorded before the run: 0.375 GHz fits "
                "QuEL-1's +/-200 MHz AWG range around a centered carrier, and 0.95 GHz fits "
                "QuEL-3's 1.0 GHz readout bandwidth with a 50 MHz margin."
            ),
        ),
        "allow_adjacent_multiplex": RunParameterSpec(
            unit=Unit.none,
            value_type="bool",
            default=False,
            description=(
                "When multiplex_qubits is true, also pair qubits in adjacent MUX slots when the "
                "diagonal pairs exceed max_readout_span_ghz and adjacent pairs need fewer "
                "measurements."
            ),
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.qubit_frequency.publish("qubit_frequency", "control_frequency").with_description(
            "Qubit bare frequency estimated by adaptive Chevron analysis"
        ),
        params.control_amplitude.with_description(
            "Control pulse amplitude estimated by adaptive Chevron"
        ),
    )

    @override
    def get_progress_plan(self) -> ProgressPlan:
        """Return the progress range emitted by the adaptive chevron attempts."""
        return ProgressPlan(2, 4)

    @override
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        label = self.get_qubit_label(backend, qid)
        result = run_result.raw_result
        if not isinstance(result, Mapping):
            raise TypeError(
                "estimate_qubit_frequency_from_chevron_adaptive returned "
                f"unsupported data type: {type(result).__name__}"
            )

        resonant_frequency_value, target_amplitude_value = fitted_outputs(
            result, label, amplitude_bounds=(CONTROL_AMPLITUDE_MIN, CONTROL_AMPLITUDE_MAX)
        )
        figures = build_figures(result, label, resonant_frequency_value)
        validation_error = self._validation_error(result, label)
        if validation_error is not None:
            run_logger(logger).error(validation_error)
            return self.reject(validation_error, figures=figures)
        if resonant_frequency_value is None or target_amplitude_value is None:
            raise RuntimeError("CheckAdaptiveChevron accepted a result without its outputs")
        # accept() builds fresh outputs, so a batch's qids never share one model.
        return self.accept(
            outputs={
                "qubit_frequency": resonant_frequency_value,
                "control_amplitude": target_amplitude_value,
            },
            figures=figures,
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        resonator_label = self.get_resonator_label(backend, qid)

        readout_frequency = self.input_parameters["readout_frequency"]
        control_frequency = self.input_parameters["control_frequency"]
        readout_amplitude = self.input_parameters["readout_amplitude"]
        if readout_frequency is None:
            raise RuntimeError("readout_frequency is not set")
        if control_frequency is None:
            raise RuntimeError("control_frequency is not set")
        if control_frequency.value is None:
            raise ValueError("control_frequency input parameter is required")
        if readout_frequency.value is None:
            raise ValueError("readout_frequency input parameter is required")
        if readout_amplitude is None or readout_amplitude.value is None:
            raise ValueError("readout_amplitude input parameter is required")
        control_freq = float(control_frequency.value)
        readout_freq = float(readout_frequency.value)
        readout_amp = float(readout_amplitude.value)

        control_amplitude = self.input_parameters["coarse_control_amplitude"].value
        if control_amplitude is None:
            raise ValueError("coarse_control_amplitude input parameter is required")
        ctrl_amp_value = float(control_amplitude)

        run_logger(logger).info(
            f"[run] CheckAdaptiveChevron params for {label}: "
            f"coarse_control_amplitude={ctrl_amp_value}, "
            f"control_frequency={control_freq}, "
            f"readout_amplitude={readout_amp}, "
            f"readout_frequency={readout_freq}"
        )

        amplitudes = retry_amplitudes(ctrl_amp_value, self._retry_power_offsets_db())

        attempts: list[Attempt] = []
        with (
            self.session_overrides(backend, readout_amplitude={label: readout_amp}),
            self._modified_qubit_readout_frequencies(
                exp,
                qubit_label=label,
                resonator_label=resonator_label,
                frequency_overrides={label: control_freq, resonator_label: readout_freq},
            ),
        ):
            for amplitude in amplitudes:
                attempt_result = self._run_adaptive_chevron(
                    exp=exp,
                    label=label,
                    qubit_frequency=control_freq,
                    control_amplitude=amplitude,
                )
                error = self._validation_error(attempt_result, label)
                attempts.append((amplitude, attempt_result, error))
                run_logger(logger).info(
                    attempt_log_message("run", label, amplitude, attempt_result, error)
                )
                if error is None:
                    break

        amplitude_used, result, _ = select_attempt(attempts, label)
        self.save_calibration(backend)
        result["control_amplitude_used"] = amplitude_used
        result["attempts"] = [
            attempt_summary(amplitude, attempt_result, error, label)
            for amplitude, attempt_result, error in attempts
        ]
        result["readout_amplitude_used"] = readout_amp
        return RunResult(raw_result=result)

    @override
    def resolve_run_parameters(self, backend: QubexBackend, qid: str) -> None:
        """Restore missing run parameters and record the backend's default readout span."""
        super().resolve_run_parameters(backend, qid)
        for name in SNAPSHOT_DEFAULTED_RUN_PARAMETERS:
            if name not in self.run_parameters:
                self.run_parameters[name] = self.run_spec[name].create_model()
        record_default_max_readout_span(
            self.run_parameters,
            multiplexed=self.run_bool("multiplex_qubits"),
            get_exp=lambda: self.get_experiment(backend),
        )

    def _retry_power_offsets_db(self) -> list[float]:
        try:
            offsets = self._run_float_list("retry_power_offsets_db")
        except TypeError as err:
            raise ValueError(str(err)) from err
        return parse_retry_power_offsets(offsets)

    def _validation_error(self, result: Mapping[str, Any], label: str) -> str | None:
        """The first reason ``result`` cannot be accepted, or None when it passes."""
        return validation_error(
            result, label, self.run_parameters["minimum_peak_background_rms_ratio"].value
        )

    def _run_adaptive_chevron(
        self,
        *,
        exp: Any,
        label: str,
        qubit_frequency: float,
        control_amplitude: float,
    ) -> dict[str, Any]:
        with guard_quel3_execution(f"adaptive chevron of {label}"):
            adaptive_result = estimate_qubit_frequency_from_chevron_adaptive(
                exp=exp,
                targets=[label],
                frequencies={label: qubit_frequency},
                amplitudes={label: control_amplitude},
                n_shots=self.run_int("shots"),
                shot_interval=self.run_float("interval"),
                target_amplitude_scale_bounds=target_amplitude_scale_bounds(control_amplitude),
                plot=False,
                save_image=False,
            )
        result_data = adaptive_result_data(adaptive_result)
        result_data["figures"] = getattr(adaptive_result, "figures", {})
        return result_data

    @cached_property
    @override
    def batch_runner(self) -> CallableBatchRunner:
        """Measures a batch together with :meth:`_run_batch`."""
        return CallableBatchRunner(
            self,
            self._run_batch,
            batch_spec=multiplexed_batch_spec(self.run_bool("multiplex_qubits")),
        )

    def _run_batch(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        """Measure ``qids`` together, retrying only the qubits that fail validation.

        Each qubit's inputs come from its stored calibration, as ``run`` resolves
        them in resolve_inputs. With ``multiplex_qubits`` the qubits of each MUX are
        measured by ``multiplexed_adaptive_chevron``, the same readout group of every
        MUX at once; otherwise each qubit runs the
        Qubex adaptive chevron on its own. A drive-power retry
        (``retry_power_offsets_db``) reruns only the qubits whose every attempt so
        far failed. ``postprocess`` then reads each qubit from the merged result.
        """
        exp = self.get_experiment(backend)
        labels = {qid: self.get_qubit_label(backend, qid) for qid in qids}
        resonator_labels = {labels[qid]: self.get_resonator_label(backend, qid) for qid in qids}
        inputs: dict[str, ChevronInputs] = {}
        input_errors: dict[str, str] = {}
        for qid, label in labels.items():
            try:
                inputs[label] = self._batch_inputs(backend, qid)
            except ValueError as error:
                input_errors[label] = f"CheckAdaptiveChevron inputs for {label}: {error}"
                run_logger(logger).error(input_errors[label])

        units, qid_slots = measurement_units(
            backend,
            [qid for qid in qids if labels[qid] in inputs],
            multiplex=self.run_bool("multiplex_qubits"),
        )
        unit_labels = [[labels[qid] for qid in unit] for unit in units]
        slots = {labels[qid]: slot for qid, slot in qid_slots.items()}
        offsets = self._retry_power_offsets_db()
        plans = {
            label: retry_amplitudes(values.control_amplitude, offsets)
            for label, values in inputs.items()
        }
        # Each round's result covers every measured qubit; a qubit keeps only a
        # summary per attempt and its selected attempt's own payload, so the
        # round's result is released before the next round runs.
        attempts = {label: AttemptLog(label) for label in inputs}
        pending = list(inputs)
        round_index = 0
        while pending:
            amplitudes = {
                label: plans[label][round_index]
                for label in pending
                if round_index < len(plans[label])
            }
            if not amplitudes:
                break
            result = self._measure_units(
                exp, unit_labels, inputs, amplitudes, slots, resonator_labels
            )
            for label, amplitude in amplitudes.items():
                error = self._validation_error(result, label)
                attempts[label].record(amplitude, result, error)
                run_logger(logger).info(
                    attempt_log_message("batch_run", label, amplitude, result, error)
                )
            del result
            pending = [label for label in amplitudes if attempts[label].last_error is not None]
            round_index += 1

        self.save_calibration(backend)
        return RunResult(raw_result=merged_result(attempts, inputs, input_errors))

    def _batch_inputs(self, backend: QubexBackend, qid: str) -> ChevronInputs:
        """Resolve and validate one qubit's inputs from its stored calibration."""
        if self.input_parameters_from_snapshot:
            raise ValueError(
                "batch execution cannot replay per-qubit snapshot inputs; "
                "re-execute one qubit at a time"
            )
        return resolve_chevron_inputs(
            self.__class__.input_spec, self._stored_calibration(backend, qid)
        )

    @staticmethod
    def _stored_calibration(backend: QubexBackend, qid: str) -> Mapping[str, Any]:
        """The qubit's stored calibration values, or an empty mapping when none is bound."""
        return backend.get_qubit_calibration_data(qid)

    def _measure_units(
        self,
        exp: Any,
        units: list[list[str]],
        inputs: Mapping[str, ChevronInputs],
        amplitudes: Mapping[str, float],
        slots: Mapping[str, int],
        resonator_labels: Mapping[str, str],
    ) -> dict[str, Any]:
        """One attempt for the qubits in ``amplitudes``, merged into one result.

        With ``multiplex_qubits`` the requested qubits of every MUX run in one
        multiplexed call, so a retry round rescans the remaining qubits of every
        MUX together; otherwise each qubit runs on its own.
        """
        merged = empty_attempt_result()
        active_units = [
            active
            for active in ([label for label in unit if label in amplitudes] for unit in units)
            if active
        ]
        if self.run_bool("multiplex_qubits"):
            if active_units:
                result = self._run_multiplexed(exp, active_units, inputs, amplitudes, slots)
                merged["readout_groups"].extend(result["readout_groups"])
                merge_unit_result(merged, result)
            return merged
        for labels in active_units:
            label = labels[0]
            result = self._run_single(
                exp, label, resonator_labels[label], inputs[label], amplitudes[label]
            )
            merged["readout_groups"].append(labels)
            merge_unit_result(merged, result)
        return merged

    def _run_multiplexed(
        self,
        exp: Any,
        mux_units: list[list[str]],
        inputs: Mapping[str, ChevronInputs],
        amplitudes: Mapping[str, float],
        slots: Mapping[str, int],
    ) -> dict[str, Any]:
        """Measure every MUX's qubits in waves with the shim, control carriers as in ``run``."""
        labels = [label for unit in mux_units for label in unit]
        with ExitStack() as stack:
            for label in labels:
                stack.enter_context(
                    self._modified_qubit_readout_frequencies(
                        exp,
                        qubit_label=label,
                        frequency_overrides={label: inputs[label].control_frequency},
                    )
                )
            return multiplexed_adaptive_chevron(
                exp,
                labels,
                frequencies={label: inputs[label].control_frequency for label in labels},
                amplitudes={label: amplitudes[label] for label in labels},
                readout_frequencies={label: inputs[label].readout_frequency for label in labels},
                readout_amplitudes={label: inputs[label].readout_amplitude for label in labels},
                mux_slots={label: slots[label] for label in labels if label in slots} or None,
                mux_units=mux_units,
                max_readout_span_ghz=max_readout_span_ghz(
                    self._run_optional_float("max_readout_span_ghz"), exp
                ),
                allow_adjacent=self.run_bool("allow_adjacent_multiplex"),
                n_shots=self.run_int("shots"),
                shot_interval=self.run_float("interval"),
                plot=False,
                save_image=False,
            )

    def _run_single(
        self,
        exp: Any,
        label: str,
        resonator_label: str,
        inputs: ChevronInputs,
        amplitude: float,
    ) -> dict[str, Any]:
        """Measure one qubit with the Qubex adaptive chevron under ``run``'s settings."""
        with (
            temporary_readout_amplitudes(exp, {label: inputs.readout_amplitude}),
            self._modified_qubit_readout_frequencies(
                exp,
                qubit_label=label,
                resonator_label=resonator_label,
                frequency_overrides={
                    label: inputs.control_frequency,
                    resonator_label: inputs.readout_frequency,
                },
            ),
        ):
            return self._run_adaptive_chevron(
                exp=exp,
                label=label,
                qubit_frequency=inputs.control_frequency,
                control_amplitude=amplitude,
            )
