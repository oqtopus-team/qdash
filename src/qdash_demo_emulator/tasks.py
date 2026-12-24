"""Calibration tasks of the ``demo_emulator`` backend; every result is synthetic demo data.

The four tasks form the usual single-qubit chain: ``CheckQubitFrequency`` finds the qubit
frequency, ``CheckRabi`` reads it and finds the pi amplitude, and ``CheckT1`` and
``CheckT2Echo`` read both. Inputs resolve from the calibration database, so the chain records
the same provenance lineage as a hardware backend. Each task estimates its output from
synthetic samples of :class:`~qdash_demo_emulator.device.SyntheticDevice`, and labels the
output description, the figure title, and the raw result as synthetic demo data.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    InputParameterSpec,
    OutputParameterSpec,
    ParameterDef,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    inputs,
    outputs,
)
from qdash_demo_emulator.backend import DemoEmulatorBackend
from qdash_demo_emulator.device import (
    SYNTHETIC_LABEL,
    SyntheticDevice,
    decay_time,
    first_maximum,
    linspace,
    peak_position,
    qubit_truth,
)
from qdash_demo_emulator.figures import synthetic_figure
from qdash_demo_emulator.plugin import BACKEND_NAME

if TYPE_CHECKING:
    from collections.abc import Mapping

_SUFFIX = f" ({SYNTHETIC_LABEL})"

qubit_frequency = ParameterDef(
    name="qubit_frequency", unit=Unit.GHz, description="Qubit frequency" + _SUFFIX
)
rabi_frequency = ParameterDef(
    name="rabi_frequency", unit=Unit.MHz, description="Rabi frequency" + _SUFFIX
)
pi_amplitude = ParameterDef(
    name="pi_amplitude", unit=Unit.au, description="Pi pulse amplitude" + _SUFFIX
)
t1 = ParameterDef(name="t1", unit=Unit.us, description="T1 relaxation time" + _SUFFIX)
t2_echo = ParameterDef(name="t2_echo", unit=Unit.us, description="T2 echo time" + _SUFFIX)

_SEED = RunParameterSpec(
    value_type="int", default=0, description="Seed of the synthetic noise; same seed, same data"
)


def device_of(backend: BaseBackend) -> SyntheticDevice:
    """The synthetic device of a ``demo_emulator`` backend."""
    if not isinstance(backend, DemoEmulatorBackend):
        msg = f"demo_emulator tasks run on the demo_emulator backend, not {backend.name!r}"
        raise TypeError(msg)
    return backend.get_instance()


def synthetic_raw_result(qid: str, **samples: Any) -> dict[str, Any]:
    """A raw result that records it holds synthetic samples, not a measurement."""
    labels = {"synthetic": True, "source": BACKEND_NAME, "label": SYNTHETIC_LABEL, "qid": qid}
    return labels | samples


class DemoEmulatorTask(BaseTask):
    """Base class of the ``demo_emulator`` tasks; not registered itself (no ``name``)."""

    backend: str = BACKEND_NAME
    task_type: str = "qubit"
    timeout: int = 300

    def _int_run_value(self, key: str) -> int:
        value = self.run_parameters[key].get_value()
        if isinstance(value, bool) or not isinstance(value, int | float):
            msg = f"run parameter {key!r} must be an integer, not {value!r}"
            raise TypeError(msg)
        return int(value)

    def _input_value(self, key: str) -> float:
        value = self.input_parameters[key].value
        if isinstance(value, bool) or not isinstance(value, int | float):
            msg = f"input {key!r} has no numeric value"
            raise TypeError(msg)
        return float(value)


class CheckQubitFrequency(DemoEmulatorTask):
    """Find the qubit frequency from a synthetic spectroscopy sweep."""

    name: str = "CheckQubitFrequency"
    documentation: ClassVar[TaskDocumentation | None] = TaskDocumentation(
        description=(
            "Synthetic demo data: sweeps the drive frequency of the demo_emulator virtual "
            "qubit and takes the peak of the simulated spectroscopy line as the qubit "
            "frequency. No hardware is contacted."
        ),
        when_to_use="First task of the demo chain on a new demo chip.",
    )
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "span_mhz": RunParameterSpec(
            value_type="float", default=200.0, unit=Unit.MHz, description="Sweep span"
        ),
        "points": RunParameterSpec(value_type="int", default=201, description="Sweep points"),
        "seed": _SEED,
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = outputs(qubit_frequency)

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        span_ghz = float(self.run_parameters["span_mhz"].get_value()) / 1000.0
        center = qubit_truth(qid).qubit_frequency_ghz
        # The sweep is centred on a rounded nominal value, not on the hidden truth.
        nominal = round(center, 1)
        xs = linspace(nominal - span_ghz / 2, nominal + span_ghz / 2, self._int_run_value("points"))
        ys = device_of(backend).spectroscopy(qid, xs, seed=self._int_run_value("seed"))
        return RunResult(raw_result=synthetic_raw_result(qid, frequencies_ghz=xs, signal=ys))

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        raw = run_result.raw_result
        self.output_parameters["qubit_frequency"].value = round(
            peak_position(raw["frequencies_ghz"], raw["signal"]), 6
        )
        figure = synthetic_figure(
            f"Q{qid} qubit spectroscopy",
            raw["frequencies_ghz"],
            raw["signal"],
            "Drive frequency (GHz)",
            "Signal (a.u.)",
        )
        return PostProcessResult(output_parameters=self.output_parameters, figures=[figure])


class CheckRabi(DemoEmulatorTask):
    """Find the pi amplitude and Rabi frequency from a synthetic amplitude Rabi sweep."""

    name: str = "CheckRabi"
    documentation: ClassVar[TaskDocumentation | None] = TaskDocumentation(
        description=(
            "Synthetic demo data: drives the demo_emulator virtual qubit at the stored qubit "
            "frequency over a range of amplitudes and takes the first maximum of the simulated "
            "oscillation as the pi amplitude. No hardware is contacted."
        ),
        when_to_use="After CheckQubitFrequency.",
        prerequisites=("qubit_frequency stored by CheckQubitFrequency.",),
    )
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = inputs(qubit_frequency.required())
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "max_amplitude": RunParameterSpec(
            value_type="float", default=1.0, unit=Unit.au, description="Largest drive amplitude"
        ),
        "points": RunParameterSpec(value_type="int", default=101, description="Sweep points"),
        "pulse_length_ns": RunParameterSpec(
            value_type="float", default=40.0, unit=Unit.ns, description="Drive pulse length"
        ),
        "seed": _SEED,
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = outputs(rabi_frequency, pi_amplitude)

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        drive_ghz = self._input_value("qubit_frequency")
        max_amplitude = float(self.run_parameters["max_amplitude"].get_value())
        xs = linspace(0.0, max_amplitude, self._int_run_value("points"))
        ys = device_of(backend).rabi(qid, xs, seed=self._int_run_value("seed"))
        return RunResult(
            raw_result=synthetic_raw_result(
                qid, drive_frequency_ghz=drive_ghz, amplitudes=xs, population=ys
            )
        )

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        raw = run_result.raw_result
        pi = first_maximum(raw["amplitudes"], raw["population"])
        pulse_us = float(self.run_parameters["pulse_length_ns"].get_value()) / 1000.0
        self.output_parameters["pi_amplitude"].value = round(pi, 6)
        # Half a Rabi period at the pi amplitude: f = 1 / (2 * pulse length), in MHz.
        self.output_parameters["rabi_frequency"].value = round(1.0 / (2.0 * pulse_us), 6)
        figure = synthetic_figure(
            f"Q{qid} Rabi", raw["amplitudes"], raw["population"], "Amplitude (a.u.)", "Population"
        )
        return PostProcessResult(output_parameters=self.output_parameters, figures=[figure])


class _DecayTask(DemoEmulatorTask):
    """A synthetic decay measurement fitted to ``exp(-t / tau)``."""

    output_key: ClassVar[str] = ""
    experiment: ClassVar[str] = ""
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = inputs(
        qubit_frequency.required(), pi_amplitude.required()
    )
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "max_delay_us": RunParameterSpec(
            value_type="float", default=150.0, unit=Unit.us, description="Longest delay"
        ),
        "points": RunParameterSpec(value_type="int", default=61, description="Delay points"),
        "seed": _SEED,
    }

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        max_delay = float(self.run_parameters["max_delay_us"].get_value())
        xs = linspace(0.0, max_delay, self._int_run_value("points"))
        device = device_of(backend)
        measure = device.relaxation if self.experiment == "t1" else device.echo
        ys = measure(qid, xs, seed=self._int_run_value("seed"))
        return RunResult(
            raw_result=synthetic_raw_result(
                qid,
                drive_frequency_ghz=self._input_value("qubit_frequency"),
                pi_amplitude=self._input_value("pi_amplitude"),
                delays_us=xs,
                population=ys,
            )
        )

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        raw = run_result.raw_result
        try:
            tau = decay_time(raw["delays_us"], raw["population"])
        except ValueError as exc:
            return PostProcessResult(
                output_parameters=self.output_parameters, validation_error=str(exc)
            )
        self.output_parameters[self.output_key].value = round(tau, 4)
        figure = synthetic_figure(
            f"Q{qid} {self.name}", raw["delays_us"], raw["population"], "Delay (μs)", "Population"
        )
        return PostProcessResult(output_parameters=self.output_parameters, figures=[figure])


class CheckT1(_DecayTask):
    """Fit T1 to a synthetic energy-relaxation decay."""

    name: str = "CheckT1"
    output_key: ClassVar[str] = "t1"
    experiment: ClassVar[str] = "t1"
    documentation: ClassVar[TaskDocumentation | None] = TaskDocumentation(
        description=(
            "Synthetic demo data: simulates the excited-state decay of the demo_emulator "
            "virtual qubit after a pi pulse and fits T1. No hardware is contacted."
        ),
        when_to_use="After CheckRabi.",
        prerequisites=(
            "qubit_frequency stored by CheckQubitFrequency.",
            "pi_amplitude stored by CheckRabi.",
        ),
    )
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = outputs(t1)


class CheckT2Echo(_DecayTask):
    """Fit T2 echo to a synthetic Hahn-echo decay."""

    name: str = "CheckT2Echo"
    output_key: ClassVar[str] = "t2_echo"
    experiment: ClassVar[str] = "t2_echo"
    documentation: ClassVar[TaskDocumentation | None] = TaskDocumentation(
        description=(
            "Synthetic demo data: simulates the Hahn-echo coherence decay of the demo_emulator "
            "virtual qubit and fits T2 echo. No hardware is contacted."
        ),
        when_to_use="After CheckRabi.",
        prerequisites=(
            "qubit_frequency stored by CheckQubitFrequency.",
            "pi_amplitude stored by CheckRabi.",
        ),
    )
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = outputs(t2_echo)


TASK_CATALOG: tuple[type[BaseTask], ...] = (CheckQubitFrequency, CheckRabi, CheckT1, CheckT2Echo)
"""The declared task catalog the API lists without parsing this module."""
