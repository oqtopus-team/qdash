import logging
from functools import cached_property
from typing import Any, ClassVar

import plotly.graph_objects as go
from qubex.measurement.measurement_defaults import (
    DEFAULT_INTERVAL,
    DEFAULT_SHOTS,
)
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterModel,
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    ProgressPlan,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    TaskWarning,
    Unit,
    inputs,
    outputs,
    run_logger,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks import params
from qdash_qubex.tasks._multiplexed.one_qubit import (
    LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION,
    OneQubitBatchRunner,
    has_label,
    per_qubit_postprocess,
)
from qdash_qubex.tasks._runtime.figures import build_figures, figure_generation_warning
from qdash_qubex.tasks.base import (
    QubexTask,
    readout_duration_run_parameter,
    required_rabi_normalization_inputs,
)

module_logger = logging.getLogger(__name__)


class CheckRamsey(QubexTask):
    """Task to check the Ramsey interference."""

    name: str = "CheckRamsey"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs Ramsey interference at a fixed detuning with X and Y second rotations, fits "
            "the axis with the better R², and writes the Ramsey frequency, the qubit frequency,"
            " and T2*."
        ),
        when_to_use=(
            "Run it to refine the qubit frequency and measure T2* once a half-pi pulse is "
            "calibrated. The qubit_frequency it writes is also published as control_frequency; "
            "repeat it with a longer time range and smaller detuning for a finer estimate."
        ),
        prerequisites=(
            "Rabi parameters stored by CheckRabi, used to normalize the measured IQ data.",
            (
                "hpi_amplitude and hpi_duration stored by a half-pi pulse calibration such as "
                "CreateHPIPulse."
            ),
            (
                "control_frequency (or qubit_frequency), readout_frequency (or "
                "resonator_frequency), and readout_amplitude are stored for the qubit."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.control_frequency.required(fallback_parameter_names=("qubit_frequency",)),
        params.hpi_amplitude,
        params.hpi_duration,
        params.readout_amplitude,
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
        # RabiParam normalizes measured IQ values; its readout duration is validated.
        **required_rabi_normalization_inputs(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "detuning": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=0.001,
            description="Detuning for Ramsey oscillation",
        ),
        "time_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="np.arange",
            default=(0, 10001, 100),
            description="Time range for Rabi oscillation",
        ),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=DEFAULT_SHOTS,
            description="Number of shots for Rabi oscillation",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Time interval for Rabi oscillation",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.ramsey_frequency,
        params.qubit_frequency.publish("qubit_frequency", "control_frequency"),
        params.t2_star,
    )

    def get_progress_plan(self) -> ProgressPlan:
        """Return the progress range emitted by the Qubex Ramsey sweeps."""
        return ProgressPlan(2, 2)

    def make_figure(self, result_x: Any, result_y: Any, label: str) -> go.Figure:
        """Create a figure for the results."""
        x_data = result_x.normalized.astype(float)
        y_data = result_y.normalized.astype(float)
        sweep = result_x.sweep_range.astype(float)

        # Map colors in reverse order of sweep
        fig = go.Figure()

        fig.add_trace(
            go.Scatter(
                x=x_data,
                y=y_data,
                mode="markers+lines",
                marker={
                    "size": 6,
                    "color": sweep[::-1],
                    "colorscale": "Viridis",
                    "line": {"width": 0.5, "color": "DarkSlateGrey"},
                },
                text=[f"sweep: {s:.0f} ns" for s in sweep],
                hoverinfo="text+x+y",
                showlegend=False,
            )
        )

        fig.update_layout(
            title=f"Ramsey Interference in XY Plane : {label}",
            xaxis={
                "title": "⟨X⟩",
                "scaleanchor": "y",
                "scaleratio": 1,
                "showgrid": True,
                "gridcolor": "lightgray",
                "zeroline": True,
                "zerolinecolor": "gray",
            },
            yaxis={
                "title": "⟨Y⟩",
                "scaleanchor": "x",
                "scaleratio": 1,
                "showgrid": True,
                "gridcolor": "lightgray",
                "zeroline": True,
                "zerolinecolor": "gray",
            },
            width=700,
            height=700,
            plot_bgcolor="white",
            hovermode="closest",
            showlegend=False,
        )

        return fig

    @override
    @per_qubit_postprocess
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Process the results of the task."""
        self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)

        # Check if results contain the expected label
        from prefect import get_run_logger

        logger = get_run_logger()

        # Debug: Check what labels are actually in the data
        x_labels = (
            list(run_result.raw_result["x"].data.keys())
            if hasattr(run_result.raw_result["x"], "data")
            else []
        )
        y_labels = (
            list(run_result.raw_result["y"].data.keys())
            if hasattr(run_result.raw_result["y"], "data")
            else []
        )

        logger.info("Expected label: %s", label)
        logger.info("X-axis data labels: %s", x_labels)
        logger.info("Y-axis data labels: %s", y_labels)

        # Check if label exists in results
        has_x_data = label in run_result.raw_result["x"].data
        has_y_data = label in run_result.raw_result["y"].data

        if not has_x_data and not has_y_data:
            raise KeyError(
                f"Label '{label}' not found in either X or Y axis results. "
                f"X-axis labels: {x_labels}, Y-axis labels: {y_labels}. "
                f"Both experiments failed to run or returned no data."
            )

        # Handle cases where only one axis has data
        if not has_x_data:
            logger.warning("X-axis experiment failed for %s, will use Y-axis data only", label)
            result_x = None
        else:
            result_x = run_result.raw_result["x"].data[label]

        if not has_y_data:
            logger.warning("Y-axis experiment failed for %s, will use X-axis data only", label)
            result_y = None
        else:
            result_y = run_result.raw_result["y"].data[label]

        # Determine which fit was successful based on R2
        # R2 is used to determine if fit was successful (not exceptions)
        # Handle cases where one or both experiments failed
        refit_warnings: list[TaskWarning] = []
        x_fit = self._refit(result_x, qid, refit_warnings)
        y_fit = self._refit(result_y, qid, refit_warnings)

        x_r2 = result_x.r2 if result_x is not None and hasattr(result_x, "r2") else None
        y_r2 = result_y.r2 if result_y is not None and hasattr(result_y, "r2") else None

        # Log R2 values for debugging
        logger.info("CheckRamsey fit results for Q%s:", qid)
        x_r2_str = f"{x_r2:.4f}" if x_r2 is not None else "N/A (no data)"
        y_r2_str = f"{y_r2:.4f}" if y_r2 is not None else "N/A (no data)"
        logger.info("  X-axis R²: %s", x_r2_str)
        logger.info("  Y-axis R²: %s", y_r2_str)
        logger.info("  R² threshold: %.4f", self.r2_threshold)

        # Check if fit succeeded based on R2 threshold
        # A fit is considered successful if R2 is above the threshold
        x_fit_success = x_r2 is not None and not self.r2_is_lower_than_threshold(x_r2)
        y_fit_success = y_r2 is not None and not self.r2_is_lower_than_threshold(y_r2)

        x_fit_status = (
            "✓ Success" if x_fit_success else ("✗ Failed" if result_x is not None else "✗ No data")
        )
        y_fit_status = (
            "✓ Success" if y_fit_success else ("✗ Failed" if result_y is not None else "✗ No data")
        )
        logger.info("  X-axis fit: %s", x_fit_status)
        logger.info("  Y-axis fit: %s", y_fit_status)

        # Choose the best result:
        # 1. If both succeed, prefer the one with higher R2
        # 2. If only one succeeds, use that one
        # 3. If neither succeeds, use the one with higher R2 (for figure saving)
        #    and let the R2 check in TaskManager raise the error later
        if x_fit_success and y_fit_success:
            # Both succeeded - choose based on R2
            use_x = x_r2 >= y_r2
        elif x_fit_success:
            use_x = True
        elif y_fit_success:
            use_x = False
        else:
            # Both failed - use the one with higher R2 for figure saving
            # The error will be raised by TaskManager's R2 check after figures are saved.
            # Default to X when either R2 is unavailable.
            use_x = x_r2 >= y_r2 if x_r2 is not None and y_r2 is not None else True

        # Use the selected result
        if use_x:
            selected_result = result_x
            selected_fit = x_fit
            selected_axis = "X"
        else:
            selected_result = result_y
            selected_fit = y_fit
            selected_axis = "Y"

        selected_r2 = (
            x_r2
            if use_x and x_r2 is not None
            else (y_r2 if not use_x and y_r2 is not None else None)
        )
        selected_r2_str = f"{selected_r2:.4f}" if selected_r2 is not None else "N/A"
        logger.info("  Selected axis: %s (R²=%s)", selected_axis, selected_r2_str)

        # Ensure we have valid results before proceeding
        if selected_result is None:
            raise ValueError(
                f"No valid Ramsey result available for Q{qid}. "
                "Both X and Y axis experiments returned no data."
            )

        logger.info("  Bare frequency: %.6f GHz", selected_result.bare_freq)

        if selected_fit is not None:
            ramsey_frequency = selected_fit["f"]
            ramsey_frequency_error = selected_fit["f_err"] * 1000  # convert to MHz
            t2_star_error = selected_fit["tau_err"] * 0.001  # convert to μs
        else:
            # The re-fit only adds uncertainties and figures; the run already fitted
            # the fringe, so its values are published without uncertainties.
            ramsey_frequency = selected_result.ramsey_freq
            ramsey_frequency_error = None
            t2_star_error = None
        self.output_parameters["ramsey_frequency"].value = ramsey_frequency * 1000  # MHz
        self.output_parameters["ramsey_frequency"].error = ramsey_frequency_error
        self.output_parameters["qubit_frequency"].value = selected_result.bare_freq
        self.output_parameters["t2_star"].value = selected_result.t2 * 0.001  # convert to μs
        self.output_parameters["t2_star"].error = t2_star_error
        output_parameters = self.attach_execution_id(execution_id)

        # Always include all available figures (regardless of fit success)
        # Even if fits failed (low R2), the figures are still useful for debugging
        def make_figures() -> list[Any]:
            figures: list[Any] = []
            if x_fit is not None:
                figures.append(x_fit["fig"])
            if y_fit is not None:
                figures.append(y_fit["fig"])
            # Only create XY plane figure if both X and Y data are available
            if result_x is not None and result_y is not None:
                figures.append(self.make_figure(result_x, result_y, label))
            return figures

        figures, warnings = build_figures(make_figures, task_name=self.name, qid=qid)
        raw_data = [selected_result.data]
        return PostProcessResult(
            output_parameters=output_parameters,
            figures=figures,
            raw_data=raw_data,
            warnings=[*refit_warnings, *warnings],
        )

    def _refit(self, result: Any, qid: str, warnings: list[TaskWarning]) -> Any:
        """Re-fit one axis for its uncertainties and figure; None when it cannot be redone.

        Qubex builds the fit figure inside ``fit()`` and has no figure-free fit, so a
        plotting error there would otherwise fail a Ramsey the run already fitted.
        ``plot=False`` keeps Qubex from also showing the figure.
        """
        if result is None:
            return None
        try:
            return result.fit(plot=False)
        except Exception as error:
            warning = figure_generation_warning(self.name, qid, error)
            run_logger(module_logger).warning(warning.message)
            warnings.append(warning)
            return None

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        """Run the task."""
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        readout_amp_param = self.input_parameters["readout_amplitude"]
        exp.params.readout_amplitude[label] = readout_amp_param.value

        # Apply frequency override if qubit_frequency was explicitly provided
        with self._apply_frequency_override(backend, qid):
            result_y = exp.ramsey_experiment(
                time_range=self.run_parameters["time_range"].get_value(),
                n_shots=self.run_parameters["shots"].get_value(),
                shot_interval=self.run_parameters["interval"].get_value(),
                detuning=self.run_parameters["detuning"].get_value(),
                second_rotation_axis="Y",  # Default axis for Ramsey
                spectator_state="0",
                targets=label,
            )
            result_x = exp.ramsey_experiment(
                time_range=self.run_parameters["time_range"].get_value(),
                n_shots=self.run_parameters["shots"].get_value(),
                shot_interval=self.run_parameters["interval"].get_value(),
                detuning=self.run_parameters["detuning"].get_value(),
                second_rotation_axis="X",  # Default axis for Ramsey
                spectator_state="0",
                targets=label,
            )

        self.save_calibration(backend)
        result = {"x": result_x, "y": result_y}

        # Debug: Log what data was returned
        from prefect import get_run_logger

        logger = get_run_logger()
        logger.info("Ramsey experiment completed for Q%s", qid)
        logger.info("  X-axis result type: %s", type(result_x))
        logger.info("  Y-axis result type: %s", type(result_y))
        if hasattr(result_x, "data"):
            logger.info("  X-axis data keys: %s", list(result_x.data.keys()))
        if hasattr(result_y, "data"):
            logger.info("  Y-axis data keys: %s", list(result_y.data.keys()))

        # Get R2 from both X and Y, and use the higher one
        # This ensures that if one fit succeeds, the task is not marked as failed
        x_r2 = None
        y_r2 = None
        if result_x.data and hasattr(result_x.data[label], "r2"):
            x_r2 = result_x.data[label].r2
        if result_y.data and hasattr(result_y.data[label], "r2"):
            y_r2 = result_y.data[label].r2

        # Choose the higher R2 value
        if x_r2 is not None and y_r2 is not None:
            r2 = max(x_r2, y_r2)
        elif x_r2 is not None:
            r2 = x_r2
        elif y_r2 is not None:
            r2 = y_r2
        else:
            r2 = None

        return RunResult(raw_result=result, r2={qid: r2})

    @cached_property
    def batch_runner(self) -> OneQubitBatchRunner:
        """Runs ``batch_run``, one Y and one X Ramsey call per group.

        One long delay sweep per target; fewer targets a call keep its waveforms in memory.
        """
        return OneQubitBatchRunner(
            self,
            measure_group=self._measure_group,
            max_targets_per_acquisition=LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION,
            group_r2=self._group_r2,
            missing_result=self._missing_result,
        )

    def _measure_group(self, backend: QubexBackend, qids: list[str]) -> dict[str, Any]:
        """Measure every group qubit's Y and X fringes together, as ``run`` does for one."""
        exp = self.get_experiment(backend)
        runner = self.batch_runner
        labels = runner.apply_input_amplitudes(backend, qids, ("readout_amplitude",))
        results: dict[str, Any] = {}
        with runner.group_frequency_overrides(backend, qids):
            for axis in ("Y", "X"):
                results[axis.lower()] = exp.ramsey_experiment(
                    time_range=self.run_parameters["time_range"].get_value(),
                    n_shots=self.run_parameters["shots"].get_value(),
                    shot_interval=self.run_parameters["interval"].get_value(),
                    detuning=self.run_parameters["detuning"].get_value(),
                    second_rotation_axis=axis,
                    spectator_state="0",
                    targets=labels,
                )
        result = {"x": results["x"], "y": results["y"]}
        return dict.fromkeys(qids, result)

    def _missing_result(self, backend: QubexBackend, qid: str, result: Any) -> str | None:
        """As ``postprocess``, a qubit fails only when neither fringe holds it."""
        label = self.get_qubit_label(backend, qid)
        if has_label(result["x"], label) or has_label(result["y"], label):
            return None
        return f"Qubex returned neither a Y nor an X fringe for {label}"

    def _group_r2(self, backend: QubexBackend, qid: str, result: Any) -> float | None:
        """The higher of the X and Y fringe R², as ``run`` reports it."""
        label = self.get_qubit_label(backend, qid)
        values = [
            float(data.r2)
            for data in (result["x"].data.get(label), result["y"].data.get(label))
            if data is not None and getattr(data, "r2", None) is not None
        ]
        return max(values) if values else None

    @override
    def prepare_batch_inputs(self, backend: QubexBackend, qid: str) -> None:
        self.batch_runner.prepare_inputs(backend, qid)

    def batch_input_parameters(self, qid: str) -> dict[str, InputParameterModel] | None:
        return self.batch_runner.prepared_inputs(qid)

    @override
    def resolve_run_parameters(self, backend: QubexBackend, qid: str) -> None:
        super().resolve_run_parameters(backend, qid)
        self.batch_runner.record_run_parameters(qid)

    @override
    def batch_run(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        return self.batch_runner.run(backend, qids)

    @override
    def extract_batch_raw_data(
        self, backend: QubexBackend, run_result: RunResult, qids: list[str]
    ) -> dict[str, list[Any]]:
        raw = self.batch_runner.raw_data(run_result, qids)
        return super().extract_batch_raw_data(backend, run_result, qids) if raw is None else raw
