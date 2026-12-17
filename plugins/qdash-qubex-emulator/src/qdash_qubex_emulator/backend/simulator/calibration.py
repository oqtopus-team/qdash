"""Single-qubit pulse calibration, Rabi, and gate helpers for ``QubexEmulatorExperiment``."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from .plotting import _plot_amplitude_fit, _plot_iq_series, _plot_normalized_series
from .qxsim import _simulation_dependencies
from .results import _EmulatedPulseCalibrationData, _FallbackExperimentResult, _NormalizedRabiData

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from .simulation import QubexEmulatorExperiment


class _PulseCalibrationMixin:
    """Single-qubit pulse calibration, Rabi, and gate helpers."""

    def _default_drag_pulse(self, target: str, *, angle: float) -> Any:
        import numpy as np
        from qxpulse import Drag

        ge_target = self._ge_label(target)
        index = self.qubit_labels.index(ge_target)
        duration = self.hpi_duration if angle < np.pi else self.pi_duration
        beta = -0.5 / (2.0 * np.pi * self.qubit_anharmonicities[index])
        return Drag(
            duration=duration,
            amplitude=angle / np.pi,
            beta=beta,
            type="Gaussian",
        )

    def _ensure_default_drag_pulses(
        self,
        targets: Collection[str] | str | None = None,
        *,
        include_hpi: bool = True,
        include_pi: bool = True,
    ) -> None:
        for target in self._target_labels(targets):
            if include_hpi and target not in self.drag_hpi_pulses:
                self.drag_hpi_pulses[target] = self._default_drag_pulse(
                    target,
                    angle=1.5707963267948966,
                )
            if include_pi and target not in self.drag_pi_pulses:
                self.drag_pi_pulses[target] = self._default_drag_pulse(
                    target,
                    angle=3.141592653589793,
                )

    def calibrate_drag_hpi_pulse(
        self,
        targets: Collection[str] | str | None = None,
        *,
        repetitions: int = 20,
        plot: bool | None = True,
        **_: Any,
    ) -> Any:
        """Calibrate DRAG half-pi pulses with an experiment-like API."""
        try:
            np, _pd, _qx, _qt, Result, _StateClassifierGMM, _Control, QuantumSimulator = (
                _simulation_dependencies()
            )
        except ImportError:
            return self._lightweight_drag_calibration(targets, angle=1.5707963267948966)
        simulator = QuantumSimulator(self._qx_system())
        target_labels = self._target_labels(targets)
        data: dict[str, Any] = {}
        figures: dict[str, Any] = {}
        for target in target_labels:
            index = self.qubit_labels.index(target)
            beta = -0.5 / (2 * np.pi * self.qubit_anharmonicities[index])
            hpi_pulse = self._area_normalized_drag(self.hpi_duration, np.pi / 2, beta)
            pi_pulse = self._area_normalized_drag(self.pi_duration, np.pi, beta)
            self.drag_hpi_pulses[target] = hpi_pulse
            self.drag_pi_pulses[target] = pi_pulse
            repeat_result = self.repeat_sequence(
                {target: hpi_pulse},
                repetitions=repetitions,
                plot=plot,
                _simulator=simulator,
            )
            repeat_df = repeat_result["dataframe"]
            data[target] = {
                "target": target,
                "duration": self.hpi_duration,
                "amplitude": float(np.max(hpi_pulse.real)),
                "beta": float(beta),
                "repeat": repeat_df,
            }
            if repeat_result.figure is not None:
                figures[target] = repeat_result.figure
        return Result(data=data, figures=figures)

    def calibrate_drag_pi_pulse(
        self,
        targets: Collection[str] | str | None = None,
        *,
        plot: bool | None = True,
        **_: Any,
    ) -> Any:
        """Calibrate DRAG pi pulses from the same DRAG beta estimate."""
        try:
            (
                np,
                _pd,
                _qx,
                _qt,
                Result,
                _StateClassifierGMM,
                _Control,
                _QuantumSimulator,
            ) = _simulation_dependencies()
        except ImportError:
            return self._lightweight_drag_calibration(targets, angle=3.141592653589793)
        data: dict[str, Any] = {}
        for target in self._target_labels(targets):
            index = self.qubit_labels.index(target)
            beta = -0.5 / (2 * np.pi * self.qubit_anharmonicities[index])
            pi_pulse = self._area_normalized_drag(self.pi_duration, np.pi, beta)
            self.drag_pi_pulses[target] = pi_pulse
            data[target] = {
                "target": target,
                "duration": self.pi_duration,
                "amplitude": float(np.max(pi_pulse.real)),
                "beta": float(beta),
            }
        return Result(data=data)

    def correct_rabi_params(self, *args: Any, **kwargs: Any) -> Any:
        return self._result(data={"corrected": "rabi_params"})

    def correct_classifiers(self, *args: Any, **kwargs: Any) -> Any:
        return self._result(data={"corrected": "classifiers"})

    def correct_cr_params(self, *args: Any, **kwargs: Any) -> Any:
        return self._result(data={"corrected": "cr_params"})

    def correct_calibration(self, *args: Any, **kwargs: Any) -> Any:
        return self._result(data={"corrected": "calibration"})

    def calibrate_default_pulse(
        self,
        targets: Collection[str] | str | None = None,
        **kwargs: Any,
    ) -> Any:
        return self.calibrate_drag_hpi_pulse(targets, **kwargs)

    def calibrate_hpi_pulse(
        self,
        targets: Collection[str] | str | None = None,
        **kwargs: Any,
    ) -> Any:
        del kwargs
        return self._pulse_calibration_result(targets, angle=1.5707963267948966)

    def calibrate_pi_pulse(
        self,
        targets: Collection[str] | str | None = None,
        **kwargs: Any,
    ) -> Any:
        del kwargs
        return self._pulse_calibration_result(targets, angle=3.141592653589793)

    def _pulse_calibration_result(
        self,
        targets: Collection[str] | str | None = None,
        *,
        angle: float,
    ) -> Any:
        import numpy as np

        data: dict[str, Any] = {}
        figures: dict[str, Any] = {}
        is_hpi = angle < np.pi
        duration = self.hpi_duration if is_hpi else self.pi_duration
        # Amplitude that rotates by ``angle`` within ``duration`` at the device's Rabi rate.
        amplitude = self.CONTROL_AMPLITUDE_SCALE * (angle / np.pi) * (self.pi_duration / duration)
        title = "HPI pulse calibration" if is_hpi else "PI pulse calibration"
        sweep = np.linspace(0.0, 2.0 * amplitude, 25)
        # The calibration repeats the pulse until the calibrated amplitude flips the qubit
        # (twice for a pi/2 pulse, once for a pi pulse), so the sweep shows one peak at the
        # calibrated amplitude and returns to the ground state at twice that amplitude.
        model = -np.cos(np.pi * sweep / amplitude)
        sigma = self._shot_sigma(None)
        for target in self._target_labels(targets):
            if is_hpi:
                self.drag_hpi_pulses[target] = self._default_drag_pulse(target, angle=angle)
            else:
                self.drag_pi_pulses[target] = self._default_drag_pulse(target, angle=angle)
            rng = self._noise_rng("pulse", title, target)
            measured = model + sigma * rng.normal(size=model.shape)
            r2 = self._r_squared(measured, model)
            figure = _plot_amplitude_fit(
                target=target,
                x=sweep,
                y=measured,
                fit_y=model,
                title=title,
                annotation=f"amplitude = {amplitude:.4g}, R² = {r2:.3f}",
                calibrated=amplitude,
            )
            figures[target] = figure
            data[target] = _EmulatedPulseCalibrationData(
                target=target, calib_value=amplitude, r2=r2, figure=figure
            )
        return self._result(data=data, figures=figures, figure=next(iter(figures.values()), None))

    def calibrate_ef_pulse(
        self,
        targets: Collection[str] | str | None = None,
        **kwargs: Any,
    ) -> Any:
        return self.calibrate_ef_hpi_pulse(targets, **kwargs)

    def calibrate_ef_hpi_pulse(
        self,
        targets: Collection[str] | str | None = None,
        **kwargs: Any,
    ) -> Any:
        result = self.calibrate_drag_hpi_pulse(targets, **kwargs)
        for target in self._target_labels(targets):
            self.ef_hpi_pulses[target] = self.drag_hpi_pulses[target]
        return result

    def calibrate_ef_pi_pulse(
        self,
        targets: Collection[str] | str | None = None,
        **kwargs: Any,
    ) -> Any:
        result = self.calibrate_drag_pi_pulse(targets, **kwargs)
        for target in self._target_labels(targets):
            self.ef_pi_pulses[target] = self.drag_pi_pulses[target]
        return result

    def calibrate_drag_amplitude(
        self,
        targets: Collection[str] | str | None = None,
        **kwargs: Any,
    ) -> Any:
        return self.calibrate_drag_hpi_pulse(targets, **kwargs)

    def calibrate_drag_beta(
        self,
        targets: Collection[str] | str | None = None,
        **_: Any,
    ) -> Any:
        import numpy as np

        data = {}
        for target in self._target_labels(targets):
            index = self.qubit_labels.index(target)
            data[target] = -0.5 / (2 * np.pi * self.qubit_anharmonicities[index])
        return self._result(data=data)

    def calibrate_1q(
        self,
        targets: Collection[str] | str | None = None,
        **kwargs: Any,
    ) -> Any:
        return self.calibrate_drag_hpi_pulse(targets, **kwargs)

    @property
    def pulse(self) -> QubexEmulatorExperiment:
        """Expose an experiment-like pulse service."""
        return self

    @property
    def dt(self) -> float:
        """Sampling period used by the emulated experiment, in seconds."""
        return 1e-9

    def x90(self, target: str) -> Any:
        self._ensure_default_drag_pulses([target], include_hpi=True, include_pi=False)
        return self.drag_hpi_pulses[target]

    def x90m(self, target: str) -> Any:
        return self.x90(target).scaled(-1)

    def x180(self, target: str) -> Any:
        self._ensure_default_drag_pulses([target], include_hpi=False, include_pi=True)
        return self.drag_pi_pulses[target]

    def y90(self, target: str) -> Any:
        import numpy as np

        return self.x90(target).shifted(0.5 * np.pi)

    def y90m(self, target: str) -> Any:
        import numpy as np

        return self.x90(target).shifted(-0.5 * np.pi)

    def y180(self, target: str) -> Any:
        import numpy as np

        return self.x180(target).shifted(0.5 * np.pi)

    def z90(self) -> Any:
        import numpy as np
        import qubex as qx

        return qx.pulse.VirtualZ(0.5 * np.pi)

    def z180(self) -> Any:
        import numpy as np
        import qubex as qx

        return qx.pulse.VirtualZ(np.pi)

    def hadamard(self, target: str) -> Any:
        import qubex as qx

        return qx.PulseArray([self.z180(), self.y90(target)])

    def readout(self, target: str) -> Any:
        import qubex as qx

        return qx.pulse.FlatTop(
            duration=self.readout_duration,
            amplitude=1.0,
            tau=min(16.0, self.readout_duration / 4.0),
            phase=0.0,
            beta=0.0,
        )

    def check_waveform(self, waveform: Any | None = None, **_: Any) -> Any:
        return self._result(data={"waveform": waveform, "ok": True})

    def check_rabi(
        self,
        targets: Collection[str] | str | None = None,
        *,
        time_range: Any | None = None,
        store_params: bool | None = None,
        rabi_level: str | None = None,
        plot: bool | None = None,
        **kwargs: Any,
    ) -> Any:
        if rabi_level is None:
            rabi_level = "ge"
        labels = self._target_labels(targets)
        amplitudes = {target: self._default_amplitude(target) for target in labels}
        if rabi_level == "ef":
            return self.ef_rabi_experiment(
                amplitudes=amplitudes,
                time_range=time_range,
                store_params=store_params,
                plot=plot,
                **kwargs,
            )
        return self.rabi_experiment(
            amplitudes=amplitudes,
            time_range=time_range,
            store_params=store_params,
            plot=plot,
            **kwargs,
        )

    def obtain_rabi_params(
        self,
        targets: Collection[str] | str | None = None,
        *,
        time_range: Any | None = None,
        amplitudes: dict[str, float] | None = None,
        frequencies: dict[str, float] | None = None,
        is_damped: bool | None = None,
        fit_threshold: float | None = None,
        plot: bool | None = None,
        store_params: bool | None = None,
        simultaneous: bool | None = None,
        **kwargs: Any,
    ) -> Any:
        del frequencies, is_damped, fit_threshold, simultaneous
        labels = self._target_labels(targets)
        amplitudes = amplitudes or {target: self._default_amplitude(target) for target in labels}
        return self.rabi_experiment(
            amplitudes=amplitudes,
            time_range=time_range,
            plot=plot,
            store_params=True if store_params is None else store_params,
            **kwargs,
        )

    def obtain_ef_rabi_params(
        self,
        targets: Collection[str] | str | None = None,
        **kwargs: Any,
    ) -> Any:
        labels = self._target_labels(targets)
        amplitudes = kwargs.pop("amplitudes", None) or dict.fromkeys(labels, 1.0)
        return self.ef_rabi_experiment(amplitudes=amplitudes, **kwargs)

    def rabi_experiment(
        self,
        targets: Collection[str] | str | None = None,
        *,
        amplitudes: dict[str, float] | None = None,
        time_range: Any | None = None,
        ramptime: float | None = None,
        frequencies: dict[str, float] | None = None,
        detuning: float | None = None,
        is_damped: bool | None = None,
        fit_threshold: float | None = None,
        n_shots: int | None = None,
        shot_interval: float | None = None,
        plot: bool | None = None,
        store_params: bool | None = None,
        **_: Any,
    ) -> Any:
        del frequencies, detuning, is_damped, fit_threshold, shot_interval
        if plot is None:
            plot = True
        labels = self._target_labels(targets) if amplitudes is None else list(amplitudes)
        amplitudes = amplitudes or {target: self._default_amplitude(target) for target in labels}
        result = self._rabi_result(
            amplitudes=amplitudes,
            time_range=time_range,
            ramptime=ramptime,
            store_params=bool(store_params),
            transition="ge",
            shots=n_shots,
        )
        if plot:
            result.plot()
        return result

    def ef_rabi_experiment(
        self,
        targets: Collection[str] | str | None = None,
        *,
        amplitudes: dict[str, float] | None = None,
        time_range: Any | None = None,
        ramptime: float | None = None,
        frequencies: dict[str, float] | None = None,
        detuning: float | None = None,
        is_damped: bool | None = None,
        n_shots: int | None = None,
        shot_interval: float | None = None,
        plot: bool | None = None,
        store_params: bool | None = None,
        **kwargs: Any,
    ) -> Any:
        del frequencies, detuning, is_damped, n_shots, shot_interval, kwargs
        if plot is None:
            plot = True
        labels = self._target_labels(targets) if amplitudes is None else list(amplitudes)
        amplitudes = amplitudes or {target: self._default_amplitude(target) for target in labels}
        result = self._rabi_result(
            amplitudes=amplitudes,
            time_range=time_range,
            ramptime=ramptime,
            store_params=bool(store_params),
            transition="ef",
        )
        if plot:
            result.plot()
        return result

    def obtain_freq_rabi_relation(self, *args: Any, **kwargs: Any) -> Any:
        return self._result(data={"slope": 1.0, "intercept": 0.0})

    def obtain_ampl_rabi_relation(self, *args: Any, **kwargs: Any) -> Any:
        return self._result(data={"slope": 1.0, "intercept": 0.0})

    def calibrate_control_frequency(
        self,
        targets: Collection[str] | str | None = None,
        **_: Any,
    ) -> Any:
        return self._result(
            data={
                target: self.qubit_frequencies[self.qubit_labels.index(target)]
                for target in self._target_labels(targets)
            }
        )

    def calibrate_ef_control_frequency(
        self,
        targets: Collection[str] | str | None = None,
        **kwargs: Any,
    ) -> Any:
        return self.calibrate_control_frequency(targets, **kwargs)

    def calibrate_readout_frequency(
        self,
        targets: Collection[str] | str | None = None,
        **_: Any,
    ) -> Any:
        return self._result(
            data={
                target: self.readout_frequencies[self.qubit_labels.index(target)]
                for target in self._target_labels(targets)
            }
        )

    def optimize_x90(self, targets: Collection[str] | str | None = None, **kwargs: Any) -> Any:
        return self.calibrate_drag_hpi_pulse(targets, **kwargs)

    def optimize_drag_x90(
        self,
        targets: Collection[str] | str | None = None,
        **kwargs: Any,
    ) -> Any:
        return self.calibrate_drag_hpi_pulse(targets, **kwargs)

    def optimize_pulse(self, *args: Any, **kwargs: Any) -> Any:
        return self._result(data={"optimized": True})

    def _lightweight_drag_calibration(
        self,
        targets: Collection[str] | str | None,
        *,
        angle: float,
    ) -> Any:
        import numpy as np

        data = {}
        for target in self._target_labels(targets):
            index = self.qubit_labels.index(target)
            duration = self.hpi_duration if angle < np.pi else self.pi_duration
            beta = -0.5 / (2.0 * np.pi * self.qubit_anharmonicities[index])
            pulse = self._default_drag_pulse(target, angle=angle)
            if angle < np.pi:
                self.drag_hpi_pulses[target] = pulse
            else:
                self.drag_pi_pulses[target] = pulse
            data[target] = {
                "target": target,
                "duration": duration,
                "amplitude": float(angle / np.pi),
                "beta": float(beta),
            }
        return self._result(data=data)

    def _synthetic_rabi_param(self, target: str, *, frequency: float | None = None) -> Any:
        try:
            from qubex.experiment.models.rabi_param import RabiParam
        except ImportError:
            RabiParam = None

        values = {
            "target": target,
            "amplitude": 0.5,
            "frequency": frequency if frequency is not None else 1.0 / (2.0 * self.pi_duration),
            "phase": 0.0,
            "offset": 0.0,
            "noise": 0.0,
            "angle": 0.0,
            "distance": 0.5,
            "r2": 1.0,
            "reference_phase": 0.0,
        }
        if RabiParam is None:
            return SimpleNamespace(**values)
        return RabiParam(**values)

    def _rabi_result(
        self,
        *,
        amplitudes: Mapping[str, float],
        time_range: Any | None,
        ramptime: float | None,
        store_params: bool,
        transition: str,
        shots: int | None = None,
    ) -> Any:
        import numpy as np

        try:
            from qubex.experiment.models.experiment_result import (
                ExperimentResult,
                RabiData,
            )
            from qubex.experiment.models.rabi_param import RabiParam
        except ImportError:
            ExperimentResult = None
            RabiData = None
            RabiParam = None

        if time_range is None:
            time_range_array = np.linspace(0.0, 2.0 * self.pi_duration, 41)
        else:
            time_range_array = np.asarray(time_range, dtype=float)
        effective_time_range = time_range_array + float(ramptime or 0.0)

        rabi_data = {}
        rabi_params = {}
        for input_label, amplitude in amplitudes.items():
            target = self._resolve_rabi_label(input_label, transition=transition)
            frequency = self.calc_rabi_rate(target, amplitude=float(amplitude))
            phase = 0.0
            model = np.cos(2.0 * np.pi * frequency * effective_time_range + phase) * np.exp(
                -effective_time_range / self.RABI_DECAY_NS
            )
            sigma = self._shot_sigma(shots)
            rng = self._noise_rng("rabi", transition, target, float(amplitude))
            oscillation = model + sigma * rng.normal(size=model.shape)
            data = 0.5 + 0.5j * oscillation
            r2 = self._r_squared(oscillation, model)

            if RabiParam is None:
                rabi_param = SimpleNamespace(
                    target=target,
                    amplitude=0.5,
                    frequency=frequency,
                    phase=phase,
                    offset=0.0,
                    noise=sigma,
                    angle=0.0,
                    distance=0.5,
                    r2=r2,
                    reference_phase=0.0,
                )
            else:
                rabi_param = RabiParam(
                    target=target,
                    amplitude=0.5,
                    frequency=frequency,
                    phase=phase,
                    offset=0.0,
                    noise=sigma,
                    angle=0.0,
                    distance=0.5,
                    r2=r2,
                    reference_phase=0.0,
                )
            rabi_params[target] = rabi_param

            if RabiData is None:
                value = SimpleNamespace(
                    target=target,
                    data=data,
                    time_range=effective_time_range,
                    rabi_param=rabi_param,
                    state_centers=self.state_centers.get(self._ge_label(target)),
                )
                value.normalized = 2.0 * np.asarray(data, dtype=complex).imag

                def _plot(
                    *,
                    target: str = target,
                    time_range: Any = effective_time_range,
                    normalized: Any = value.normalized,
                    data: Any = data,
                    normalize: bool = True,
                    return_figure: bool = False,
                    **plot_kwargs: Any,
                ) -> Any:
                    if normalize:
                        return _plot_normalized_series(
                            target=target,
                            x=time_range,
                            y=normalized,
                            title=f"Rabi oscillation : {target}",
                            xlabel="Drive duration (ns)",
                            ylabel="Normalized signal",
                            filename="rabi_data",
                            return_figure=return_figure,
                            **plot_kwargs,
                        )
                    return _plot_iq_series(
                        target=target,
                        x=time_range,
                        data=data,
                        title=f"Rabi oscillation : {target}",
                        xlabel="Drive duration (ns)",
                        ylabel="Signal (arb. units)",
                        filename="rabi_data",
                        return_figure=return_figure,
                        **plot_kwargs,
                    )

                value.plot = _plot
                rabi_data[target] = value
            else:
                rabi_data[target] = _NormalizedRabiData(
                    RabiData(
                        target=target,
                        data=data,
                        time_range=effective_time_range,
                        rabi_param=rabi_param,
                        state_centers=self.state_centers.get(self._ge_label(target)),
                    )
                )

        if store_params:
            self.store_rabi_params(rabi_params)

        if ExperimentResult is None:
            return _FallbackExperimentResult(data=rabi_data, rabi_params=rabi_params)
        return ExperimentResult(data=rabi_data, rabi_params=rabi_params)

    def _area_normalized_drag(self, duration: float, area: float, beta: float) -> Any:
        np, _pd, qx, _qt, _Result, _StateClassifierGMM, _Control, _QuantumSimulator = (
            _simulation_dependencies()
        )
        pulse = qx.pulse.Drag(duration=duration, amplitude=1.0, beta=beta, type="Gaussian")
        norm_factor = area / float(np.sum(np.abs(pulse.values) * pulse.SAMPLING_PERIOD))
        return pulse.scaled(norm_factor)
