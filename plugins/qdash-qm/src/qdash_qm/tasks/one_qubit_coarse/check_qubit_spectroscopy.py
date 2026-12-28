"""Qubit spectroscopy: a weak, long drive swept in frequency, as a native QUA program."""

from __future__ import annotations

from typing import Any, ClassVar, Final

import numpy as np
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    inputs,
    outputs,
)
from qdash_qm.analysis.fitting import FitError, FitResult, fit_lorentzian, project_iq
from qdash_qm.analysis.plotting import fit_figure
from qdash_qm.backend import BuiltProgram, ProgramBuilder, QuaProgramRequest, QuaProgramResult
from qdash_qm.tasks import params
from qdash_qm.tasks.base import (
    QMTask,
    check_amplitude_scales,
    check_count,
    check_intermediate_frequency,
    check_name,
    check_scaled_peak,
    check_sweep,
    check_wait_ns,
    fit_quality,
    retune,
    rf_frequency_hz,
)
from qdash_qm.tasks.qua_compat import declare_output_stream, settle_after_readout

PROGRAM_NAME: Final = "qm.qua.qubit_spectroscopy"
_HZ_PER_GHZ: Final = 1e9


def qubit_spectroscopy_program(
    *,
    detunings_hz: tuple[int, ...],
    n_avg: int,
    relaxation_ns: int,
    drive_operation: str,
    amplitude_scale: float,
    readout_frequency_hz: float | None = None,
    readout_operation: str = "readout",
) -> ProgramBuilder:
    """Return the builder of the qubit spectroscopy program for the given sweep.

    The builder steps the xy channel's intermediate frequency through its configured value
    plus each detuning, plays ``drive_operation`` scaled by ``amplitude_scale``, and reads
    out, averaging on the controller. It records the xy channel's RF and intermediate
    frequencies, from which the task computes the absolute drive frequency of each point.

    Raises:
        ValueError: When building, if the drive operation is missing or would clip, a swept
            intermediate frequency leaves the OPX range, or a channel reports no RF frequency.

    """
    points = len(detunings_hz)

    def build(qubit: Any) -> BuiltProgram:
        xy, resonator = qubit.xy, qubit.resonator
        drive_amplitude = check_scaled_peak(xy, drive_operation, (amplitude_scale,))
        center_if = int(xy.intermediate_frequency)
        rf = rf_frequency_hz(xy)
        frequencies = [center_if + d for d in detunings_hz]
        for frequency in (frequencies[0], frequencies[-1]):
            check_intermediate_frequency(str(xy.name), frequency)
        retuning = retune(qubit, readout_frequency_hz=readout_frequency_hz)
        metadata: dict[str, Any] = {
            **retuning.metadata,
            "xy_rf_frequency_hz": rf,
            "xy_intermediate_frequency_hz": center_if,
            "drive_amplitude": drive_amplitude,
        }
        from qm.qua import (
            align,
            declare,
            fixed,
            for_,
            for_each_,
            program,
            save,
            stream_processing,
        )

        with program() as prog:
            n = declare(int)
            frequency = declare(int)
            i = declare(fixed)
            q = declare(fixed)
            i_stream = declare_output_stream()
            q_stream = declare_output_stream()
            retuning.apply()
            with for_(n, 0, n < n_avg, n + 1), for_each_(frequency, frequencies):
                xy.update_frequency(frequency)
                xy.play(drive_operation, amplitude_scale=amplitude_scale)
                align(xy.name, resonator.name)
                resonator.measure(readout_operation, qua_vars=(i, q))
                save(i, i_stream)
                save(q, q_stream)
                settle_after_readout(xy, resonator, relaxation_ns)
            with stream_processing():
                i_stream.buffer(points).average().save("I")
                q_stream.buffer(points).average().save("Q")
        return BuiltProgram(program=prog, metadata=metadata)

    return build


def drive_frequency_axis_hz(result: QuaProgramResult) -> np.ndarray:
    """Return the absolute drive frequency of each point, in Hz.

    Raises:
        ValueError: If the result does not record the xy channel's RF frequency.

    """
    rf = result.metadata.get("xy_rf_frequency_hz")
    if isinstance(rf, bool) or not isinstance(rf, (int, float)) or not np.isfinite(rf):
        raise ValueError(f"{result.request.name} recorded no xy RF frequency")
    return float(rf) + np.asarray(result.request.axes["detuning_hz"], dtype=np.float64)


