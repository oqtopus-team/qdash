"""Measurement execution and readout emulation for ``QubexEmulatorExperiment``.

Parameter sweeps live in ``sweep`` and sequence repetition and tomography in ``tomography``;
``_MeasurementMixin`` inherits both.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from types import SimpleNamespace
from typing import Any

from .qxsim import _simulation_dependencies, materialize_pulse_schedule_for_simulation
from .results import _EmulatedMeasureResult, _EmulatedTargetMeasurement
from .sweep import _SweepMixin
from .tomography import _TomographyMixin


class _MeasurementMixin(_SweepMixin, _TomographyMixin):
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
        return self._emulated_ndsweep_result(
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
            return self._emulated_measure_result(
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

    def _emulated_measure_result(
        self,
        targets: Collection[str] | str | None = None,
        *,
        shots: int = 1024,
        mode: str | None = None,
    ) -> _EmulatedMeasureResult:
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
            data[target] = _EmulatedTargetMeasurement(kerneled=kerneled, data=captures)
        return _EmulatedMeasureResult(data, mode=mode)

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
    ) -> _EmulatedMeasureResult:
        import numpy as np

        try:
            from qxsimulator import QuantumSimulator
        except ImportError as exc:
            raise ImportError(
                "QubexEmulatorExperiment simulator execution requires qxsimulator to be installed."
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
        initial = dict.fromkeys(self.qubit_labels, "0")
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
            data[target] = _EmulatedTargetMeasurement(kerneled=kerneled, data=captures)
        return _EmulatedMeasureResult(data, mode=mode)

    def _measurement_result_from_initial_state(
        self,
        targets: Collection[str] | str | None,
        *,
        initial_state: Mapping[str, str] | None,
        shots: int,
        mode: str | None,
    ) -> _EmulatedMeasureResult:
        import numpy as np

        labels = self._target_labels(targets)
        initial = dict.fromkeys(labels, "0")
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
            data[target] = _EmulatedTargetMeasurement(kerneled=kerneled, data=captures)
        return _EmulatedMeasureResult(data, mode=mode)

    def _measurement_result_to_probabilities(
        self,
        measurement: _EmulatedMeasureResult,
        *,
        shots: int,
    ) -> Any:
        probabilities = {}
        bits = []
        for target in measurement.data:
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
