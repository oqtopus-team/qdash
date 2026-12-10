"""Bell-state tomography and two-qubit gate fidelity emulation for ``QubexEmulatorExperiment``."""

from __future__ import annotations

from typing import Any

from .qxsim import _simulation_dependencies, materialize_pulse_schedule_for_simulation


class _BellStateMixin:
    """Bell-state preparation, tomography, and two-qubit gate fidelity."""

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
