"""Spectroscopy and coherence (T1, T2, Ramsey) emulation for ``QubexEmulatorExperiment``."""

from __future__ import annotations

import logging
import random
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from qdash.workflow.logging_config import run_logger

from .plotting import _plot_fit_series, _plot_iq_series

if TYPE_CHECKING:
    from collections.abc import Collection

logger = logging.getLogger(__name__)


def _coherence_value(
    *,
    target: str,
    data: Any,
    sweep_range: Any,
    title: str,
    xlabel: str,
    ylabel: str,
    xaxis: str,
    yaxis: str = "linear",
    **fields: Any,
) -> Any:
    """Build a qubex-like coherence result entry with ``plot`` and ``fit`` hooks."""
    import numpy as np

    value = SimpleNamespace(
        target=target,
        data=data,
        sweep_range=sweep_range,
        title=title,
        xlabel=xlabel,
        ylabel=ylabel,
        xaxis_type=xaxis,
        yaxis_type=yaxis,
        **fields,
    )
    if not hasattr(value, "normalized"):
        # qubex exposes the rotated, normalised signal; tasks plot it directly.
        value.normalized = 2.0 * np.asarray(data, dtype=complex).imag

    def _plot(*_: Any, return_figure: bool = False, **plot_kwargs: Any) -> Any:
        if title in {"T1 decay", "T2 echo", "Ramsey"}:
            values = np.asarray(data, dtype=complex)
            x_values = np.asarray(sweep_range, dtype=float)
            normalized = 2.0 * values.imag
            if title == "T1 decay":
                tau = float(fields.get("t1", np.nan))
                y_values = 0.5 * (1.0 - normalized)
                fit_values = np.exp(-x_values / max(tau, 1.0))
                fit_title = "T1"
                ylabel_fit = "Population"
                annotation = f"τ = {tau * 1e-3:.1f} μs, R² = {float(fields.get('r2', np.nan)):.3f}"
            elif title == "T2 echo":
                tau = float(fields.get("t2", np.nan))
                y_values = 0.5 * (1.0 + normalized)
                fit_values = np.exp(-x_values / max(tau, 1.0))
                fit_title = "T2 echo"
                ylabel_fit = "Population"
                annotation = f"τ = {tau * 1e-3:.1f} μs, R² = {float(fields.get('r2', np.nan)):.3f}"
            else:
                tau = float(fields.get("t2", np.nan))
                ramsey_freq = float(fields.get("ramsey_freq", 0.0))
                y_values = normalized
                fit_values = np.exp(-x_values / max(tau, 1.0)) * np.cos(
                    2.0 * np.pi * ramsey_freq * x_values + float(fields.get("fit_phase", 0.0))
                )
                fit_title = "Ramsey fringe"
                ylabel_fit = "Signal (arb. units)"
                annotation = f"R² = {float(fields.get('r2', np.nan)):.3f}"
            return _plot_fit_series(
                target=target,
                x=x_values,
                y=y_values,
                fit_y=fit_values,
                title=fit_title,
                xlabel="Time (μs)",
                ylabel=ylabel_fit,
                filename=fit_title.lower().replace(" ", "_"),
                annotation=annotation,
                xaxis_type=xaxis,
                yaxis_type=yaxis,
                return_figure=return_figure,
                **plot_kwargs,
            )
        return _plot_iq_series(
            target=target,
            x=sweep_range,
            data=data,
            title=f"{title} : {target}",
            xlabel=xlabel,
            ylabel=ylabel,
            filename=title.lower().replace(" ", "_"),
            xaxis_type=xaxis,
            yaxis_type=yaxis,
            return_figure=return_figure,
            **plot_kwargs,
        )

    def _fit(*_: Any, **__: Any) -> dict[str, Any]:
        fit_result = {
            "fig": _plot(return_figure=True),
            "r2": float(fields.get("r2", 1.0)),
        }
        if title == "Ramsey":
            fit_result.update(
                {
                    "f": float(fields.get("ramsey_freq", 0.0)),
                    "f_err": float(fields.get("ramsey_freq_err", 0.0)),
                    "tau_err": float(fields.get("t2_err", 0.0)),
                }
            )
        return fit_result

    value.plot = _plot
    value.fit = _fit
    return value


