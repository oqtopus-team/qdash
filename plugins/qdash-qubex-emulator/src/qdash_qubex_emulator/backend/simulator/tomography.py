"""Sequence repetition, tomography, and readout-classifier emulation for ``QubexEmulatorExperiment``."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from types import SimpleNamespace
from typing import Any

from .qxsim import _simulation_dependencies
from .results import _EmulatedSweepResult, _EmulatedSweepTargetData


class _TomographyMixin:
    """Sequence repetition, tomography, and readout-classifier emulation."""

    def repeat_sequence(
        self,
        sequence: Any,
        *,
        repetitions: int = 20,
        initial_state: Mapping[str, str] | None = None,
        initial_states: Mapping[str, str] | None = None,
        n_shots: int | None = None,
        shot_interval: float | None = None,
        plot: bool | None = True,
        _simulator: Any | None = None,
        **kwargs: Any,
    ) -> Any:
        """Repeat a pulse or pulse schedule and return a QUBEX-style result."""
        import numpy as np

        if plot is None:
            plot = True
        initial = dict(initial_states or initial_state or {})
        if isinstance(sequence, Mapping) and not sequence:
            raise ValueError(
                "repeat_sequence received an empty pulse mapping. "
                "Run calibrate_hpi_pulse(...) or pass a mapping like {Q0: pulse}."
            )
        target_labels = self._repeat_sequence_targets(sequence)
        use_simulator = kwargs.pop("use_simulator", _simulator is not None)
        if not use_simulator and kwargs.get("simulate") is not True:
            result = self._repeat_sequence_fast_result(
                sequence,
                target_labels=target_labels,
                repetitions=repetitions,
                initial_state=initial,
                shots=n_shots,
            )
            if plot:
                result.plot(normalize=True)
            return result

        def repeated_sequence(repetition_count: int) -> Any:
            import qubex as qx

            if isinstance(sequence, Mapping):
                with qx.PulseSchedule(list(sequence)) as schedule:
                    for target, pulse in sequence.items():
                        schedule.add(target, pulse.repeated(int(repetition_count)))
                return schedule
            if hasattr(sequence, "repeated"):
                return sequence.repeated(int(repetition_count))
            raise TypeError("Invalid sequence.")

        result = self.sweep_parameter(
            sequence=repeated_sequence,
            sweep_range=np.arange(repetitions + 1),
            targets=target_labels,
            initial_state=initial,
            n_shots=n_shots,
            shot_interval=shot_interval,
            plot=False,
            xlabel="Number of repetitions",
            use_simulator=use_simulator,
            **kwargs,
        )
        for value in result.data.values():
            value.title = "Repeat sequence"
            value.ylabel = "Normalized signal"
        if plot:
            result.plot(normalize=True)
        return result

    def _repeat_sequence_fast_result(
        self,
        sequence: Any,
        *,
        target_labels: Collection[str],
        repetitions: int,
        initial_state: Mapping[str, str],
        shots: int | None = None,
    ) -> _EmulatedSweepResult:
        import numpy as np

        values = np.arange(repetitions + 1)
        data = {}
        sigma = self._shot_sigma(shots)
        for target in target_labels:
            angle = self._repeat_sequence_rotation_angle(sequence, target)
            # A calibrated pulse is never exact: a fixed per-qubit rotation error of up to
            # one percent makes the pattern drift over many repetitions, and the qubit
            # dephases a little during each pulse.
            rng = self._noise_rng("repeat", target, repetitions)
            rotation_error = 0.01 * float(rng.uniform(-1.0, 1.0))
            pulse = sequence.get(target) if isinstance(sequence, Mapping) else sequence
            pulse_duration = float(getattr(pulse, "duration", self.hpi_duration) or 0.0)
            index = self.qubit_labels.index(self._ge_label(target))
            t2_ns = float(self._qubit_lifetime(index)[1]) * 1000.0
            envelope = np.exp(-values * pulse_duration / max(t2_ns, 1.0))
            sign = -1.0 if str(initial_state.get(target, "0")) in {"1", "e"} else 1.0
            normalized = sign * np.cos(values * angle * (1.0 + rotation_error)) * envelope
            normalized = normalized + sigma * rng.normal(size=normalized.shape)
            response = 0.5 + 0.5j * normalized
            data[target] = _EmulatedSweepTargetData(
                target,
                values,
                response,
                title="Repeat sequence",
                xlabel="Number of repetitions",
                ylabel="Normalized signal",
            )
        return _EmulatedSweepResult(data=data, sweep_values=values, results=[])

    def _repeat_sequence_rotation_angle(self, sequence: Any, target: str) -> float:
        import numpy as np

        pulse = sequence.get(target) if isinstance(sequence, Mapping) else sequence
        amplitude = getattr(pulse, "amplitude", None)
        if amplitude is not None:
            try:
                return float(abs(amplitude)) * np.pi
            except (TypeError, ValueError):
                pass
        return 0.5 * np.pi

    def pulse_tomography(
        self,
        sequence: Any,
        *,
        initial_state: Mapping[str, str] | None = None,
        n_samples: int | None = None,
        plot: bool | None = True,
        **_: Any,
    ) -> Any:
        """Run simulated pulse tomography with the QUBEX experiment API shape."""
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
            return self._lightweight_pulse_tomography(sequence, initial_state=initial_state)
        initial = dict.fromkeys(self.qubit_labels, "0")
        if initial_state:
            initial.update(initial_state)
        result = QuantumSimulator(self._qx_system()).mesolve(
            self._annotate_schedule_metadata(sequence),
            initial_state=initial,
            n_samples=n_samples or 100,
        )
        data = {
            target: result.get_bloch_vectors(target)
            for target in self._tomography_targets(sequence)
        }
        figures = {}
        if plot:
            for target, vectors in data.items():
                fig = qx.viz.make_figure()
                for axis, values in zip(("X", "Y", "Z"), np.asarray(vectors).T, strict=True):
                    fig.add_scatter(x=result.times, y=values, mode="lines", name=axis)
                fig.update_layout(
                    title=f"State evolution : {target}",
                    xaxis_title="Time [ns]",
                    yaxis_title="Bloch vector",
                    yaxis_range=[-1.1, 1.1],
                )
                figures[target] = fig
        return Result(data=data, figures=figures, figure=next(iter(figures.values()), None))

    def measure_state_distribution(
        self,
        targets: Collection[str] | str | None = None,
        *,
        n_states: int = 2,
        n_shots: int = 10_000,
        **_: Any,
    ) -> Any:
        """Generate synthetic IQ distributions for classifier calibration."""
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
            return self._lightweight_state_distribution(targets, n_states=n_states, n_shots=n_shots)
        rng = np.random.default_rng(7)
        centers = {0: 0.10 + 0.02j, 1: 0.86 + 0.34j, 2: 1.14 - 0.20j}
        sigma = 0.16
        target_labels = self._target_labels(targets)
        distributions = []
        for state in range(n_states):
            shot_map = {}
            for target in target_labels:
                sampled_states = np.full(n_shots, state)
                noise = sigma * (rng.normal(size=n_shots) + 1j * rng.normal(size=n_shots))
                shot_map[target] = np.array([centers[int(s)] for s in sampled_states]) + noise
            distributions.append(shot_map)
        return Result(data={"distributions": distributions})

    def build_classifier(
        self,
        targets: Collection[str] | str | None = None,
        *,
        n_states: int = 2,
        n_shots: int = 10_000,
        plot: bool | None = True,
        **_: Any,
    ) -> Any:
        """Build synthetic state classifiers with the QUBEX experiment API shape."""
        try:
            (
                np,
                _pd,
                qx,
                _qt,
                Result,
                StateClassifierGMM,
                _Control,
                _QuantumSimulator,
            ) = _simulation_dependencies()
        except ImportError:
            distributions = self._lightweight_state_distribution(
                targets,
                n_states=n_states,
                n_shots=n_shots,
            )["distributions"]
            classifiers = {
                target: SimpleNamespace(
                    target=target,
                    n_states=n_states,
                    classify=lambda values, _target=target: [0 for _ in values],
                    plot=lambda *args, **kwargs: None,
                )
                for target in self._target_labels(targets)
            }
            self.classifiers.update(classifiers)
            return self._result(
                data={
                    "classifiers": classifiers,
                    "distributions": distributions,
                    "fidelities": dict.fromkeys(self._target_labels(targets), 1.0),
                }
            )
        target_labels = self._target_labels(targets)
        distributions = self.measure_state_distribution(
            target_labels,
            n_states=n_states,
            n_shots=n_shots,
        )["distributions"]
        data = {
            target: {state: distributions[state][target] for state in range(n_states)}
            for target in target_labels
        }
        classifiers = {
            target: StateClassifierGMM.fit(data[target], phase=0.0) for target in target_labels
        }
        classified = {}
        fidelities = {}
        figures = {}
        for target in target_labels:
            classified[target] = []
            for state in range(n_states):
                predicted = classifiers[target].predict(data[target][state])
                counts = np.bincount(predicted, minlength=classifiers[target].n_states)
                classified[target].append(
                    {label: int(counts[label]) for label in range(len(counts))}
                )
                if plot:
                    fig = qx.viz.make_classification_figure(
                        target=target,
                        data=data[target][state],
                        labels=predicted,
                        centers=classifiers[target].centers,
                        stddevs=classifiers[target].stddevs,
                    )
                    fig.update_layout(title=f"{target} prepared as |{state}>")
                    figures[f"{target}:{state}"] = fig
            fidelities[target] = [
                classified[target][state][state] / sum(classified[target][state].values())
                for state in range(n_states)
            ]
            self.classifiers[target] = classifiers[target]
            self.readout_assignment_errors[target] = 1.0 - float(np.mean(fidelities[target]))
        return Result(
            data={
                "data": data,
                "classifiers": classifiers,
                "classified": classified,
                "readout_fidelities": fidelities,
                "average_readout_fidelity": {
                    target: float(np.mean(fidelities[target])) for target in target_labels
                },
            },
            figures=figures,
        )

    def state_tomography(self, sequence: Any, **kwargs: Any) -> Any:
        return self.pulse_tomography(sequence, **kwargs)

    def state_evolution_tomography(self, sequence: Any, **kwargs: Any) -> Any:
        return self.pulse_tomography(sequence, **kwargs)

    def measure_population(self, sequence: Any, **kwargs: Any) -> Any:
        tomography = self.pulse_tomography(sequence, plot=False, **kwargs)
        data = {}
        for target, vectors in tomography["data"].items():
            data[target] = (1.0 - vectors[-1][2]) / 2.0
        return self._result(data=data)

    def measure_population_dynamics(self, sequence: Any, **kwargs: Any) -> Any:
        return self.pulse_tomography(sequence, **kwargs)

    def measure_readout_snr(
        self,
        targets: Collection[str] | str | None = None,
        **_: Any,
    ) -> Any:
        return self._result(data=dict.fromkeys(self._target_labels(targets), 8.0))

    def sweep_readout_amplitude(self, *args: Any, **kwargs: Any) -> Any:
        return self._sweep_stub("readout_amplitude", *args, **kwargs)

    def sweep_readout_duration(self, *args: Any, **kwargs: Any) -> Any:
        return self._sweep_stub("readout_duration", *args, **kwargs)

    def _lightweight_pulse_tomography(
        self,
        sequence: Any,
        *,
        initial_state: Mapping[str, str] | None = None,
    ) -> Any:
        import numpy as np

        labels = self._tomography_targets(sequence)
        initial = dict(initial_state or {})
        times = np.linspace(0.0, 1.0, 51)
        data = {}
        for label in labels:
            sign = -1.0 if initial.get(label, "0") == "1" else 1.0
            data[label] = np.column_stack(
                [
                    np.zeros_like(times),
                    np.sin(np.pi * times),
                    sign * np.cos(np.pi * times),
                ]
            )
        return self._result(data=data)

    def _lightweight_state_distribution(
        self,
        targets: Collection[str] | str | None,
        *,
        n_states: int,
        n_shots: int,
    ) -> Any:
        import numpy as np

        rng = np.random.default_rng(7)
        centers = [complex(index, 0.25 * index) for index in range(n_states)]
        distributions = []
        for state in range(n_states):
            shot_map = {}
            for target in self._target_labels(targets):
                noise = 0.05 * (rng.normal(size=n_shots) + 1j * rng.normal(size=n_shots))
                shot_map[target] = np.full(n_shots, centers[state], dtype=complex) + noise
            distributions.append(shot_map)
        return self._result(data={"distributions": distributions})

    def _tomography_targets(self, sequence: Any) -> list[str]:
        labels = getattr(sequence, "labels", self.qubit_labels)
        targets = []
        for label in labels:
            target = label.split("-", 1)[-1] if "-" in label else label
            if target in self.qubit_labels and target not in targets:
                targets.append(target)
        return targets or list(self.qubit_labels)
