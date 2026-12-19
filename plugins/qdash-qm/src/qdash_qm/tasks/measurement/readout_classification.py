"""Single-shot readout classification of ``|0⟩`` and ``|1⟩``, as a native QUA program."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, ClassVar, Final

import numpy as np
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    PreFitRawData,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    inputs,
    outputs,
)
from qdash_qm.analysis.fitting import FitError, IQClassification, classify_iq_blobs
from qdash_qm.analysis.plotting import iq_blobs_figures
from qdash_qm.backend import BuiltProgram, ProgramBuilder, QuaProgramRequest, QuaProgramResult
from qdash_qm.tasks import params
from qdash_qm.tasks.base import (
    QMTask,
    check_count,
    check_scaled_peak,
    check_wait_ns,
    retune,
)
from qdash_qm.tasks.qua_compat import declare_output_stream, settle_after_readout

if TYPE_CHECKING:
    from qdash_qm.backend import QMBackend

PROGRAM_NAME: Final = "qm.qua.readout_classification"
SHOT_STREAMS: Final = ("I_g", "Q_g", "I_e", "Q_e")
MIN_SHOTS: Final = 2


def readout_classification_program(
    *,
    n_shots: int,
    relaxation_ns: int,
    pi_operation: str = "x180",
    drive_frequency_hz: float | None = None,
    readout_frequency_hz: float | None = None,
    readout_operation: str = "readout",
) -> ProgramBuilder:
    """Return the builder of the single-shot readout program.

    Every shot reads out the qubit as it is (``|0⟩``), lets it relax, plays ``pi_operation``,
    and reads out again (``|1⟩``). Each shot is saved with ``save_all``, not averaged, as the
    ``I_g``/``Q_g`` and ``I_e``/``Q_e`` streams.

    Raises:
        ValueError: When building, if the operation is missing or would clip, or a stored
            frequency leaves the OPX range.

    """

    def build(qubit: Any) -> BuiltProgram:
        xy, resonator = qubit.xy, qubit.resonator
        check_scaled_peak(xy, pi_operation, (1.0,))
        retuning = retune(
            qubit,
            drive_frequency_hz=drive_frequency_hz,
            readout_frequency_hz=readout_frequency_hz,
        )
        from qm.qua import align, declare, fixed, for_, program, save, stream_processing

        with program() as prog:
            n = declare(int)
            i_g = declare(fixed)
            q_g = declare(fixed)
            i_e = declare(fixed)
            q_e = declare(fixed)
            streams = {name: declare_output_stream() for name in SHOT_STREAMS}
            retuning.apply()
            with for_(n, 0, n < n_shots, n + 1):
                resonator.measure(readout_operation, qua_vars=(i_g, q_g))
                save(i_g, streams["I_g"])
                save(q_g, streams["Q_g"])
                settle_after_readout(xy, resonator, relaxation_ns)
                xy.play(pi_operation)
                align(xy.name, resonator.name)
                resonator.measure(readout_operation, qua_vars=(i_e, q_e))
                save(i_e, streams["I_e"])
                save(q_e, streams["Q_e"])
                settle_after_readout(xy, resonator, relaxation_ns)
            with stream_processing():
                for name, stream in streams.items():
                    stream.save_all(name)
        return BuiltProgram(program=prog, metadata=dict(retuning.metadata))

    return build


def prepared_iq(result: QuaProgramResult) -> tuple[np.ndarray, np.ndarray]:
    """Return the single-shot IQ of the shots prepared in ``|0⟩`` and in ``|1⟩``."""
    return result.iq("I_g", "Q_g"), result.iq("I_e", "Q_e")


class ReadoutClassification(QMTask):
    """Measure the single-shot readout fidelity with a native QUA program."""

    name: str = "ReadoutClassification"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs a QUA program that reads out single shots of the qubit left in |0> and "
            "after the QuAM x180 pulse (|1>), saving every shot. It places the linear "
            "threshold along the line through the two IQ means that maximizes the assignment "
            "fidelity, and writes the 2x2 assignment probabilities as readout_fidelity_0, "
            "readout_fidelity_1, and average_readout_fidelity, with the separation SNR as "
            "readout_snr."
        ),
        when_to_use=(
            "Run it once x180 and the readout are calibrated, to characterize or track the "
            "single-shot readout."
        ),
        prerequisites=(
            "A QuAM qubit for the qid with xy and resonator channels.",
            "A calibrated x180 operation on the xy channel and a readout operation on the "
            "resonator.",
            "Optionally, qubit_frequency and readout_frequency stored by earlier tasks.",
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.qubit_frequency.optional(),
        params.readout_frequency.optional(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "n_shots": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=1_000,
            description="Single shots per prepared state",
        ),
        "relaxation_ns": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=500_000,
            description="Wait after each readout for the qubit to relax",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.average_readout_fidelity,
        params.readout_fidelity_0,
        params.readout_fidelity_1,
        params.readout_snr,
    )

    @override
    def program_request(self, qubit: str) -> QuaProgramRequest:
        """Validate the shot count and return the single-shot readout request.

        Raises:
            ValueError: If there are fewer than two shots or the relaxation is not a QUA wait.

        """
        n_shots = check_count("n_shots", self.run_int("n_shots"))
        if n_shots < MIN_SHOTS:
            raise ValueError(
                f"n_shots must be at least {MIN_SHOTS} to estimate each state's spread"
            )
        relaxation_ns = check_wait_ns("relaxation_ns", self.run_int("relaxation_ns"))
        drive_hz = self.input_hz("qubit_frequency")
        readout_hz = self.input_hz("readout_frequency")
        return QuaProgramRequest(
            name=PROGRAM_NAME,
            qubit=qubit,
            build=readout_classification_program(
                n_shots=n_shots,
                relaxation_ns=relaxation_ns,
                drive_frequency_hz=drive_hz,
                readout_frequency_hz=readout_hz,
            ),
            axes={"shot": np.arange(n_shots, dtype=np.float64)},
            parameters={
                "n_shots": n_shots,
                "relaxation_ns": relaxation_ns,
                "qubit_frequency_hz": drive_hz,
                "readout_frequency_hz": readout_hz,
            },
            streams=SHOT_STREAMS,
        )

    @override
    def run(self, backend: QMBackend, qid: str) -> RunResult:
        """Run the single-shot readout program on the QuAM qubit of ``qid``."""
        qm_backend = self.qm_backend(backend)
        request = self.program_request(qm_backend.resolve_qubit(qid))
        return RunResult(raw_result=qm_backend.run_qua_program(request))

    @override
    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        """Return every shot's complex IQ, one row per prepared state, before classifying."""
        result = self.program_result(run_result)
        shots_0, shots_1 = prepared_iq(result)
        return [
            PreFitRawData(
                target=result.request.qubit,
                data=np.stack([shots_0, shots_1]),
                axes={
                    "prepared_state": np.array([0.0, 1.0]),
                    "shot": np.asarray(result.request.axes["shot"]),
                },
                source_type=result.request.name,
            )
        ]

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Classify the shots and store the assignment fidelities, or reject the result."""
        result = self.program_result(run_result)
        shots_0, shots_1 = prepared_iq(result)
        classification: IQClassification | None = None
        problem: str | None = None
        try:
            classification = classify_iq_blobs(shots_0, shots_1)
        except FitError as e:
            problem = f"the shots cannot be classified: {e}"
        figures = iq_blobs_figures(
            title=f"Readout classification {qid} ({result.request.qubit})",
            iq_0=shots_0,
            iq_1=shots_1,
            classification=classification,
        )
        if classification is not None and not math.isfinite(classification.snr):
            problem = "the readout SNR is not finite: both states read out without spread"
        if problem is not None or classification is None:
            return self.reject(qid, problem or "no result", figures)
        values = {
            "average_readout_fidelity": classification.average_fidelity,
            "readout_fidelity_0": classification.fidelity_0,
            "readout_fidelity_1": classification.fidelity_1,
            "readout_snr": classification.snr,
        }
        for key, value in values.items():
            self.output_parameters[key].value = value
        return PostProcessResult(
            output_parameters=self.attach_execution_id(execution_id), figures=figures
        )
