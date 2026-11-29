"""Cross-resonance, ZX90/CNOT, and Bell-state emulation for ``FakeExperiment``."""

# mypy: ignore-errors
# ruff: noqa

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

from .qxsim import _simulation_dependencies, materialize_pulse_schedule_for_simulation


class _TwoQubitMixin:
    """Cross-resonance, ZX90/CNOT, and Bell-state emulation."""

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

    def _resolve_zx90_x180(
        self,
        control_qubit: str,
        x180: Any | Mapping[str, Any] | None,
    ) -> Any:
        """Resolve an explicit X180 waveform before falling back to stored calibration."""
        if isinstance(x180, Mapping):
            return x180[control_qubit]
        if x180 is not None:
            return x180
        pi_pulse = self.drag_pi_pulses.get(control_qubit)
        if pi_pulse is None:
            self.calibrate_drag_pi_pulse([control_qubit], plot=False)
            pi_pulse = self.drag_pi_pulses[control_qubit]
        return pi_pulse

    def zx90(
        self,
        control_qubit: str,
        target_qubit: str,
        *,
        cr_duration: float | None = None,
        cr_ramptime: float | None = None,
        cr_amplitude: float | None = None,
        cr_phase: float | None = None,
        cr_beta: float | None = None,
        cancel_amplitude: float | None = None,
        cancel_phase: float | None = None,
        cancel_beta: float | None = None,
        rotary_amplitude: float | None = None,
        echo: bool | None = None,
        x180: Any | Mapping[str, Any] | None = None,
        x180_margin: float | None = None,
    ) -> Any:
        """Build an echoed ZX90 schedule from explicit or stored calibration values."""
        del x180_margin
        cr_label = f"{control_qubit}-{target_qubit}"
        if cr_label not in self.cr_params:
            self.obtain_cr_params(control_qubit, target_qubit, plot=False)
        param = dict(self.cr_params[cr_label])
        overrides = {
            "duration": cr_duration,
            "ramptime": cr_ramptime,
            "cr_amplitude": cr_amplitude,
            "cr_phase": cr_phase,
            "cr_beta": cr_beta,
            "cancel_amplitude": cancel_amplitude,
            "cancel_phase": cancel_phase,
            "cancel_beta": cancel_beta,
            "rotary_amplitude": rotary_amplitude,
        }
        param.update({name: value for name, value in overrides.items() if value is not None})
        try:
            (
                np,
                _pd,
                qx,
                _qt,
                _Result,
                _StateClassifierGMM,
                _Control,
                _QuantumSimulator,
            ) = _simulation_dependencies()
        except ImportError:
            return self._lightweight_zx90(control_qubit, target_qubit, parameters=param)
        control_index = self.qubit_labels.index(control_qubit)
        target_index = self.qubit_labels.index(target_qubit)
        frequency_diff = (
            self.qubit_frequencies[control_index] - self.qubit_frequencies[target_index]
        )
        pi_pulse = self._resolve_zx90_x180(control_qubit, x180)
        effective_cr_beta = param.get("cr_beta", -1 / (2 * np.pi * frequency_diff))
        effective_cancel_beta = param.get(
            "cancel_beta", -1 / (2 * np.pi * self.qubit_anharmonicities[target_index])
        )
        cancel_pulse = param["cancel_amplitude"] * np.exp(1j * param["cancel_phase"])
        cancel_pulse += param.get("rotary_amplitude", 0.0)
        cr_waveform = qx.pulse.FlatTop(
            duration=param["duration"],
            amplitude=2 * np.pi * param["cr_amplitude"],
            tau=param["ramptime"],
            phase=param["cr_phase"] + 0.25 * np.pi,
            beta=effective_cr_beta,
        )
        cancel_waveform = qx.pulse.FlatTop(
            duration=param["duration"],
            amplitude=2 * np.pi * abs(cancel_pulse),
            tau=param["ramptime"],
            phase=float(np.angle(cancel_pulse)),
            beta=effective_cancel_beta,
        )
        channels = [
            qx.PulseChannel(
                label=control_qubit,
                frequency=self.qubit_frequencies[control_index],
                target=control_qubit,
            ),
            qx.PulseChannel(
                label=f"{control_qubit}-{target_qubit}",
                frequency=self.qubit_frequencies[target_index],
                target=control_qubit,
            ),
            qx.PulseChannel(
                label=target_qubit,
                frequency=self.qubit_frequencies[target_index],
                target=target_qubit,
            ),
        ]
        with qx.PulseSchedule(channels) as cr:
            cr.add(f"{control_qubit}-{target_qubit}", cr_waveform)
            cr.add(target_qubit, cancel_waveform)
        if echo is False:
            return cr
        with qx.PulseSchedule(channels) as ecr:
            ecr.call(cr)
            ecr.barrier()
            ecr.add(control_qubit, pi_pulse)
            ecr.barrier()
            ecr.call(cr.scaled(-1))
            ecr.barrier()
            ecr.add(control_qubit, pi_pulse)
        return ecr

    def cx(self, control_qubit: str, target_qubit: str) -> Any:
        _np, _pd, qx, _qt, _Result, _StateClassifierGMM, _Control, _QuantumSimulator = (
            _simulation_dependencies()
        )
        zx90 = self.zx90(control_qubit, target_qubit)
        with qx.PulseSchedule(list(zx90.labels)) as schedule:
            schedule.call(zx90)
            schedule.add(control_qubit, qx.pulse.VirtualZ(-0.5 * _np.pi))
            schedule.add(target_qubit, self.x90(target_qubit).scaled(-1))
        return schedule

    def rzx(
        self,
        control_qubit: str,
        target_qubit: str,
        angle: float = 1.5707963267948966,
        **_: Any,
    ) -> Any:
        """Build a fake RZX schedule by scaling the calibrated ZX90 pulse."""
        return self.zx90(control_qubit, target_qubit).scaled(float(angle) / 1.5707963267948966)

    def rzx_gate_property(
        self,
        control_qubit: str,
        target_qubit: str,
        angle: float = 1.5707963267948966,
        **_: Any,
    ) -> dict[str, Any]:
        duration = self.rzx90_duration
        if duration is None:
            if f"{control_qubit}-{target_qubit}" not in self.cr_params:
                self.obtain_cr_params(control_qubit, target_qubit, plot=False)
            duration = self.rzx90_duration
        return {
            "gate": "rzx",
            "control": control_qubit,
            "target": target_qubit,
            "angle": float(angle),
            "duration": duration,
        }

    def cnot(
        self,
        control_qubit: str,
        target_qubit: str,
        *,
        zx90: Any | None = None,
        **_: Any,
    ) -> Any:
        """QUBEX pulse-service alias for ``cx`` with optional ZX90 injection."""
        if zx90 is None:
            return self.cx(control_qubit, target_qubit)
        _np, _pd, qx, _qt, _Result, _StateClassifierGMM, _Control, _QuantumSimulator = (
            _simulation_dependencies()
        )
        with qx.PulseSchedule(list(zx90.labels)) as schedule:
            schedule.call(zx90)
            schedule.add(control_qubit, qx.pulse.VirtualZ(-0.5 * _np.pi))
            schedule.add(target_qubit, self.x90(target_qubit).scaled(-1))
        return schedule

    def cz(self, control_qubit: str, target_qubit: str, **_: Any) -> Any:
        """Build a CZ-equivalent schedule from H-CX-H on the target."""
        _np, _pd, qx, _qt, _Result, _StateClassifierGMM, _Control, _QuantumSimulator = (
            _simulation_dependencies()
        )
        with qx.PulseSchedule([control_qubit, target_qubit]) as schedule:
            schedule.add(target_qubit, self.hadamard(target_qubit))
            schedule.call(self.cx(control_qubit, target_qubit))
            schedule.add(target_qubit, self.hadamard(target_qubit))
        return schedule

    def measure_bell_state(
        self,
        control_qubit: str,
        target_qubit: str,
        *,
        control_basis: str | None = None,
        target_basis: str | None = None,
        zx90: Any | None = None,
        plot: bool | None = True,
        **_: Any,
    ) -> Any:
        """Measure a simulated Bell state in the requested Pauli basis."""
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
            return self._lightweight_bell_state(
                control_basis=control_basis, target_basis=target_basis
            )
        control_basis = control_basis or "Z"
        target_basis = target_basis or "Z"
        schedule = self._bell_measurement_schedule(
            control_qubit,
            target_qubit,
            control_basis=control_basis,
            target_basis=target_basis,
            zx90=zx90,
        )
        result = QuantumSimulator(self._qx_system()).mesolve(
            self._annotate_schedule_metadata(schedule),
            initial_state={control_qubit: "0", target_qubit: "0"},
            n_samples=2,
        )
        probabilities = self._computational_probabilities(result)
        raw = np.array([probabilities[label] for label in ("00", "01", "10", "11")])
        figure = None
        if plot:
            figure = qx.viz.make_figure()
            labels = ["|00>", "|01>", "|10>", "|11>"]
            figure.add_bar(x=labels, y=raw, name="Raw")
            figure.add_bar(x=labels, y=raw, name="Mitigated")
            figure.update_layout(
                title=f"Bell state measurement: {control_qubit}-{target_qubit}",
                xaxis_title=f"State ({control_basis}{target_basis} basis)",
                yaxis_title="Probability",
                barmode="group",
                yaxis_range=[0, 1],
            )
        return Result(
            data={
                "raw": raw,
                "mitigated": raw.copy(),
                "probabilities": probabilities,
                "basis": f"{control_basis}{target_basis}",
            },
            figure=figure,
        )

    def bell_state_tomography(
        self,
        control_qubit: str,
        target_qubit: str,
        *,
        readout_mitigation: bool | None = True,
        zx90: Any | None = None,
        plot: bool | None = True,
        mle_fit: bool | None = False,
        **_: Any,
    ) -> Any:
        """Perform lightweight Bell-state tomography from simulated basis probabilities."""
        try:
            (
                np,
                _pd,
                qx,
                _qt,
                Result,
                _StateClassifierGMM,
                _Control,
                _QuantumSimulator,
            ) = _simulation_dependencies()
        except ImportError:
            import numpy as np

            rho = np.array(
                [
                    [0.5, 0.0, 0.0, 0.5],
                    [0.0, 0.0, 0.0, 0.0],
                    [0.0, 0.0, 0.0, 0.0],
                    [0.5, 0.0, 0.0, 0.5],
                ],
                dtype=complex,
            )
            return self._result(
                data={
                    "density_matrix": rho,
                    "fidelity": 1.0,
                    "mle_fit": bool(mle_fit),
                }
            )
        probabilities = {}
        for control_basis in ("X", "Y", "Z"):
            for target_basis in ("X", "Y", "Z"):
                result = self.measure_bell_state(
                    control_qubit,
                    target_qubit,
                    control_basis=control_basis,
                    target_basis=target_basis,
                    zx90=zx90,
                    plot=False,
                )
                probabilities[f"{control_basis}{target_basis}"] = (
                    result["mitigated"] if readout_mitigation else result["raw"]
                )

        paulis = {
            "I": np.array([[1, 0], [0, 1]], dtype=complex),
            "X": np.array([[0, 1], [1, 0]], dtype=complex),
            "Y": np.array([[0, -1j], [1j, 0]], dtype=complex),
            "Z": np.array([[1, 0], [0, -1]], dtype=complex),
        }
        expected_values = {}
        rho = np.zeros((4, 4), dtype=complex)
        for control_basis, control_pauli in paulis.items():
            for target_basis, target_pauli in paulis.items():
                basis = f"{control_basis}{target_basis}"
                if basis == "II":
                    p = probabilities["ZZ"]
                    expectation = p[0] + p[1] + p[2] + p[3]
                elif control_basis == "I":
                    p = probabilities[f"Z{target_basis}"]
                    expectation = p[0] - p[1] + p[2] - p[3]
                elif target_basis == "I":
                    p = probabilities[f"{control_basis}Z"]
                    expectation = p[0] + p[1] - p[2] - p[3]
                else:
                    p = probabilities[basis]
                    expectation = p[0] - p[1] - p[2] + p[3]
                expected_values[basis] = float(np.real(expectation))
                rho += expectation * np.kron(control_pauli, target_pauli)
        rho = rho / 4
        bell = np.array([1, 0, 0, 1], dtype=complex) / np.sqrt(2)
        fidelity = float(np.real(np.conj(bell) @ rho @ bell))
        figure = None
        if plot:
            figure = qx.viz.make_figure()
            figure.add_heatmap(
                z=np.real(rho),
                x=["00", "01", "10", "11"],
                y=["00", "01", "10", "11"],
                colorscale="RdBu",
                zmid=0,
            )
            figure.update_layout(
                title=f"Bell state tomography: {control_qubit}-{target_qubit} (F={fidelity:.4f})",
                width=600,
                height=420,
            )
        return Result(
            data={
                "probabilities": probabilities,
                "expected_values": expected_values,
                "density_matrix": rho,
                "fidelity": fidelity,
                "mle_fit": bool(mle_fit),
            },
            figure=figure,
        )

    def zx90_gate_fidelity(
        self,
        control_qubit: str,
        target_qubit: str,
        *,
        zx90: Any | None = None,
        include_decoherence: bool = False,
        **_: Any,
    ) -> Any:
        """Compute qxsimulator average gate fidelity for the calibrated ZX90 pulse."""
        np, _pd, _qx, qt, Result, _StateClassifierGMM, _Control, QuantumSimulator = (
            _simulation_dependencies()
        )
        target_unitary = qt.Qobj(
            [
                [1, -1j, 0, 0],
                [-1j, 1, 0, 0],
                [0, 0, 1, 1j],
                [0, 0, 1j, 1],
            ]
        ) / np.sqrt(2)
        target_unitary.dims = [[2, 2], [2, 2]]
        fidelity = QuantumSimulator(
            self._qx_system(include_decoherence=include_decoherence)
        ).gate_fidelity(
            controls=self._annotate_schedule_metadata(
                zx90 or self.zx90(control_qubit, target_qubit)
            ),
            target_unitary=target_unitary,
        )
        self.two_qubit_fidelity = float(fidelity)
        return Result(
            data={
                "gate": "zx90",
                "control": control_qubit,
                "target": target_qubit,
                "fidelity": float(fidelity),
                "include_decoherence": include_decoherence,
            }
        )

    def cx_gate_fidelity(
        self,
        control_qubit: str,
        target_qubit: str,
        *,
        include_decoherence: bool = False,
        **_: Any,
    ) -> Any:
        """Compute qxsimulator average gate fidelity for the synthesized Qiskit CX."""
        _np, _pd, _qx, qt, Result, _StateClassifierGMM, _Control, QuantumSimulator = (
            _simulation_dependencies()
        )
        fidelity = QuantumSimulator(
            self._qx_system(include_decoherence=include_decoherence)
        ).gate_fidelity(
            controls=materialize_pulse_schedule_for_simulation(
                self._annotate_schedule_metadata(self.cx(control_qubit, target_qubit))
            ),
            target_unitary=self._cx_target_unitary(qt),
        )
        return Result(
            data={
                "gate": "cx",
                "control": control_qubit,
                "target": target_qubit,
                "fidelity": float(fidelity),
                "include_decoherence": include_decoherence,
            }
        )

    def calibrate_cx_frame(
        self,
        control_qubit: str,
        target_qubit: str,
        *,
        phase_grid: Any | None = None,
        include_decoherence: bool = False,
        **_: Any,
    ) -> Any:
        """Estimate local-Z frame dressing required by the synthesized CX pulse."""
        np, _pd, _qx, qt, Result, _StateClassifierGMM, _Control, QuantumSimulator = (
            _simulation_dependencies()
        )
        if phase_grid is None:
            phase_grid = np.linspace(-np.pi, np.pi, 25)
        else:
            phase_grid = np.asarray(phase_grid, dtype=float)

        simulator = QuantumSimulator(self._qx_system(include_decoherence=include_decoherence))
        superop = simulator.propagator(
            materialize_pulse_schedule_for_simulation(
                self._annotate_schedule_metadata(self.cx(control_qubit, target_qubit))
            )
        )
        superop = simulator.system.truncate_superoperator(superop)
        cx_unitary = self._cx_target_unitary(qt)
        base_fidelity = float(qt.average_gate_fidelity(superop, cx_unitary))

        best_fidelity = base_fidelity
        best_control_phase = 0.0
        best_target_phase = 0.0
        for control_phase in phase_grid:
            for target_phase in phase_grid:
                dressed = self._dressed_cx_target_unitary(
                    qt,
                    np,
                    float(control_phase),
                    float(target_phase),
                )
                fidelity = float(qt.average_gate_fidelity(superop, dressed))
                if fidelity > best_fidelity:
                    best_fidelity = fidelity
                    best_control_phase = float(control_phase)
                    best_target_phase = float(target_phase)

        frame_param = {
            "control": control_qubit,
            "target": target_qubit,
            "base_fidelity": base_fidelity,
            "dressed_fidelity": best_fidelity,
            "post_control_z": best_control_phase,
            "post_target_z": best_target_phase,
            "include_decoherence": include_decoherence,
        }
        self.cx_frame_params[f"{control_qubit}-{target_qubit}"] = frame_param
        return Result(data=frame_param)

    def optimize_zx90(self, control_qubit: str, target_qubit: str, **kwargs: Any) -> Any:
        return self.calibrate_zx90(control_qubit, target_qubit, **kwargs)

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

    def _lightweight_zx90(
        self,
        control_qubit: str,
        target_qubit: str,
        *,
        parameters: Mapping[str, Any] | None = None,
    ) -> Any:
        import qubex as qx

        label = f"{control_qubit}-{target_qubit}"
        if label not in self.cr_params:
            self._lightweight_cr_params(control_qubit, target_qubit)
        param = dict(parameters or self.cr_params[label])
        with qx.PulseSchedule([control_qubit, label, target_qubit]) as schedule:
            schedule.add(
                label,
                qx.pulse.FlatTop(
                    duration=param["duration"],
                    amplitude=param["cr_amplitude"],
                    tau=param["ramptime"],
                    phase=param["cr_phase"],
                ),
            )
            schedule.add(
                target_qubit,
                qx.pulse.FlatTop(
                    duration=param["duration"],
                    amplitude=param["cancel_amplitude"],
                    tau=param["ramptime"],
                    phase=param["cancel_phase"],
                ),
            )
        return schedule

    def _lightweight_bell_state(
        self,
        *,
        control_basis: str | None,
        target_basis: str | None,
    ) -> Any:
        import numpy as np

        raw = np.array([0.5, 0.0, 0.0, 0.5], dtype=float)
        return self._result(
            data={
                "raw": raw,
                "mitigated": raw.copy(),
                "probabilities": {
                    "00": 0.5,
                    "01": 0.0,
                    "10": 0.0,
                    "11": 0.5,
                },
                "basis": f"{control_basis or 'Z'}{target_basis or 'Z'}",
            }
        )

    def _bell_measurement_schedule(
        self,
        control_qubit: str,
        target_qubit: str,
        *,
        control_basis: str,
        target_basis: str,
        zx90: Any | None = None,
    ) -> Any:
        _np, _pd, qx, _qt, _Result, _StateClassifierGMM, _Control, _QuantumSimulator = (
            _simulation_dependencies()
        )
        cnot = self.cnot(control_qubit, target_qubit, zx90=zx90)
        with qx.PulseSchedule(list(cnot.labels)) as schedule:
            schedule.add(control_qubit, self.y90(control_qubit))
            schedule.call(cnot)
            if control_basis == "X":
                schedule.add(control_qubit, self.y90m(control_qubit))
            elif control_basis == "Y":
                schedule.add(control_qubit, self.x90(control_qubit))
            elif control_basis != "Z":
                raise ValueError(f"Unsupported control_basis: {control_basis!r}")
            if target_basis == "X":
                schedule.add(target_qubit, self.y90m(target_qubit))
            elif target_basis == "Y":
                schedule.add(target_qubit, self.x90(target_qubit))
            elif target_basis != "Z":
                raise ValueError(f"Unsupported target_basis: {target_basis!r}")
        return schedule

    @staticmethod
    def _cx_target_unitary(qt: Any) -> Any:
        target_unitary = qt.Qobj(
            [
                [1, 0, 0, 0],
                [0, 1, 0, 0],
                [0, 0, 0, 1],
                [0, 0, 1, 0],
            ]
        )
        target_unitary.dims = [[2, 2], [2, 2]]
        return target_unitary

    @classmethod
    def _dressed_cx_target_unitary(
        cls,
        qt: Any,
        np: Any,
        control_phase: float,
        target_phase: float,
    ) -> Any:
        def rz(theta: float) -> Any:
            return np.diag(
                [
                    np.exp(-0.5j * theta),
                    np.exp(0.5j * theta),
                ]
            )

        dressed = np.kron(rz(control_phase), rz(target_phase)) @ np.asarray(
            cls._cx_target_unitary(qt).full()
        )
        target_unitary = qt.Qobj(dressed)
        target_unitary.dims = [[2, 2], [2, 2]]
        return target_unitary

    @staticmethod
    def _computational_probabilities(result: Any) -> dict[str, float]:
        import numpy as np

        populations = np.real(result.final_state.diag())
        return {
            label: float(populations[result.system.basis_labels.index(label)])
            for label in ("00", "01", "10", "11")
        }
