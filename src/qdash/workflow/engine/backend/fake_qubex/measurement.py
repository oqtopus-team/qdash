"""Measurement, sweep, readout, and tomography emulation for ``FakeExperiment``."""

# mypy: ignore-errors
# ruff: noqa

from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from types import SimpleNamespace
from typing import Any

from .qxsim import _simulation_dependencies, materialize_pulse_schedule_for_simulation
from .results import (
    _FakeMeasureResult,
    _FakeSweepResult,
    _FakeSweepTargetData,
    _FakeTargetMeasurement,
)


class _MeasurementMixin:
    """Measurement, sweep, readout, and tomography emulation."""

    def build_measurement_schedule(
        self,
        schedule: Any | None = None,
        *,
        targets: Collection[str] | str | None = None,
        **_: Any,
    ) -> Any:
        """Build a pulse schedule with readout pulses appended."""
        _np, _pd, qx, _qt, _Result, _StateClassifierGMM, _Control, _QuantumSimulator = (
            _simulation_dependencies()
        )
        labels = self._target_labels(targets)
        channels = list(labels) + [self.resolve_read_label(label) for label in labels]
        with qx.PulseSchedule(channels) as measurement_schedule:
            if schedule is not None:
                measurement_schedule.call(schedule)
            measurement_schedule.barrier()
            for label in labels:
                measurement_schedule.add(self.resolve_read_label(label), self.readout(label))
        return measurement_schedule

    async def run_measurement(self, *args: Any, **kwargs: Any) -> Any:
        return self.execute(*args, **kwargs)

    async def run_sweep_measurement(
        self,
        schedule: Any,
        sweep_values: Collection[Any],
        **kwargs: Any,
    ) -> Any:
        return self.sweep_parameter(schedule, values=sweep_values, **kwargs)

    async def run_ndsweep_measurement(
        self,
        schedule: Any,
        sweep_points: Mapping[str, Collection[Any]],
        sweep_axes: tuple[str, ...] | list[str] | None = None,
        **kwargs: Any,
    ) -> Any:
        del schedule
        return self._fake_ndsweep_result(
            sweep_points,
            sweep_axes,
            targets=kwargs.get("targets"),
        )

    def check_noise(self, *args: Any, **kwargs: Any) -> Any:
        return self._result(data={"noise": 0.0})

    def execute(
        self,
        schedule: Any | None = None,
        *,
        targets: Collection[str] | str | None = None,
        n_shots: int | None = None,
        shots: int | None = None,
        **kwargs: Any,
    ) -> Any:
        """Execute a schedule with qxsimulator and return state probabilities."""
        labels = self._measurement_targets(targets, schedule)
        shot_count = shots or n_shots or 1024
        simulate = kwargs.pop("simulate", None)
        use_simulator = kwargs.pop("use_simulator", None)
        return_measure_result = kwargs.get("return_measure_result", True)
        should_simulate = schedule is not None and (
            simulate is not False and use_simulator is not False
        )
        if should_simulate:
            try:
                measurement = self._simulate_measure_result(
                    schedule,
                    targets=labels,
                    shots=shot_count,
                    mode=kwargs.get("mode", "avg"),
                    initial_state=kwargs.get("initial_state"),
                    n_samples=kwargs.get("n_samples"),
                    include_decoherence=kwargs.get("include_decoherence", True),
                )
            except (ImportError, ValueError):
                if simulate is True or use_simulator is True:
                    raise
            else:
                measurement.simulated = True
                if return_measure_result or "mode" in kwargs:
                    return measurement
                return self._measurement_result_to_probabilities(
                    measurement,
                    shots=shot_count,
                )
        if "mode" in kwargs or return_measure_result:
            return self._fake_measure_result(
                labels, shots=shot_count, mode=kwargs.get("mode", "avg")
            )
        probabilities = {label: {"0": 1.0, "1": 0.0} for label in labels}
        counts = {
            "".join("0" for _ in labels): shot_count,
        }
        return self._result(
            data={
                "probabilities": probabilities,
                "counts": counts,
                "targets": labels,
                "shots": shot_count,
            }
        )

    def capture_loopback(self, *args: Any, **kwargs: Any) -> Any:
        return self._result(data={"samples": []})

    def measure(
        self,
        schedule: Any | None = None,
        *,
        sequence: Any | None = None,
        targets: Collection[str] | str | None = None,
        **kwargs: Any,
    ) -> Any:
        if schedule is None:
            schedule = sequence
        return self.execute(schedule, targets=targets, **kwargs)

    def measure_state(
        self,
        state: Mapping[str, str] | str | None = None,
        *,
        targets: Collection[str] | str | None = None,
        **kwargs: Any,
    ) -> Any:
        labels = self._target_labels(targets)
        probabilities = {label: {0: 1.0, 1: 0.0} for label in labels}
        if isinstance(state, Mapping):
            for label, value in state.items():
                probabilities[label] = {
                    0: float(str(value) == "0"),
                    1: float(str(value) == "1"),
                }
        return self._result(data={"probabilities": probabilities, "state": state})

    def measure_idle_states(
        self,
        targets: Collection[str] | str | None = None,
        **kwargs: Any,
    ) -> Any:
        return self.measure_state("0", targets=targets, **kwargs)

    def obtain_reference_points(
        self,
        targets: Collection[str] | str | None = None,
        **_: Any,
    ) -> Any:
        labels = self._target_labels(targets)
        references = {label: {0: complex(-1.0, 0.0), 1: complex(1.0, 0.0)} for label in labels}
        return self._result(data={"reference_points": references})

    def sweep_parameter(
        self,
        sequence: Any,
        values: Collection[Any] | None = None,
        *,
        sweep_range: Collection[Any] | None = None,
        parameter_name: str = "parameter",
        plot: bool | None = None,
        **kwargs: Any,
    ) -> Any:
        del parameter_name
        if plot is None:
            plot = True
        if values is None:
            values = sweep_range
        if values is None:
            values = []
        values_list = list(values)
        if "simulate" not in kwargs and "use_simulator" not in kwargs:
            kwargs["use_simulator"] = False
        simulate = kwargs.get("simulate")
        use_simulator = kwargs.get("use_simulator")
        if simulate is not True and use_simulator is not True:
            analytic = self._analytic_drive_sweep(sequence, values_list, **kwargs)
            if analytic is not None:
                if plot:
                    analytic.plot()
                return analytic
        results = []
        used_simulated_measurements = False
        for value in values_list:
            schedule = sequence(value) if callable(sequence) else sequence
            measurement = self.execute(schedule, **kwargs)
            results.append(measurement)
            used_simulated_measurements = used_simulated_measurements or (
                isinstance(measurement, _FakeMeasureResult)
                and (
                    bool(getattr(measurement, "simulated", False))
                    or simulate is True
                    or use_simulator is True
                )
            )
        targets = self._measurement_targets(kwargs.get("targets"), sequence)
        result_factory = (
            self._sweep_result_from_measurements
            if used_simulated_measurements
            else self._fake_sweep_result
        )
        result = result_factory(
            targets,
            values_list,
            results=results,
            title=kwargs.get("title", "Sweep result"),
            xlabel=kwargs.get("xlabel", "Sweep value"),
            ylabel=kwargs.get("ylabel", "Measured signal"),
            xaxis_type=kwargs.get("xaxis_type", "linear"),
            yaxis_type=kwargs.get("yaxis_type", "linear"),
        )
        if plot:
            result.plot()
        return result

    def _drive_response(
        self,
        schedule: Any,
        frequencies: Mapping[str, float] | None,
    ) -> dict[str, complex] | None:
        """Analytic readout of a schedule made of one plain drive pulse per target.

        qubex sweeps such schedules for Rabi and chevron measurements. The response is the
        Rabi formula: a drive detuned by ``delta`` from the qubit rotates at
        ``sqrt(omega**2 + delta**2)`` and reaches at most ``omega**2 / (omega**2 + delta**2)``
        of the excited state. Anything richer than a single pulse per target is left to the
        pulse simulator.
        """
        import math

        if not isinstance(schedule, Mapping) or not schedule:
            return None
        response: dict[str, complex] = {}
        for label, pulse in schedule.items():
            duration = getattr(pulse, "duration", None)
            amplitude = getattr(pulse, "amplitude", None)
            if duration is None or amplitude is None or isinstance(amplitude, Mapping):
                return None
            ge_label = self._ge_label(str(label))
            if ge_label not in self.qubit_labels:
                return None
            index = self.qubit_labels.index(ge_label)
            carrier = float((frequencies or {}).get(label, self.qubit_frequencies[index]))
            delta = carrier + float(getattr(pulse, "detuning", 0.0)) - self.qubit_frequencies[index]
            omega = self.calc_rabi_rate(str(label), amplitude=abs(float(amplitude)))
            omega_eff = math.hypot(omega, delta)
            contrast = (omega / omega_eff) ** 2 if omega_eff > 0.0 else 0.0
            decay = math.exp(-float(duration) / self.RABI_DECAY_NS)
            population = (
                contrast * 0.5 * (1.0 - math.cos(2.0 * math.pi * omega_eff * duration) * decay)
            )
            centers = self.state_centers.get(
                ge_label, {0: complex(-1.0, 0.0), 1: complex(1.0, 0.0)}
            )
            response[str(label)] = centers[0] + (centers[1] - centers[0]) * population
        return response

    def _analytic_drive_sweep(
        self,
        sequence: Any,
        values_list: list[Any],
        **kwargs: Any,
    ) -> _FakeSweepResult | None:
        """Sweep result for plain drive-pulse schedules, or None when the model does not apply."""
        import numpy as np

        frequencies = kwargs.get("frequencies")
        responses: list[dict[str, complex]] = []
        for value in values_list:
            schedule = sequence(value) if callable(sequence) else sequence
            response = self._drive_response(schedule, frequencies)
            if response is None:
                return None
            responses.append(response)
        if not responses:
            return None

        requested = kwargs.get("targets")
        labels = self._target_labels(requested) if requested is not None else list(responses[0])
        shots = kwargs.get("n_shots") or kwargs.get("shots") or 1024
        sigma = self._shot_sigma(shots) / math.sqrt(2.0)
        values = np.asarray(values_list)
        data = {}
        for target in labels:
            clean = np.asarray(
                [response.get(target, complex(np.nan, np.nan)) for response in responses]
            )
            rng = self._noise_rng("sweep", target, len(values_list), float(np.real(clean[0])))
            noisy = clean + sigma * (
                rng.normal(size=clean.shape) + 1j * rng.normal(size=clean.shape)
            )
            data[target] = _FakeSweepTargetData(
                target,
                values,
                noisy,
                title=kwargs.get("title", "Sweep result"),
                xlabel=kwargs.get("xlabel", "Sweep value"),
                ylabel=kwargs.get("ylabel", "Measured signal"),
                xaxis_type=kwargs.get("xaxis_type", "linear"),
                yaxis_type=kwargs.get("yaxis_type", "linear"),
            )
        return _FakeSweepResult(data=data, sweep_values=values, results=[])

    def _fake_measure_result(
        self,
        targets: Collection[str] | str | None = None,
        *,
        shots: int = 1024,
        mode: str | None = None,
    ) -> _FakeMeasureResult:
        import numpy as np

        labels = self._target_labels(targets)
        data = {}
        for index, target in enumerate(labels):
            center = complex(0.1 + index * 0.05, 0.2)
            if mode == "single":
                rng = np.random.default_rng(1000 + index)
                kerneled = (
                    center
                    + rng.normal(scale=0.025, size=shots)
                    + 1j * rng.normal(scale=0.025, size=shots)
                ).astype(complex)
            else:
                kerneled = np.asarray([center], dtype=complex)
            captures = [
                SimpleNamespace(data=np.asarray([center], dtype=complex), kerneled=kerneled)
            ]
            data[target] = _FakeTargetMeasurement(kerneled=kerneled, data=captures)
        return _FakeMeasureResult(data, mode=mode)

    def _fake_sweep_result(
        self,
        targets: Collection[str] | str | None,
        sweep_values: list[Any],
        *,
        results: list[Any] | None = None,
        title: str = "Sweep result",
        xlabel: str = "Sweep value",
        ylabel: str = "Measured signal",
        xaxis_type: str = "linear",
        yaxis_type: str = "linear",
    ) -> _FakeSweepResult:
        import numpy as np

        labels = self._target_labels(targets)
        values = np.asarray(sweep_values)
        data = {}
        for index, target in enumerate(labels):
            phase = np.linspace(0.0, 2.0 * np.pi, len(values)) + index * 0.35
            response = 0.5 * np.cos(phase) + 0.35j * np.sin(phase)
            data[target] = _FakeSweepTargetData(
                target,
                values,
                response,
                title=title,
                xlabel=xlabel,
                ylabel=ylabel,
                xaxis_type=xaxis_type,
                yaxis_type=yaxis_type,
            )
        return _FakeSweepResult(data=data, sweep_values=values, results=results)

    def _sweep_result_from_measurements(
        self,
        targets: Collection[str] | str | None,
        sweep_values: list[Any],
        *,
        results: list[Any] | None = None,
        title: str = "Sweep result",
        xlabel: str = "Sweep value",
        ylabel: str = "Measured signal",
        xaxis_type: str = "linear",
        yaxis_type: str = "linear",
    ) -> _FakeSweepResult:
        import numpy as np

        labels = self._target_labels(targets)
        values = np.asarray(sweep_values)
        data = {}
        for target in labels:
            response = np.asarray(
                [self._measurement_signal(result, target) for result in (results or [])],
                dtype=complex,
            )
            data[target] = _FakeSweepTargetData(
                target,
                values,
                response,
                title=title,
                xlabel=xlabel,
                ylabel=ylabel,
                xaxis_type=xaxis_type,
                yaxis_type=yaxis_type,
            )
        return _FakeSweepResult(data=data, sweep_values=values, results=results)

    @staticmethod
    def _measurement_signal(result: Any, target: str) -> complex:
        import numpy as np

        target_data = getattr(result, "data", {}).get(target)
        if target_data is None:
            return complex(np.nan, np.nan)
        kerneled = np.asarray(getattr(target_data, "kerneled", []), dtype=complex)
        if kerneled.size:
            return complex(np.mean(kerneled))
        captures = getattr(target_data, "data", [])
        if captures:
            capture_data = np.asarray(getattr(captures[0], "data", []), dtype=complex)
            if capture_data.size:
                return complex(np.mean(capture_data))
        return complex(np.nan, np.nan)

    def _measurement_targets(
        self,
        targets: Collection[str] | str | None,
        schedule: Any | None = None,
    ) -> list[str]:
        if targets is not None:
            return self._target_labels(targets)
        if schedule is not None:
            return self._tomography_targets(schedule)
        return self._target_labels(None)

    def _repeat_sequence_targets(self, sequence: Any) -> list[str]:
        if isinstance(sequence, Mapping):
            return [str(target) for target in sequence]
        return self._tomography_targets(sequence)

    def _simulate_measure_result(
        self,
        schedule: Any,
        *,
        targets: Collection[str] | str | None,
        shots: int,
        mode: str | None,
        initial_state: Mapping[str, str] | None,
        n_samples: int | None,
        include_decoherence: bool,
    ) -> _FakeMeasureResult:
        import numpy as np

        try:
            from qxsimulator import QuantumSimulator
        except ImportError as exc:
            raise ImportError(
                "FakeExperiment simulator execution requires qxsimulator to be installed."
            ) from exc
        labels = self._target_labels(targets)
        materialized = materialize_pulse_schedule_for_simulation(
            self._annotate_schedule_metadata(schedule)
        )
        pulse_ranges = (
            materialized.get_pulse_ranges() if hasattr(materialized, "get_pulse_ranges") else {}
        )
        has_active_pulse = any(
            pulse_range.start != pulse_range.stop
            for ranges in pulse_ranges.values()
            for pulse_range in ranges
        )
        if not has_active_pulse:
            return self._measurement_result_from_initial_state(
                labels,
                initial_state=initial_state,
                shots=shots,
                mode=mode,
            )
        initial = {label: "0" for label in self.qubit_labels}
        if initial_state:
            initial.update(initial_state)
        result = QuantumSimulator(self._qx_system(include_decoherence=include_decoherence)).mesolve(
            materialized,
            initial_state=initial,
            n_samples=n_samples or 2,
        )
        data = {}
        rng = np.random.default_rng(2027)
        for target in labels:
            populations = np.real(result._get_population(result.get_substates(target)[-1]))
            p1 = float(populations[1]) if len(populations) > 1 else 0.0
            center = self._population_to_iq(p1)
            if mode == "single":
                states = rng.random(shots) < p1
                endpoints = np.where(states, 0.5 - 0.5j, 0.5 + 0.5j)
                noise = 0.02 * (rng.normal(size=shots) + 1j * rng.normal(size=shots))
                kerneled = np.asarray(endpoints + noise, dtype=complex)
            else:
                kerneled = np.asarray([center], dtype=complex)
            captures = [
                SimpleNamespace(
                    data=np.asarray([center], dtype=complex),
                    kerneled=kerneled,
                    populations=populations,
                )
            ]
            data[target] = _FakeTargetMeasurement(kerneled=kerneled, data=captures)
        return _FakeMeasureResult(data, mode=mode)

    def _measurement_result_from_initial_state(
        self,
        targets: Collection[str] | str | None,
        *,
        initial_state: Mapping[str, str] | None,
        shots: int,
        mode: str | None,
    ) -> _FakeMeasureResult:
        import numpy as np

        labels = self._target_labels(targets)
        initial = {label: "0" for label in labels}
        if initial_state:
            initial.update({str(key): str(value) for key, value in initial_state.items()})
        data = {}
        for index, target in enumerate(labels):
            p1 = 1.0 if initial.get(target, "0") in {"1", "e"} else 0.0
            center = self._population_to_iq(p1)
            if mode == "single":
                rng = np.random.default_rng(3000 + index)
                states = rng.random(shots) < p1
                endpoints = np.where(states, 0.5 - 0.5j, 0.5 + 0.5j)
                noise = 0.02 * (rng.normal(size=shots) + 1j * rng.normal(size=shots))
                kerneled = np.asarray(endpoints + noise, dtype=complex)
            else:
                kerneled = np.asarray([center], dtype=complex)
            captures = [
                SimpleNamespace(
                    data=np.asarray([center], dtype=complex),
                    kerneled=kerneled,
                    populations=np.asarray([1.0 - p1, p1], dtype=float),
                )
            ]
            data[target] = _FakeTargetMeasurement(kerneled=kerneled, data=captures)
        return _FakeMeasureResult(data, mode=mode)

    def _measurement_result_to_probabilities(
        self,
        measurement: _FakeMeasureResult,
        *,
        shots: int,
    ) -> Any:
        probabilities = {}
        bits = []
        for target, target_data in measurement.data.items():
            signal = self._measurement_signal(measurement, target)
            p1 = self._iq_to_population(signal)
            probabilities[target] = {"0": 1.0 - p1, "1": p1}
            bits.append("1" if p1 >= 0.5 else "0")
        return self._result(
            data={
                "probabilities": probabilities,
                "counts": {"".join(bits): shots},
                "targets": list(measurement.data),
                "shots": shots,
            }
        )

    @staticmethod
    def _population_to_iq(p1: float) -> complex:
        p1 = min(1.0, max(0.0, float(p1)))
        return 0.5 + 0.5j * (1.0 - 2.0 * p1)

    @staticmethod
    def _iq_to_population(value: complex) -> float:
        return min(1.0, max(0.0, float((1.0 - 2.0 * value.imag) * 0.5)))

    def _fake_ndsweep_result(
        self,
        sweep_points: Mapping[str, Collection[Any]],
        sweep_axes: tuple[str, ...] | list[str] | None,
        *,
        targets: Collection[str] | str | None = None,
    ) -> _FakeSweepResult:
        import itertools
        import numpy as np

        axes = tuple(sweep_axes or sweep_points.keys())
        values_by_axis = {axis: list(sweep_points[axis]) for axis in axes}
        shape = tuple(len(values_by_axis[axis]) for axis in axes)
        flat_points = [
            dict(zip(axes, values, strict=True))
            for values in itertools.product(*(values_by_axis[axis] for axis in axes))
        ]
        labels = self._target_labels(targets)
        data = {target: [np.zeros(shape, dtype=complex)] for target in labels}
        return _FakeSweepResult(
            data=data,
            results=[self._fake_measure_result(labels) for _ in flat_points],
            shape=shape,
            sweep_points=flat_points,
        )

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
    ) -> _FakeSweepResult:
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
            data[target] = _FakeSweepTargetData(
                target,
                values,
                response,
                title="Repeat sequence",
                xlabel="Number of repetitions",
                ylabel="Normalized signal",
            )
        return _FakeSweepResult(data=data, sweep_values=values, results=[])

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
        initial = {label: "0" for label in self.qubit_labels}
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
                    "fidelities": {target: 1.0 for target in self._target_labels(targets)},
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
        return self._result(data={target: 8.0 for target in self._target_labels(targets)})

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

    def _annotate_schedule_metadata(self, schedule: Any) -> Any:
        if not hasattr(schedule, "labels"):
            return schedule
        channels = getattr(schedule, "_channels", {})
        for label in getattr(schedule, "labels", ()):
            target = None
            frequency = None
            if label in self.qubit_labels:
                index = self.qubit_labels.index(label)
                target = label
                frequency = self.qubit_frequencies[index]
            elif "-" in str(label):
                control, target_label = str(label).split("-", 1)
                if target_label in self.qubit_labels:
                    target = control
                    frequency = self.qubit_frequencies[self.qubit_labels.index(target_label)]
            if frequency is not None and hasattr(schedule, "set_frequency"):
                schedule.set_frequency(label, frequency)
            channel = channels.get(label) if isinstance(channels, dict) else None
            if channel is not None and target is not None:
                channel.target = target
        return schedule
