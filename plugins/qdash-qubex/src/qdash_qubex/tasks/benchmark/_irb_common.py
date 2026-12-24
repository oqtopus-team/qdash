"""Shared run parameters and runtime helpers for the Qubex randomized benchmarking tasks.

Task declarations (names, documentation, input and output specs) stay in each task module;
the run parameters every RB task shares are declared once here in ``RBRunParams``, which the
AST task catalog follows through ``RBTask``.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Final

from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.plugin_sdk import PostProcessResult, RunResult, TaskRunParams, Unit, run_param
from qdash_qubex.tasks._multiplexed.one_qubit import LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION
from qdash_qubex.tasks._runtime.fit_quality import optional_r2, with_fit_r2
from qdash_qubex.tasks.base import QubexTask, readout_duration_param

if TYPE_CHECKING:
    from collections.abc import Generator

    from qdash_qubex.backend import QubexBackend
    from qdash_qubex.tasks._multiplexed.one_qubit import OneQubitBatchRunner

# A one-qubit RB batch benchmarks a group in one Qubex call with ``in_parallel=True``:
# Qubex plays every target's sequences at once, with the same random Clifford seeds
# and the same adaptive choice of sequence lengths for all targets of the group, so
# one qubit's decay can lengthen the run of the others. Each qubit still uses its own
# calibrated X90 waveform and gets its own fit. Every target holds its sequences for
# the longest Clifford length, so a call takes fewer targets.
GROUP_RB_MAX_TARGETS_PER_ACQUISITION: Final = LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION


class RBRunParams(TaskRunParams):
    """The run parameters of every standard and interleaved RB task."""

    readout_duration: float = readout_duration_param()
    interval: int = run_param(DEFAULT_INTERVAL, unit=Unit.ns, description="Time interval")
    n_trials: int = run_param(10, unit=Unit.au, description="Number of trials")
    shots: int = run_param(CALIBRATION_SHOTS, unit=Unit.au, description="Number of shots")


class RBTask(QubexTask):
    """Base for tasks that run Qubex randomized benchmarking on one target."""

    run_params = RBRunParams.bind()

    def _rb_sampling_kwargs(self) -> dict[str, Any]:
        """Return the trial, shot, and interval arguments shared by every RB call."""
        run_params = self.run_params
        return {
            "n_trials": run_params.n_trials,
            "save_image": False,
            "n_shots": run_params.shots,
            "shot_interval": run_params.interval,
        }


class InterleavedRBTask(RBTask):
    """Base for tasks that run Qubex interleaved randomized benchmarking."""

    def rb_label(self, backend: QubexBackend, qid: str) -> str:
        """The Qubex target ``qid`` is benchmarked on; the qubit label by default."""
        return self.get_qubit_label(backend, qid)

    @override
    def fit_r2(self, backend: QubexBackend, qid: str, result: Any) -> float | None:
        """The R² of the interleaved benchmark's decay fit."""
        return optional_r2(result[self.rb_label(backend, qid)]["rb_fit_result"]["r2"])

    def _run_interleaved_rb(
        self,
        backend: QubexBackend,
        exp: Any,
        qid: str,
        label: str,
        *,
        interleaved_clifford: str,
        interleaved_waveform: dict[str, Any],
        x90: dict[str, Any],
        zx90: dict[str, Any] | None = None,
    ) -> RunResult:
        # Pass zx90 only for two-qubit gates so single-qubit calls keep the Qubex default.
        gate_kwargs: dict[str, Any] = {} if zx90 is None else {"zx90": zx90}
        result = exp.interleaved_randomized_benchmarking(
            targets=label,
            interleaved_clifford=interleaved_clifford,
            interleaved_waveform=interleaved_waveform,
            x90=x90,
            **gate_kwargs,
            **self._rb_sampling_kwargs(),
        )
        self.save_calibration(backend)
        return RunResult(raw_result=result)

    def _postprocess_interleaved_rb(
        self,
        backend: QubexBackend,
        qid: str,
        run_result: RunResult,
        *,
        fidelity_name: str,
        depolarizing_rate_name: str,
    ) -> PostProcessResult:
        result = run_result.raw_result[self.rb_label(backend, qid)]
        return with_fit_r2(
            self,
            self.accept(
                outputs={
                    fidelity_name: (result["gate_fidelity"], result["gate_fidelity_err"]),
                    depolarizing_rate_name: result["rb_fit_result"]["depolarizing_rate"],
                },
                figures=[result["fig"]],
            ),
            self.fit_r2(backend, qid, run_result.raw_result),
        )


def check_drag_hpi_pulse(task: QubexTask, backend: QubexBackend, qid: str) -> None:
    """Reject a qubit without a calibrated DRAG X90 waveform; it would fail its RB group.

    Raises:
        ValueError: If the qubit has no DRAG HPI pulse.
    """
    label = task.get_qubit_label(backend, qid)
    try:
        task.get_experiment(backend).drag_hpi_pulse[label]
    except KeyError as missing:
        raise ValueError(f"no DRAG HPI pulse for {label}: {missing!r}") from missing


@contextmanager
def group_x90(
    runner: OneQubitBatchRunner, backend: QubexBackend, qids: list[str]
) -> Generator[tuple[list[str], dict[str, Any]], None, None]:
    """An RB group's labels and X90 waveforms, with each qubit's readout amplitude set.

    The amplitudes are restored when the block exits, also when it raises.
    """
    exp = runner.task.get_experiment(backend)
    with runner.readout_amplitudes(backend, qids) as labels:
        yield labels, {label: exp.drag_hpi_pulse[label] for label in labels}
