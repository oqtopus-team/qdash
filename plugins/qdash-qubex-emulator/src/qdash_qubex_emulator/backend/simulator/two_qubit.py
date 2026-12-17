"""ZX90, CNOT, and CZ gate emulation for ``QubexEmulatorExperiment``.

Cross-resonance calibration lives in ``cross_resonance`` and Bell-state and gate-fidelity
experiments in ``bell_state``; ``_TwoQubitMixin`` combines them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .bell_state import _BellStateMixin
from .cross_resonance import _CrossResonanceMixin
from .qxsim import _simulation_dependencies, materialize_pulse_schedule_for_simulation


class _TwoQubitMixin(_CrossResonanceMixin, _BellStateMixin):
    """Cross-resonance, ZX90/CNOT, and Bell-state emulation."""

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
        """Build an emulated RZX schedule by scaling the calibrated ZX90 pulse."""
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
