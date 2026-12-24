"""Parameter-sweep emulation for ``QubexEmulatorExperiment``."""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from typing import Any

from .results import _EmulatedMeasureResult, _EmulatedSweepResult, _EmulatedSweepTargetData


class _SweepMixin:
    """Parameter sweeps over simulated or analytic drive responses."""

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
                isinstance(measurement, _EmulatedMeasureResult)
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
            else self._emulated_sweep_result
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
    ) -> _EmulatedSweepResult | None:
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
            data[target] = _EmulatedSweepTargetData(
                target,
                values,
                noisy,
                title=kwargs.get("title", "Sweep result"),
                xlabel=kwargs.get("xlabel", "Sweep value"),
                ylabel=kwargs.get("ylabel", "Measured signal"),
                xaxis_type=kwargs.get("xaxis_type", "linear"),
                yaxis_type=kwargs.get("yaxis_type", "linear"),
            )
        return _EmulatedSweepResult(data=data, sweep_values=values, results=[])

    def _emulated_sweep_result(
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
    ) -> _EmulatedSweepResult:
        import numpy as np

        labels = self._target_labels(targets)
        values = np.asarray(sweep_values)
        data = {}
        for index, target in enumerate(labels):
            phase = np.linspace(0.0, 2.0 * np.pi, len(values)) + index * 0.35
            response = 0.5 * np.cos(phase) + 0.35j * np.sin(phase)
            data[target] = _EmulatedSweepTargetData(
                target,
                values,
                response,
                title=title,
                xlabel=xlabel,
                ylabel=ylabel,
                xaxis_type=xaxis_type,
                yaxis_type=yaxis_type,
            )
        return _EmulatedSweepResult(data=data, sweep_values=values, results=results)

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
    ) -> _EmulatedSweepResult:
        import numpy as np

        labels = self._target_labels(targets)
        values = np.asarray(sweep_values)
        data = {}
        for target in labels:
            response = np.asarray(
                [self._measurement_signal(result, target) for result in (results or [])],
                dtype=complex,
            )
            data[target] = _EmulatedSweepTargetData(
                target,
                values,
                response,
                title=title,
                xlabel=xlabel,
                ylabel=ylabel,
                xaxis_type=xaxis_type,
                yaxis_type=yaxis_type,
            )
        return _EmulatedSweepResult(data=data, sweep_values=values, results=results)

    def _emulated_ndsweep_result(
        self,
        sweep_points: Mapping[str, Collection[Any]],
        sweep_axes: tuple[str, ...] | list[str] | None,
        *,
        targets: Collection[str] | str | None = None,
    ) -> _EmulatedSweepResult:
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
        return _EmulatedSweepResult(
            data=data,
            results=[self._emulated_measure_result(labels) for _ in flat_points],
            shape=shape,
            sweep_points=flat_points,
        )