class _CharacterizationMixin:
    """Spectroscopy and coherence (T1, T2, Ramsey) emulation."""

    def t1_experiment(
        self,
        targets: Collection[str] | str | None = None,
        *,
        time_range: Any | None = None,
        plot: bool | None = None,
        xaxis_type: str | None = None,
        **kwargs: Any,
    ) -> Any:
        return self._coherence_result(
            targets,
            time_range=time_range,
            experiment="t1",
            plot=True if plot is None else plot,
            xaxis_type=xaxis_type or "log",
            shots=kwargs.get("shots"),
            interval=kwargs.get("interval"),
            use_simulator=bool(kwargs.get("use_simulator", False)),
        )

    def t2_experiment(
        self,
        targets: Collection[str] | str | None = None,
        *,
        time_range: Any | None = None,
        n_cpmg: int | None = None,
        plot: bool | None = None,
        xaxis_type: str | None = None,
        **kwargs: Any,
    ) -> Any:
        return self._coherence_result(
            targets,
            time_range=time_range,
            experiment="t2",
            plot=True if plot is None else plot,
            xaxis_type=xaxis_type or "log",
            n_cpmg=n_cpmg,
            shots=kwargs.get("shots"),
            interval=kwargs.get("interval"),
            use_simulator=bool(kwargs.get("use_simulator", False)),
        )

    def ramsey_experiment(
        self,
        targets: Collection[str] | str | None = None,
        *,
        time_range: Any | None = None,
        detuning: float | None = None,
        second_rotation_axis: str | None = None,
        spectator_state: str | None = None,
        plot: bool | None = None,
        **kwargs: Any,
    ) -> Any:
        return self._coherence_result(
            targets,
            time_range=time_range,
            experiment="ramsey",
            detuning=0.001 if detuning is None else float(detuning),
            second_rotation_axis=(second_rotation_axis or "Y"),
            spectator_state=spectator_state or "0",
            plot=True if plot is None else plot,
            xaxis_type="linear",
            shots=kwargs.get("shots"),
            interval=kwargs.get("interval"),
            use_simulator=bool(kwargs.get("use_simulator", False)),
        )

    def obtain_effective_control_frequency(self, *args: Any, **kwargs: Any) -> Any:
        return self.calibrate_control_frequency(*args, **kwargs)

    def jazz_experiment(self, *args: Any, **kwargs: Any) -> Any:
        return self._sweep_stub("jazz", *args, **kwargs)

    def obtain_coupling_strength(self, *args: Any, **kwargs: Any) -> Any:
        return self._result(data={"coupling_strength": self.coupling_strength})

    def scan_resonator_frequencies(
        self,
        target: str | None = None,
        *,
        frequency_range: Any | None = None,
        **_: Any,
    ) -> Any:
        import numpy as np

        del target
        if frequency_range is None:
            values = np.asarray(self.readout_frequencies)
        else:
            values = np.asarray(frequency_range, dtype=float)
        if len(values) >= 4:
            indices = np.linspace(0, len(values) - 1, 4, dtype=int)
            peaks = [float(values[index]) for index in indices]
        else:
            peaks = list(map(float, self.readout_frequencies[:4]))
        return self._result(
            data={
                "frequency_range": values,
                "response": np.zeros_like(values, dtype=float),
                "peaks": peaks,
            }
        )

    def resonator_spectroscopy(self, *args: Any, **kwargs: Any) -> Any:
        return self.scan_resonator_frequencies(*args, **kwargs)

    def measure_reflection_coefficient(self, target: str, **_: Any) -> Any:
        index = self.qubit_labels.index(target)
        return self._result(data={"target": target, "f_r": self.readout_frequencies[index]})

    def scan_qubit_frequencies(
        self,
        target: str,
        *,
        frequency_range: Any | None = None,
        **_: Any,
    ) -> Any:
        import numpy as np

        index = self.qubit_labels.index(target)
        values = (
            np.asarray(frequency_range, dtype=float)
            if frequency_range is not None
            else np.linspace(
                self.qubit_frequencies[index] - 0.1,
                self.qubit_frequencies[index] + 0.1,
                101,
            )
        )
        return self._result(
            data={
                "target": target,
                "frequency_range": values,
                "response": np.zeros_like(values, dtype=float),
                "f_q": self.qubit_frequencies[index],
            }
        )

    def qubit_spectroscopy(self, *args: Any, **kwargs: Any) -> Any:
        return self.scan_qubit_frequencies(*args, **kwargs)

    def measure_qubit_resonance(self, target: str, **kwargs: Any) -> Any:
        return self.scan_qubit_frequencies(target, **kwargs)

    def measure_electrical_delay(self, *args: Any, **kwargs: Any) -> Any:
        return self._result(data={"delay": 0.0})

    def find_optimal_readout_frequency(self, target: str, **kwargs: Any) -> Any:
        return self.measure_reflection_coefficient(target, **kwargs)

    def find_optimal_readout_amplitude(self, target: str, **_: Any) -> Any:
        return self._result(data={"target": target, "readout_amplitude": 0.1})

    def characterize_1q(self, targets: Collection[str] | str | None = None, **_: Any) -> Any:
        return self._result(
            data={
                "t1": self.t1_experiment(targets),
                "t2": self.t2_experiment(targets),
                "readout_snr": self.measure_readout_snr(targets),
            }
        )

    def characterize_2q(self, targets: Collection[str] | str | None = None, **_: Any) -> Any:
        return self.calibrate_2q(targets, plot=False)

    def _coherence_result(
        self,
        targets: Collection[str] | str | None,
        *,
        time_range: Any | None,
        experiment: str,
        plot: bool,
        xaxis_type: str,
        detuning: float = 0.001,
        second_rotation_axis: str = "Y",
        spectator_state: str = "0",
        n_cpmg: int | None = None,
        shots: int | None = None,
        interval: float | None = None,
        use_simulator: bool = False,
    ) -> Any:
        time_values = self._default_coherence_time_values(time_range, experiment)
        labels = self._target_labels(targets)
        shots = 1024 if shots is None else int(shots)
        interval = 0.0 if interval is None else float(interval)
        subgroups = [labels]
        if experiment in {"t1", "t2"}:
            run_logger(logger).info(f"Target qubits: {labels}")
            run_logger(logger).info(f"Subgroups: {subgroups}")
            experiment_name = "T1" if experiment == "t1" else "T2"
            for idx, subgroup in enumerate(subgroups):
                if subgroup:
                    run_logger(logger).info(
                        f"({idx + 1}/{len(subgroups)}) Conducting {experiment_name} "
                        f"experiment for {subgroup}...\n"
                    )

        if use_simulator:
            data = self._simulated_coherence_data(
                subgroups,
                time_values,
                experiment=experiment,
                xaxis_type=xaxis_type,
                detuning=detuning,
                second_rotation_axis=second_rotation_axis,
                spectator_state=spectator_state,
                n_cpmg=n_cpmg,
                shots=shots,
                interval=interval,
            )
        else:
            data = self._analytic_coherence_data(
                labels,
                time_values,
                experiment=experiment,
                xaxis_type=xaxis_type,
                detuning=detuning,
                second_rotation_axis=second_rotation_axis,
                spectator_state=spectator_state,
                shots=shots,
            )
        result = self._experiment_result(data)
        if plot:
            result.plot()
        return result

    @staticmethod
    def _default_coherence_time_values(time_range: Any | None, experiment: str) -> Any:
        import numpy as np

        if time_range is not None:
            return np.asarray(time_range, dtype=float)
        if experiment == "ramsey":
            return np.arange(0.0, 10001.0, 100.0)
        if experiment == "t1":
            return np.geomspace(100.0, 200_000.0, 51)
        return np.geomspace(300.0, 200_000.0, 51)

    def _analytic_coherence_data(
        self,
        labels: list[str],
        time_values: Any,
        *,
        experiment: str,
        xaxis_type: str,
        detuning: float,
        second_rotation_axis: str,
        spectator_state: str,
        shots: int,
    ) -> dict[str, Any]:
        """Closed-form coherence curves with deterministic shot noise."""
        import numpy as np

        if experiment == "ramsey":
            spectator_qubits = [label for label in self.qubit_labels if label not in labels]
            run_logger(logger).info(f"Target qubits: {labels}")
            run_logger(logger).info(f"Spectator qubits: {spectator_qubits}")

        data: dict[str, Any] = {}
        for target in labels:
            ge_target = self._ge_label(target)
            index = self.qubit_labels.index(ge_target)
            t1_us, t2_us = self._qubit_lifetime(index)
            t1_ns = float(t1_us) * 1000.0
            t2_ns = float(t2_us) * 1000.0
            target_time_values = (
                self._coherence_time_values(time_values, index)
                if experiment in {"t1", "t2"}
                else time_values
            )
            rabi_param = self._rabi_params.get(target) or self._synthetic_rabi_param(target)

            sigma = self._shot_sigma(shots)
            rng = self._noise_rng(experiment, target)

            if experiment == "t1":
                population = np.exp(-target_time_values / max(t1_ns, 1.0))
                clean = 1.0 - 2.0 * population
                measured = clean + sigma * rng.normal(size=clean.shape)
                signal = 0.5 + 0.5j * measured
                data[target] = _coherence_value(
                    target=target,
                    data=signal,
                    sweep_range=target_time_values,
                    title="T1 decay",
                    xlabel="Time (us)",
                    ylabel="Measured value",
                    xaxis=xaxis_type,
                    rabi_param=rabi_param,
                    state_centers=self.state_centers.get(ge_target),
                    t1=t1_ns,
                    t1_err=0.0,
                    r2=self._r_squared(measured, clean),
                )
            elif experiment == "t2":
                envelope = np.exp(-target_time_values / max(t2_ns, 1.0))
                clean = 2.0 * envelope - 1.0
                measured = clean + sigma * rng.normal(size=clean.shape)
                signal = 0.5 + 0.5j * measured
                data[target] = _coherence_value(
                    target=target,
                    data=signal,
                    sweep_range=target_time_values,
                    title="T2 echo",
                    xlabel="Time (us)",
                    ylabel="Measured value",
                    xaxis=xaxis_type,
                    rabi_param=rabi_param,
                    state_centers=self.state_centers.get(ge_target),
                    t2=t2_ns,
                    t2_err=0.0,
                    r2=self._r_squared(measured, clean),
                )
            else:
                envelope = np.exp(-time_values / max(t2_ns, 1.0))
                ramsey_freq = abs(detuning)
                # The Bloch vector precesses at the detuning; a second pi/2 pulse about Y
                # reads its X component (cos) and one about X reads -Y (sin with the
                # opposite sign), so the (X-axis, Y-axis) pair traces a counter-clockwise
                # spiral for positive detuning.
                direction = -1.0 if detuning < 0 else 1.0
                fit_phase = 0.5 * np.pi * direction if second_rotation_axis == "X" else 0.0
                clean = envelope * np.cos(2.0 * np.pi * ramsey_freq * time_values + fit_phase)
                rng = self._noise_rng(experiment, target, second_rotation_axis)
                measured = clean + sigma * rng.normal(size=clean.shape)
                signal = 0.5 + 0.5j * measured
                bare_freq = self.qubit_frequencies[index]
                data[target] = _coherence_value(
                    target=target,
                    data=signal,
                    sweep_range=time_values,
                    title="Ramsey",
                    xlabel="Time (ns)",
                    ylabel="Measured value",
                    xaxis=xaxis_type,
                    rabi_param=rabi_param,
                    state_centers=self.state_centers.get(ge_target),
                    t2=t2_ns,
                    ramsey_freq=ramsey_freq,
                    fit_phase=fit_phase,
                    bare_freq=bare_freq,
                    r2=self._r_squared(measured, clean),
                )
                run_logger(logger).info(f"Bare frequency with |{spectator_state}>:")
                run_logger(logger).info(f"  {target}: {bare_freq:.6f}")
        return data

    def _simulated_coherence_data(
        self,
        subgroups: list[list[str]],
        time_values: Any,
        *,
        experiment: str,
        xaxis_type: str,
        detuning: float,
        second_rotation_axis: str,
        spectator_state: str,
        n_cpmg: int | None,
        shots: int,
        interval: float,
    ) -> dict[str, Any]:
        """Coherence curves from pulse sequences swept through the simulator."""
        from qxpulse import Waveform

        time_values = self.discretize_time_range(
            time_values,
            sampling_period=float(Waveform.SAMPLING_PERIOD),
        )
        sweep_options = {"shots": shots, "interval": interval, "xaxis_type": xaxis_type}

        data: dict[str, Any] = {}
        for subgroup in subgroups:
            if not subgroup:
                continue
            if experiment == "t1":
                data.update(self._simulated_t1_data(subgroup, time_values, **sweep_options))
            elif experiment == "t2":
                data.update(
                    self._simulated_t2_data(subgroup, time_values, n_cpmg=n_cpmg, **sweep_options)
                )
            else:
                data.update(
                    self._simulated_ramsey_data(
                        subgroup,
                        time_values,
                        detuning=detuning,
                        second_rotation_axis=second_rotation_axis,
                        spectator_state=spectator_state,
                        **sweep_options,
                    )
                )
        return data

    def _simulated_t1_data(
        self,
        subgroup: list[str],
        time_values: Any,
        *,
        shots: int,
        interval: float,
        xaxis_type: str,
    ) -> dict[str, Any]:
        """Simulate T1 decay after a pi pulse and a variable delay."""
        import numpy as np
        from qxpulse import PulseSchedule
        from qxpulse.blank import Blank

        data: dict[str, Any] = {}

        def sequence(duration: float) -> Any:
            with PulseSchedule(subgroup) as ps:
                for target in subgroup:
                    ps.set_frequency(
                        target,
                        self.qubit_frequencies[self.qubit_labels.index(self._ge_label(target))],
                    )
                    ps.add(target, self.get_hpi_pulse(target).repeated(2))
                    ps.add(target, Blank(duration))
            return ps

        sweep_result = self.sweep_parameter(
            sequence=sequence,
            sweep_range=time_values,
            targets=subgroup,
            shots=shots,
            interval=interval,
            plot=False,
            title="T1 decay",
            xlabel="Time (us)",
            ylabel="Measured value",
            xaxis_type=xaxis_type,
            use_simulator=True,
        )
        for target, sweep_data in sweep_result.data.items():
            ge_target = self._ge_label(target)
            index = self.qubit_labels.index(ge_target)
            t1_us, _ = self._qubit_lifetime(index)
            t1_ns = float(t1_us) * 1000.0
            sweep_range = self._coherence_time_values(
                np.asarray(sweep_data.sweep_range, dtype=float),
                index,
            )
            rabi_param = self._rabi_params.get(target) or self._synthetic_rabi_param(target)
            data[target] = _coherence_value(
                target=target,
                data=np.asarray(sweep_data.data, dtype=complex),
                sweep_range=sweep_range,
                title="T1 decay",
                xlabel="Time (us)",
                ylabel="Measured value",
                xaxis=xaxis_type,
                rabi_param=rabi_param,
                state_centers=self.state_centers.get(ge_target),
                t1=t1_ns,
                t1_err=0.0,
                r2=1.0,
            )
        return data

    def _simulated_t2_data(
        self,
        subgroup: list[str],
        time_values: Any,
        *,
        n_cpmg: int | None,
        shots: int,
        interval: float,
        xaxis_type: str,
    ) -> dict[str, Any]:
        """Simulate a Hahn-echo or CPMG T2 sequence."""
        import numpy as np
        from qxpulse import PulseSchedule, Waveform
        from qxpulse.blank import Blank
        from qxpulse.library.cpmg import CPMG

        data: dict[str, Any] = {}
        cpmg_count = 1 if n_cpmg is None else int(n_cpmg)

        def sequence(duration: float) -> Any:
            with PulseSchedule(subgroup) as ps:
                for target in subgroup:
                    ge_target = self._ge_label(target)
                    index = self.qubit_labels.index(ge_target)
                    ps.set_frequency(target, self.qubit_frequencies[index])
                    hpi = self.get_hpi_pulse(target)
                    pi = hpi.repeated(2).shifted(np.pi / 2)
                    ps.add(target, hpi)
                    if n_cpmg is not None:
                        total_blank = duration - pi.duration * cpmg_count
                        if total_blank > 0:
                            total_blank_samples = int(
                                np.floor(total_blank / float(Waveform.SAMPLING_PERIOD) + 1e-9)
                            )
                            tau_samples = total_blank_samples // (2 * cpmg_count)
                            tau = tau_samples * float(Waveform.SAMPLING_PERIOD)
                            ps.add(target, CPMG(tau=tau, pi=pi, n=cpmg_count))
                        else:
                            ps.add(target, Blank(duration))
                    else:
                        tau = pi.duration * 5
                        cpmg = CPMG(tau=tau, pi=pi, n=2)
                        n_repeats = int(duration // cpmg.duration)
                        remainder = duration % cpmg.duration
                        if n_repeats > 0:
                            ps.add(target, cpmg.repeated(n_repeats))
                        if remainder > 0:
                            ps.add(target, Blank(remainder))
                    ps.add(target, hpi.scaled(-1))
            return ps

        sweep_result = self.sweep_parameter(
            sequence=sequence,
            sweep_range=time_values,
            targets=subgroup,
            shots=shots,
            interval=interval,
            plot=False,
            xaxis_type=xaxis_type,
            use_simulator=True,
        )
        for target, sweep_data in sweep_result.data.items():
            ge_target = self._ge_label(target)
            index = self.qubit_labels.index(ge_target)
            _, t2_us = self._qubit_lifetime(index)
            t2_ns = float(t2_us) * 1000.0
            sweep_range = self._coherence_time_values(
                np.asarray(sweep_data.sweep_range, dtype=float),
                index,
            )
            rabi_param = self._rabi_params.get(target) or self._synthetic_rabi_param(target)
            data[target] = _coherence_value(
                target=target,
                data=np.asarray(sweep_data.data, dtype=complex),
                sweep_range=sweep_range,
                title="T2 echo",
                xlabel="Time (us)",
                ylabel="Measured value",
                xaxis=xaxis_type,
                rabi_param=rabi_param,
                state_centers=self.state_centers.get(ge_target),
                t2=t2_ns,
                t2_err=0.0,
                r2=1.0,
            )
        return data

    def _simulated_ramsey_data(
        self,
        subgroup: list[str],
        time_values: Any,
        *,
        detuning: float,
        second_rotation_axis: str,
        spectator_state: str,
        shots: int,
        interval: float,
        xaxis_type: str,
    ) -> dict[str, Any]:
        """Simulate a detuned Ramsey sequence with optional spectator excitation."""
        import numpy as np
        from qxpulse import PulseSchedule
        from qxpulse.blank import Blank

        data: dict[str, Any] = {}
        spectator_qubits = [label for label in self.qubit_labels if label not in subgroup]
        run_logger(logger).info(f"Target qubits: {subgroup}")
        run_logger(logger).info(f"Spectator qubits: {spectator_qubits}")

        def sequence(duration: float) -> Any:
            target_list_local = list(subgroup)
            if spectator_state != "0":
                target_list_local = list(dict.fromkeys([*subgroup, *spectator_qubits]))
            with PulseSchedule(target_list_local) as ps:
                for target in subgroup:
                    ge_target = self._ge_label(target)
                    index = self.qubit_labels.index(ge_target)
                    ps.set_frequency(target, self.qubit_frequencies[index] + detuning)
                for spectator in spectator_qubits:
                    if spectator in target_list_local:
                        index = self.qubit_labels.index(spectator)
                        ps.set_frequency(spectator, self.qubit_frequencies[index])
                if spectator_state != "0":
                    for spectator in spectator_qubits:
                        if spectator in target_list_local:
                            ps.add(
                                spectator,
                                self.get_pulse_for_state(spectator, spectator_state),
                            )
                    ps.barrier()
                for target in subgroup:
                    x90 = self.get_hpi_pulse(target)
                    ps.add(target, x90)
                    ps.add(target, Blank(duration))
                    if second_rotation_axis == "X":
                        ps.add(target, x90.shifted(np.pi))
                    else:
                        ps.add(target, x90.shifted(-0.5 * np.pi))
            return ps

        sweep_result = self.sweep_parameter(
            sequence=sequence,
            sweep_range=time_values,
            targets=subgroup,
            shots=shots,
            interval=interval,
            plot=False,
            use_simulator=True,
        )
        for target, sweep_data in sweep_result.data.items():
            ge_target = self._ge_label(target)
            _, t2_us = self._qubit_lifetime(self.qubit_labels.index(ge_target))
            t2_ns = float(t2_us) * 1000.0
            bare_freq = self.qubit_frequencies[self.qubit_labels.index(ge_target)]
            rabi_param = self._rabi_params.get(target) or self._synthetic_rabi_param(target)
            data[target] = _coherence_value(
                target=target,
                data=np.asarray(sweep_data.data, dtype=complex),
                sweep_range=np.asarray(sweep_data.sweep_range, dtype=float),
                title="Ramsey",
                xlabel="Time (ns)",
                ylabel="Measured value",
                xaxis=xaxis_type,
                rabi_param=rabi_param,
                state_centers=self.state_centers.get(ge_target),
                t2=t2_ns,
                ramsey_freq=abs(detuning),
                bare_freq=bare_freq,
                r2=1.0,
            )
            run_logger(logger).info(f"Bare frequency with |{spectator_state}>:")
            run_logger(logger).info(f"  {target}: {bare_freq:.6f}")
        return data

    def _coherence_time_values(self, time_values: Any, index: int) -> Any:
        import numpy as np

        qid_jitter = ((index % 7) - 3) * 0.01
        scale = 1.0 + qid_jitter + random.uniform(-0.025, 0.025)  # noqa: S311 - simulated noise
        return np.asarray(time_values, dtype=float) * max(scale, 0.1)
