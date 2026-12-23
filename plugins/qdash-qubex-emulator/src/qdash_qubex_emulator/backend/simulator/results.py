"""Qubex-like result and calibration containers returned by the emulated experiment."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar, Protocol

from qdash_qubex_emulator.device import EMULATOR_READOUT_AMPLITUDE

from .plotting import (
    _display_if_interactive,
    _plot_iq_scatter,
    _plot_iq_series,
    _plot_normalized_series,
)


class _FallbackResult(dict):  # noqa: PLW1641 - mutable mapping, unhashable like dict
    """Minimal Result fallback used before qubex result models are importable."""

    def __init__(
        self,
        *,
        data: Any | None = None,
        figure: Any | None = None,
        figures: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(data if isinstance(data, Mapping) else {"data": data})
        self.data = data
        self.figure = figure
        self.figures = figures or {}

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, _FallbackResult):
            return NotImplemented
        # The mapping content already reflects ``data``; figures live outside it.
        return (
            dict.__eq__(self, other)
            and self.figure == other.figure
            and self.figures == other.figures
        )

    def __ne__(self, other: object) -> bool:
        # dict.__ne__ would ignore the figures that __eq__ compares.
        equal = self.__eq__(other)
        return equal if equal is NotImplemented else not equal

    def plot(self, *args: Any, **kwargs: Any) -> None:
        if self.figure is not None:
            _display_if_interactive(self.figure)
        return


class _FallbackExperimentResult:
    """Minimal ExperimentResult fallback for optional model imports."""

    def __init__(
        self,
        *,
        data: Mapping[str, Any],
        rabi_params: Mapping[str, Any] | None = None,
        status: str = "success",
    ) -> None:
        self.data = dict(data)
        self.rabi_params = dict(rabi_params or {})
        self.status = status

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def plot(self, *args: Any, **kwargs: Any) -> None:
        for target, value in self.data.items():
            times = getattr(value, "time_range", None)
            data = getattr(value, "data", None)
            if times is not None and data is not None:
                normalized = getattr(value, "normalized", None)
                if normalized is None:
                    import numpy as np

                    normalized = 2.0 * np.asarray(data, dtype=complex).imag
                _plot_normalized_series(
                    target=target,
                    x=times,
                    y=normalized,
                    title=f"Rabi oscillation : {target}",
                    xlabel="Drive duration (ns)",
                    ylabel="Normalized signal",
                    filename="rabi_data",
                    **kwargs,
                )
                continue
            sweep_range = getattr(value, "sweep_range", None)
            if sweep_range is not None and data is not None:
                _plot_iq_series(
                    target=target,
                    x=sweep_range,
                    data=data,
                    title=f"{getattr(value, 'title', 'Sweep result')} : {target}",
                    xlabel=getattr(value, "xlabel", "Sweep value"),
                    ylabel=getattr(value, "ylabel", "Measured signal"),
                    filename="sweep_data",
                    xaxis_type=getattr(value, "xaxis_type", "linear"),
                    yaxis_type=getattr(value, "yaxis_type", "linear"),
                    **kwargs,
                )
        return

    def fit(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {key: getattr(value, "rabi_param", None) for key, value in self.data.items()}


class _EmulatedTargetMeasurement:
    def __init__(self, kerneled: Any, *, data: Any | None = None) -> None:
        self.kerneled = kerneled
        self.data = kerneled if data is None else data

    def __len__(self) -> int:
        try:
            return len(self.data)
        except TypeError:
            return 1

    def __getitem__(self, index: int) -> Any:
        return self.data[index]


class _EmulatedMeasureResult:
    def __init__(self, data: Mapping[str, Any], *, mode: str | None = None) -> None:
        self.data = dict(data)
        self.mode = mode or "avg"

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def plot(self, *args: Any, **kwargs: Any) -> None:
        try:
            import numpy as np
        except ImportError:
            return None

        return_figure = bool(kwargs.get("return_figure", False))
        if self.mode == "single":
            data = {
                target: np.asarray(getattr(value, "kerneled", []), dtype=complex)
                for target, value in self.data.items()
            }
            return _plot_iq_scatter(data, return_figure=return_figure)

        figures = []
        for target, value in self.data.items():
            points = np.asarray(getattr(value, "kerneled", []), dtype=complex).reshape(-1)
            title = f"Readout IQ data : {target}"
            figure = _plot_iq_scatter(
                {target: points},
                title=title,
                return_figure=return_figure,
            )
            if return_figure:
                figures.append(figure)
        if return_figure:
            return figures
        return None


class _EmulatedPulseCalibrationData:
    def __init__(
        self, *, target: str, calib_value: float, r2: float = 1.0, figure: Any = None
    ) -> None:
        self.target = target
        self.calib_value = float(calib_value)
        self.r2 = float(r2)
        self.figure = figure

    def fit(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"fig": self.figure, "r2": self.r2, "calib_value": self.calib_value}


class _EmulatedSweepTargetData:
    def __init__(
        self,
        target: str,
        sweep_range: Any,
        data: Any,
        *,
        title: str = "Sweep result",
        xlabel: str = "Sweep value",
        ylabel: str = "Measured signal",
        xaxis_type: str = "linear",
        yaxis_type: str = "linear",
    ) -> None:
        self.target = target
        self.sweep_range = sweep_range
        self.data = data
        self.title = title
        self.xlabel = xlabel
        self.ylabel = ylabel
        self.xaxis_type = xaxis_type
        self.yaxis_type = yaxis_type

    def __getitem__(self, index: int) -> Any:
        if index != 0:
            raise IndexError(index)
        return self.data

    @property
    def normalized(self) -> Any:
        import numpy as np

        values = np.asarray(self.data, dtype=complex)
        return 2.0 * values.imag

    def plot(self, **kwargs: Any) -> Any:
        normalize = bool(kwargs.pop("normalize", True))
        if normalize:
            return _plot_normalized_series(
                target=self.target,
                x=self.sweep_range,
                y=self.normalized,
                title=f"{self.title} : {self.target}",
                xlabel=self.xlabel,
                ylabel="Normalized signal",
                filename="sweep_data",
                xaxis_type=self.xaxis_type,
                yaxis_type=self.yaxis_type,
                **kwargs,
            )
        return _plot_iq_series(
            target=self.target,
            x=self.sweep_range,
            data=self.data,
            title=f"{self.title} : {self.target}",
            xlabel=self.xlabel,
            ylabel=self.ylabel,
            filename="sweep_data",
            xaxis_type=self.xaxis_type,
            yaxis_type=self.yaxis_type,
            **kwargs,
        )


class _EmulatedSweepResult:
    def __init__(
        self,
        *,
        data: Mapping[str, Any],
        sweep_values: Any | None = None,
        results: list[Any] | None = None,
        shape: tuple[int, ...] | None = None,
        sweep_points: list[dict[str, Any]] | None = None,
    ) -> None:
        self.data = dict(data)
        self.sweep_values = sweep_values
        self.results = results or []
        self.shape = shape or ()
        self._sweep_points = sweep_points or []

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def plot(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("normalize", True)
        for value in self.data.values():
            value.plot(**kwargs)
        return

    def get_sweep_point(self, index: tuple[int, ...] | int) -> dict[str, Any]:
        if isinstance(index, tuple):
            flat_index = 0
            multiplier = 1
            for size, value in zip(reversed(self.shape), reversed(index), strict=False):
                flat_index += value * multiplier
                multiplier *= size
        else:
            flat_index = index
        return self._sweep_points[flat_index]


class _NormalizedRabiData:
    def __init__(self, base: Any) -> None:
        self._base = base

    def __getattr__(self, name: str) -> Any:
        return getattr(self._base, name)

    def plot(self, *, normalize: bool = True, **kwargs: Any) -> Any:
        if normalize:
            return _plot_normalized_series(
                target=self.target,
                x=self.time_range,
                y=self.normalized,
                title=f"Rabi oscillation : {self.target}",
                xlabel="Drive duration (ns)",
                ylabel="Normalized signal",
                filename="rabi_data",
                **kwargs,
            )
        return self._base.plot(normalize=False, **kwargs)

    def fit(self, *args: Any, **kwargs: Any) -> Any:
        return self._base.fit(*args, **kwargs)


class _EmulatedCalibNote:
    """In-memory stand-in for qubex's CalibrationNote.

    The qubex task base restores pulse and CR parameters into the note before an experiment
    runs; the simulator only has to accept and return them.
    """

    def __init__(self) -> None:
        self.hpi_params: dict[str, dict[str, Any]] = {}
        self.pi_params: dict[str, dict[str, Any]] = {}
        self.drag_hpi_params: dict[str, dict[str, Any]] = {}
        self.drag_pi_params: dict[str, dict[str, Any]] = {}
        self.cr_params: dict[str, dict[str, Any]] = {}

    def update_hpi_param(self, target: str, params: dict[str, Any]) -> None:
        self.hpi_params[target] = dict(params)

    def update_pi_param(self, target: str, params: dict[str, Any]) -> None:
        self.pi_params[target] = dict(params)

    def update_drag_hpi_param(self, target: str, params: dict[str, Any]) -> None:
        self.drag_hpi_params[target] = dict(params)

    def update_drag_pi_param(self, target: str, params: dict[str, Any]) -> None:
        self.drag_pi_params[target] = dict(params)

    def update_cr_param(self, target: str, params: dict[str, Any]) -> None:
        self.cr_params[target] = dict(params)

    def get_hpi_param(self, target: str) -> dict[str, Any] | None:
        return self.hpi_params.get(target)

    def get_pi_param(self, target: str) -> dict[str, Any] | None:
        return self.pi_params.get(target)

    def get_drag_hpi_param(self, target: str) -> dict[str, Any] | None:
        return self.drag_hpi_params.get(target)

    def get_drag_pi_param(self, target: str) -> dict[str, Any] | None:
        return self.drag_pi_params.get(target)

    def get_cr_param(self, target: str) -> dict[str, Any] | None:
        return self.cr_params.get(target)

    def items(self) -> list[tuple[str, dict[str, dict[str, Any]]]]:
        return list(self.json().items())

    def json(self) -> dict[str, dict[str, dict[str, Any]]]:
        return {
            "hpi_params": dict(self.hpi_params),
            "pi_params": dict(self.pi_params),
            "drag_hpi_params": dict(self.drag_hpi_params),
            "drag_pi_params": dict(self.drag_pi_params),
            "cr_params": dict(self.cr_params),
        }

    def save(self, *args: Any, **kwargs: Any) -> None:
        del args, kwargs


class _ControlParamsSource(Protocol):
    """The experiment surface ``_EmulatedControlParams`` reads, kept here to avoid a cycle."""

    CONTROL_AMPLITUDE_SCALE: ClassVar[float]

    @property
    def params(self) -> Any: ...


class _EmulatedControlParams:
    def __init__(self, experiment: _ControlParamsSource) -> None:
        self._experiment = experiment

    def get_readout_amplitude(self, target: str) -> float:
        return float(
            self._experiment.params.readout_amplitude.get(target, EMULATOR_READOUT_AMPLITUDE)
        )

    def get_control_amplitude(self, target: str) -> float:
        return float(
            self._experiment.params.control_amplitude.get(
                target, self._experiment.CONTROL_AMPLITUDE_SCALE
            )
        )
