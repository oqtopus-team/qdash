"""Shared runtime helpers for the Qubex randomized benchmarking tasks.

Task declarations (names, documentation, parameter specs) stay in each task module so the
AST task catalog keeps parsing them; only run and postprocess logic lives here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.workflow.calibtasks.base import PostProcessResult, RunResult
from qdash.workflow.calibtasks.qubex.base import QubexTask

if TYPE_CHECKING:
    from qdash.workflow.backends.qubex import QubexBackend


class RBTask(QubexTask):
    """Base for tasks that run Qubex randomized benchmarking on one target."""

    def _apply_readout_amplitude(self, exp: Any, label: str) -> None:
        """Set the resolved readout amplitude on the experiment for ``label``.

        ``exp`` is ``Any`` like ``QubexTask.get_experiment``; the value is written unchanged.
        """
        exp.params.readout_amplitude[label] = self.input_parameters["readout_amplitude"].value

    def _rb_sampling_kwargs(self) -> dict[str, Any]:
        """Return the trial, shot, and interval arguments shared by every RB call."""
        return {
            "n_trials": self.run_parameters["n_trials"].get_value(),
            "save_image": False,
            "n_shots": self.run_parameters["shots"].get_value(),
            "shot_interval": self.run_parameters["interval"].get_value(),
        }


class InterleavedRBTask(RBTask):
    """Base for tasks that run Qubex interleaved randomized benchmarking."""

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
        r2 = result[label]["rb_fit_result"]["r2"]
        return RunResult(raw_result=result, r2={qid: r2})

    def _postprocess_interleaved_rb(
        self,
        execution_id: str,
        run_result: RunResult,
        label: str,
        *,
        fidelity_name: str,
        depolarizing_rate_name: str,
    ) -> PostProcessResult:
        result = run_result.raw_result[label]
        self.output_parameters[fidelity_name].value = result["gate_fidelity"]
        self.output_parameters[fidelity_name].error = result["gate_fidelity_err"]
        self.output_parameters[depolarizing_rate_name].value = result["rb_fit_result"][
            "depolarizing_rate"
        ]
        output_parameters = self.attach_execution_id(execution_id)
        return PostProcessResult(output_parameters=output_parameters, figures=[result["fig"]])
