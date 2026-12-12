"""Cross-resonance calibration and Hamiltonian tomography for ``QubexEmulatorExperiment``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .qxsim import _simulation_dependencies

if TYPE_CHECKING:
    from collections.abc import Collection


class _CrossResonanceMixin:
    """Cross-resonance parameter calibration and Hamiltonian tomography."""

    def obtain_cr_params(
        self,
        control_qubit: str,
        target_qubit: str,
        *,
        tomography_duration: float = 400.0,
        tomography_samples: int = 80,
        plot: bool | None = True,
        **_: Any,
    ) -> Any:
        """Obtain echoed ZX90 CR parameters with a QUBEX-like API."""
        try:
            (
                np,
                _pd,
                qx,
                _qt,
                Result,
                _StateClassifierGMM,
                _Control,
                QuantumSimulator,
            ) = _simulation_dependencies()
        except ImportError:
            return self._lightweight_cr_params(control_qubit, target_qubit)
        simulator = QuantumSimulator(self._qx_system())
        control_index = self.qubit_labels.index(control_qubit)
        target_index = self.qubit_labels.index(target_qubit)
        frequency_diff = (
            self.qubit_frequencies[control_index] - self.qubit_frequencies[target_index]
        )
        cr_amplitude_max = 0.75 * abs(frequency_diff)
        cr_phase_offset = 0.25 * np.pi
        cr_ramptime = 16
        xt_ratio = 0.01
        xt_phase_offset = 0.5 * np.pi
        rotary_multiple = 17
        duration_unit = 16
        pi_pulse = self.drag_pi_pulses.get(control_qubit)
        if pi_pulse is None:
            self.calibrate_drag_pi_pulse([control_qubit], plot=False)
            pi_pulse = self.drag_pi_pulses[control_qubit]

        def cr_sequence(
            *,
            duration: float,
            cr_amplitude: float,
            cr_phase: float,
            cancel_amplitude: float,
            cancel_phase: float,
            echo: bool,
        ) -> Any:
            cr_beta = -1 / (2 * np.pi * frequency_diff)
            cr_waveform = qx.pulse.FlatTop(
                duration=duration,
                amplitude=2 * np.pi * cr_amplitude,
                tau=cr_ramptime,
                phase=cr_phase + cr_phase_offset,
                beta=cr_beta,
            )
            cancel_waveform = qx.pulse.FlatTop(
                duration=duration,
                amplitude=2 * np.pi * cancel_amplitude,
                tau=cr_ramptime,
                phase=cancel_phase,
                beta=-1 / (2 * np.pi * self.qubit_anharmonicities[target_index]),
            )
            crosstalk_waveform = qx.pulse.FlatTop(
                duration=duration,
                amplitude=2 * np.pi * cr_amplitude * xt_ratio,
                tau=cr_ramptime,
                phase=xt_phase_offset,
                beta=cr_beta,
            )
            channels = [
                qx.PulseChannel(
                    label="Control",
                    frequency=self.qubit_frequencies[control_index],
                    target=control_qubit,
                ),
                qx.PulseChannel(
                    label="CR",
                    frequency=self.qubit_frequencies[target_index],
                    target=control_qubit,
                ),
                qx.PulseChannel(
                    label="Crosstalk",
                    frequency=self.qubit_frequencies[target_index],
                    target=target_qubit,
                ),
                qx.PulseChannel(
                    label="Target",
                    frequency=self.qubit_frequencies[target_index],
                    target=target_qubit,
                ),
            ]
            with qx.PulseSchedule(channels) as cr:
                cr.add("CR", cr_waveform)
                cr.add("Crosstalk", crosstalk_waveform)
                cr.add("Target", cancel_waveform)
            if not echo:
                return cr
            with qx.PulseSchedule(channels) as ecr:
                ecr.call(cr)
                ecr.barrier()
                ecr.add("Control", pi_pulse)
                ecr.barrier()
                ecr.call(cr.scaled(-1))
                ecr.barrier()
                ecr.add("Control", pi_pulse)
            return ecr

        def simulate_cr(
            *,
            cr_amplitude: float,
            cr_phase: float,
            cancel_amplitude: float,
            cancel_phase: float,
            duration: float,
            echo: bool,
            control_state: str,
            n_samples: int = 120,
        ) -> Any:
            return simulator.mesolve(
                controls=cr_sequence(
                    duration=duration,
                    cr_amplitude=cr_amplitude,
                    cr_phase=cr_phase,
                    cancel_amplitude=cancel_amplitude,
                    cancel_phase=cancel_phase,
                    echo=echo,
                ),
                initial_state={control_qubit: control_state, target_qubit: "0"},
                n_samples=n_samples,
            )

        def hamiltonian_tomography(
            *,
            cr_amplitude: float,
            cr_phase: float,
            cancel_amplitude: float,
            cancel_phase: float,
        ) -> dict[str, Any]:
            result_0 = simulate_cr(
                cr_amplitude=cr_amplitude,
                cr_phase=cr_phase,
                cancel_amplitude=cancel_amplitude,
                cancel_phase=cancel_phase,
                duration=tomography_duration,
                echo=False,
                control_state="0",
                n_samples=tomography_samples,
            )
            result_1 = simulate_cr(
                cr_amplitude=cr_amplitude,
                cr_phase=cr_phase,
                cancel_amplitude=cancel_amplitude,
                cancel_phase=cancel_phase,
                duration=tomography_duration,
                echo=False,
                control_state="1",
                n_samples=tomography_samples,
            )
            times = result_0.times
            vectors_0 = result_0.get_bloch_vectors(target_qubit)
            vectors_1 = result_1.get_bloch_vectors(target_qubit)
            indices = (times >= cr_ramptime) & (times < times[-1] - cr_ramptime)
            times_fit = times[indices] - cr_ramptime * 0.5
            fit_0 = qx.fit.fit_rotation(times_fit, vectors_0[indices], plot=False)
            fit_1 = qx.fit.fit_rotation(times_fit, vectors_1[indices], plot=False)
            omega = np.concatenate(
                [
                    0.5 * (fit_0["Omega"] + fit_1["Omega"]),
                    0.5 * (fit_0["Omega"] - fit_1["Omega"]),
                ]
            )
            coeffs = dict(
                zip(
                    ["IX", "IY", "IZ", "ZX", "ZY", "ZZ"],
                    omega / (2 * np.pi),
                    strict=True,
                )
            )
            xt_rotation = coeffs["IX"] + 1j * coeffs["IY"]
            cr_rotation = coeffs["ZX"] + 1j * coeffs["ZY"]
            return {
                "coeffs": coeffs,
                "xt_rotation": xt_rotation,
                "cr_rotation": cr_rotation,
                "zx90_duration": float(1 / (4 * np.abs(cr_rotation))),
            }

        tomography_1 = hamiltonian_tomography(
            cr_amplitude=cr_amplitude_max,
            cr_phase=0.0,
            cancel_amplitude=0.0,
            cancel_phase=0.0,
        )
        cr_phase = -float(np.angle(tomography_1["cr_rotation"]))
        tomography_2 = hamiltonian_tomography(
            cr_amplitude=cr_amplitude_max,
            cr_phase=cr_phase,
            cancel_amplitude=0.0,
            cancel_phase=0.0,
        )
        cancel_pulse_max = -tomography_2["xt_rotation"]
        tomography_3 = hamiltonian_tomography(
            cr_amplitude=cr_amplitude_max,
            cr_phase=cr_phase,
            cancel_amplitude=float(np.abs(cancel_pulse_max)),
            cancel_phase=float(np.angle(cancel_pulse_max)),
        )
        zx_rate = float(tomography_3["coeffs"]["ZX"])
        cr_duration = float(
            ((tomography_3["zx90_duration"] / 2 + cr_ramptime) // duration_unit + 1) * duration_unit
        )

        def measure_target_z(cr_amplitude: float) -> float:
            ratio = cr_amplitude / cr_amplitude_max
            cancel_pulse = (cancel_pulse_max + zx_rate * rotary_multiple) * ratio
            result = simulate_cr(
                cr_amplitude=cr_amplitude,
                cr_phase=cr_phase,
                cancel_amplitude=float(np.abs(cancel_pulse)),
                cancel_phase=float(np.angle(cancel_pulse)),
                duration=cr_duration,
                echo=True,
                control_state="0",
                n_samples=2,
            )
            return float(result.get_bloch_vectors(target_qubit)[-1][2])

        amplitude_range = np.linspace(cr_amplitude_max * 0.8, cr_amplitude_max * 1.2, 20)
        z_values = np.array([measure_target_z(float(amplitude)) for amplitude in amplitude_range])
        fit_result = qx.fit.fit_polynomial(
            x=amplitude_range,
            y=z_values,
            degree=3,
            plot=False,
        )
        cr_amplitude = float(fit_result["root"])
        ratio = cr_amplitude / cr_amplitude_max
        cancel_pulse = (cancel_pulse_max + zx_rate * rotary_multiple) * ratio
        cr_label = f"{control_qubit}-{target_qubit}"
        cr_param = {
            "control": control_qubit,
            "target": target_qubit,
            "duration": cr_duration,
            "ramptime": cr_ramptime,
            "cr_amplitude": cr_amplitude,
            "cr_phase": cr_phase,
            "cancel_amplitude": float(np.abs(cancel_pulse)),
            "cancel_phase": float(np.angle(cancel_pulse)),
            "cr_amplitude_max": cr_amplitude_max,
        }
        self.cr_params[cr_label] = cr_param
        self.rzx90_duration = 2.0 * cr_duration + 2.0 * self.pi_duration
        self.cx_duration = self.rzx90_duration + self.hpi_duration
        figures = {}
        if plot:
            fig = qx.viz.make_plot_figure(
                x=amplitude_range,
                y=z_values,
                title="Echoed ZX90 amplitude calibration",
                xlabel="CR amplitude [GHz]",
                ylabel="target <Z>",
                ylim=[-1.1, 1.1],
            )
            fig.add_hline(y=0.0, line_dash="dot", line_color="#64748b")
            figures["amplitude"] = fig
        return Result(
            data={
                "cr_param": cr_param,
                "tomography": [tomography_1, tomography_2, tomography_3],
                "amplitude_scan": {
                    "amplitudes": amplitude_range,
                    "z_values": z_values,
                    "fit": fit_result,
                },
            },
            figure=figures.get("amplitude"),
            figures=figures,
        )

    def calibrate_zx90(
        self,
        control_qubit: str,
        target_qubit: str,
        *,
        amplitude_range: Any | None = None,
        n_repetitions: int = 4,
        n_points: int = 15,
        plot: bool | None = True,
        **_: Any,
    ) -> Any:
        """Fine tune the calibrated echoed ZX90 amplitude with qxsimulator."""
        try:
            (
                np,
                _pd,
                qx,
                _qt,
                Result,
                _StateClassifierGMM,
                _Control,
                QuantumSimulator,
            ) = _simulation_dependencies()
        except ImportError:
            if f"{control_qubit}-{target_qubit}" not in self.cr_params:
                self._lightweight_cr_params(control_qubit, target_qubit)
            return self._result(
                data={
                    "cr_param": dict(self.cr_params[f"{control_qubit}-{target_qubit}"]),
                    "fit": {
                        "argmin": self.cr_params[f"{control_qubit}-{target_qubit}"]["cr_amplitude"]
                    },
                }
            )
        cr_label = f"{control_qubit}-{target_qubit}"
        if cr_label not in self.cr_params:
            self.obtain_cr_params(control_qubit, target_qubit, plot=False)
        param = self.cr_params[cr_label]
        base_amplitude = float(param["cr_amplitude"])
        if amplitude_range is None:
            amplitude_range = np.linspace(base_amplitude * 0.9, base_amplitude * 1.1, n_points)
        else:
            amplitude_range = np.asarray(amplitude_range, dtype=float)
        simulator = QuantumSimulator(self._qx_system(include_decoherence=False))
        original = dict(param)

        ideal_p1 = np.array(
            [np.sin(repeats * np.pi / 4) ** 2 for repeats in range(1, n_repetitions + 1)]
        )

        def repeated_p1(amplitude: float) -> list[float]:
            ratio = float(amplitude) / base_amplitude
            param["cr_amplitude"] = float(amplitude)
            param["cancel_amplitude"] = float(original["cancel_amplitude"]) * ratio
            values = []
            for repeats in range(1, n_repetitions + 1):
                sequence = self.zx90(control_qubit, target_qubit).repeated(repeats)
                result = simulator.mesolve(
                    sequence,
                    initial_state={control_qubit: "0", target_qubit: "0"},
                    n_samples=2,
                )
                populations = result._get_population(result.get_substates(target_qubit)[-1])
                values.append(float(np.real(populations[1])))
            return values

        p1_values = np.array(
            [repeated_p1(float(amplitude)) for amplitude in amplitude_range],
            dtype=float,
        )
        errors = np.mean((p1_values - ideal_p1) ** 2, axis=1)
        fit_degree = min(2, len(amplitude_range) - 1)
        coefficients = np.polyfit(amplitude_range, errors, deg=fit_degree)
        tuned_amplitude = float(amplitude_range[np.argmin(errors)])
        if fit_degree == 2 and coefficients[0] > 0:
            tuned_amplitude = float(-coefficients[1] / (2 * coefficients[0]))
        fit_result = {
            "degree": fit_degree,
            "coefficients": coefficients,
            "argmin": tuned_amplitude,
        }
        if not (
            float(np.min(amplitude_range)) <= tuned_amplitude <= float(np.max(amplitude_range))
        ):
            tuned_amplitude = float(amplitude_range[np.argmin(errors)])
        ratio = tuned_amplitude / base_amplitude
        param["cr_amplitude"] = tuned_amplitude
        param["cancel_amplitude"] = float(original["cancel_amplitude"]) * ratio
        self.rzx90_duration = 2.0 * float(param["duration"]) + 2.0 * self.pi_duration
        self.cx_duration = self.rzx90_duration + self.hpi_duration

        figures = {}
        if plot:
            fig = qx.viz.make_plot_figure(
                x=amplitude_range,
                y=errors,
                title="ZX90 amplitude fine tune",
                xlabel="CR amplitude [GHz]",
                ylabel=f"Repeat-sequence MSE ({n_repetitions} repeats)",
            )
            fig.add_vline(x=tuned_amplitude, line_dash="dot", line_color="#dc2626")
            figures["amplitude"] = fig

        return Result(
            data={
                "cr_param": dict(param),
                "amplitudes": amplitude_range,
                "p1_values": p1_values,
                "ideal_p1_values": ideal_p1,
                "errors": errors,
                "fit": fit_result,
            },
            figure=figures.get("amplitude"),
            figures=figures,
        )

    def measure_cr_dynamics(
        self,
        control_qubit: str,
        target_qubit: str,
        **kwargs: Any,
    ) -> Any:
        return self.obtain_cr_params(control_qubit, target_qubit, **kwargs)

    def measure_cr_crosstalk(self, *args: Any, **kwargs: Any) -> Any:
        return self._result(data={"crosstalk": 0.0})

    def cr_crosstalk_hamiltonian_tomography(self, *args: Any, **kwargs: Any) -> Any:
        return self.measure_cr_crosstalk(*args, **kwargs)

    def cr_hamiltonian_tomography(
        self,
        control_qubit: str,
        target_qubit: str,
        **kwargs: Any,
    ) -> Any:
        return self.obtain_cr_params(control_qubit, target_qubit, **kwargs)

    def update_cr_params(self, control_qubit: str, target_qubit: str, **params: Any) -> Any:
        label = f"{control_qubit}-{target_qubit}"
        current = self.cr_params.setdefault(label, {})
        current.update(params)
        return self._result(data={"cr_param": dict(current)})

    def calibrate_2q(
        self,
        targets: Collection[str] | str | None = None,
        **kwargs: Any,
    ) -> Any:
        results = {}
        for control, target in self.get_cr_pairs(targets):
            results[f"{control}-{target}"] = self.obtain_cr_params(control, target, **kwargs)
        return self._result(data=results)

    def _lightweight_cr_params(self, control_qubit: str, target_qubit: str) -> Any:
        control_index = self.qubit_labels.index(control_qubit)
        target_index = self.qubit_labels.index(target_qubit)
        frequency_diff = (
            self.qubit_frequencies[control_index] - self.qubit_frequencies[target_index]
        )
        duration = 160.0
        param = {
            "control": control_qubit,
            "target": target_qubit,
            "duration": duration,
            "ramptime": 16.0,
            "cr_amplitude": 0.25 * abs(frequency_diff or 1.0),
            "cr_phase": 0.0,
            "cancel_amplitude": 0.01,
            "cancel_phase": 0.0,
            "cr_amplitude_max": 0.75 * abs(frequency_diff or 1.0),
        }
        label = f"{control_qubit}-{target_qubit}"
        self.cr_params[label] = param
        self.rzx90_duration = 2.0 * duration + 2.0 * self.pi_duration
        self.cx_duration = self.rzx90_duration + self.hpi_duration
        return self._result(data={"cr_param": param})