class CheckQubitSpectroscopy(QMTask):
    """Find the qubit frequency with a native QUA drive-frequency sweep."""

    name: str = "CheckQubitSpectroscopy"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs a QUA program that sweeps the xy channel's intermediate frequency around its "
            "configured frequency while playing a weak, scaled drive pulse (the QuAM "
            "saturation operation by default) before each readout, averaging on the "
            "controller. It projects the averaged IQ onto its principal axis, fits a "
            "Lorentzian peak or dip, and writes the resonance as qubit_frequency in GHz."
        ),
        when_to_use=(
            "Run it after CheckResonatorSpectroscopy on a new qubit, or whenever the qubit "
            "frequency may have moved by more than a Ramsey can follow."
        ),
        prerequisites=(
            "A QuAM qubit for the qid with xy and resonator channels.",
            (
                "A drive operation on the xy channel (saturation by default) with a numeric "
                "amplitude, and an xy RF frequency within the sweep of the qubit."
            ),
            "Optionally, readout_frequency stored by CheckResonatorSpectroscopy.",
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.readout_frequency.optional(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "detuning_range": RunParameterSpec(
            unit=Unit.Hz,
            value_type="np.arange",
            default=(-3_000_000, 3_000_000, 120_000),
            description="Offset from the xy channel's configured frequency as [start, stop, step]",
        ),
        "drive_operation": RunParameterSpec(
            unit=Unit.none,
            value_type="str",
            default="saturation",
            description="QuAM xy operation played as the spectroscopy drive",
        ),
        "amplitude_scale": RunParameterSpec(
            unit=Unit.none,
            value_type="float",
            default=0.02,
            description="QUA amplitude_scale of the drive; keep it weak to avoid power broadening",
        ),
        "n_avg": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=200,
            description="Repetitions averaged on the controller per frequency",
        ),
        "relaxation_ns": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=500_000,
            description="Wait after each readout for the qubit to relax",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.qubit_frequency.with_description(
            "Qubit resonance fitted with a Lorentzian to the projected IQ signal"
        ),
    )

    @override
    def build_request(self, qubit: str) -> QuaProgramRequest:
        """Validate the sweep and drive and return the qubit spectroscopy request.

        Raises:
            ValueError: If the sweep is not strictly increasing integers, a count is invalid,
                or the amplitude scale is outside the QUA range.

        """
        detunings_hz = check_sweep("detuning_range", self.run_int_sweep("detuning_range"))
        n_avg = check_count("n_avg", self.run_int("n_avg"))
        relaxation_ns = check_wait_ns("relaxation_ns", self.run_int("relaxation_ns"))
        drive_operation = check_name("drive_operation", self.run_str("drive_operation"))
        (amplitude_scale,) = check_amplitude_scales(
            "amplitude_scale", (self.run_float("amplitude_scale"),)
        )
        readout_hz = self.inputs.get(params.readout_frequency, unit=Unit.Hz)
        return QuaProgramRequest(
            name=PROGRAM_NAME,
            qubit=qubit,
            build=qubit_spectroscopy_program(
                detunings_hz=detunings_hz,
                n_avg=n_avg,
                relaxation_ns=relaxation_ns,
                drive_operation=drive_operation,
                amplitude_scale=amplitude_scale,
                readout_frequency_hz=readout_hz,
            ),
            axes={"detuning_hz": np.asarray(detunings_hz, dtype=np.float64)},
            parameters={
                "n_avg": n_avg,
                "relaxation_ns": relaxation_ns,
                "drive_operation": drive_operation,
                "amplitude_scale": amplitude_scale,
                "readout_frequency_hz": readout_hz,
            },
        )

    @override
    def raw_axes(self, result: QuaProgramResult) -> dict[str, np.ndarray]:
        """Save the absolute drive frequency next to the detuning."""
        return {**super().raw_axes(result), "frequency_hz": drive_frequency_axis_hz(result)}

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        qm_backend = self.qm_backend(backend)
        request = self.build_request(qm_backend.resolve_qubit(qid))
        return RunResult(raw_result=qm_backend.run_qua_program(request))

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        """Fit the qubit resonance and store its frequency, or reject an untrustworthy fit."""
        result = self.program_result(run_result)
        frequency_hz = drive_frequency_axis_hz(result)
        iq = result.iq()
        signal = iq.real
        fit: FitResult | None = None
        problem: str | None
        try:
            signal = project_iq(iq)
            fit = fit_lorentzian(frequency_hz, signal)
        except FitError as e:
            problem = f"the spectroscopy data cannot be fitted: {e}"
        else:
            problem = self.check_fit(fit, "center")
        center_ghz = None if fit is None else fit.params["center"] / _HZ_PER_GHZ
        figure = fit_figure(
            title=f"Qubit spectroscopy {qid} ({result.request.qubit})",
            x=frequency_hz,
            y=signal,
            x_title="Drive frequency (GHz)",
            y_title="Projected IQ signal (a.u.)",
            fit=fit,
            x_scale=1 / _HZ_PER_GHZ,
            marker=center_ghz,
            marker_label="qubit_frequency",
        )
        quality = fit_quality(fit)
        if problem is not None or fit is None or center_ghz is None:
            return self.reject(
                self.rejection(qid, problem or "no fit"), figures=[figure], quality_metrics=quality
            )
        if center_ghz <= 0:
            return self.reject(
                self.rejection(qid, f"the fitted qubit frequency {center_ghz} GHz is not positive"),
                figures=[figure],
                quality_metrics=quality,
            )
        error = fit.errors["center"]
        return self.accept(
            outputs={
                params.qubit_frequency: (center_ghz, None if error is None else error / _HZ_PER_GHZ)
            },
            figures=[figure],
            quality_metrics=quality,
        )
