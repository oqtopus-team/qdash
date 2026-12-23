"""Offline doubles of the LabOne Q API the runtime calls.

``fake_api`` returns a :class:`~qdash_laboneq.backend.runtime.LabOneQApi` whose pieces behave
like LabOne Q where the runtime depends on them: ``from_descriptor`` binds a Data Server,
``Session.connect(do_emulation=...)`` selects the mode, ``create_experiment`` takes the
per-qubit sweep, and ``Session.run`` returns ``acquired_results`` under the
``<uid>/result`` and ``<uid>/cal_trace/<state>`` handles. Like the real emulator, an emulated
run returns the constant placeholder ``42+42j``; a "hardware" run returns a qubit response
from a model with offsets of its own, so a test can tell measured data from replay data.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any

import numpy as np

from qdash_laboneq.backend.runtime import LabOneQApi
from qdash_laboneq.backend.session import ExperimentRequest

PLACEHOLDER = 42 + 42j
# The "hardware" qubit differs from the baseline by these, unlike the synthetic replay model.
HARDWARE_RESONATOR_OFFSET_HZ = -300_000.0
HARDWARE_T1_S = 25e-6
_CAL_TRACE_EXPERIMENTS = frozenset({"amplitude_rabi", "lifetime_measurement", "ramsey"})
GROUND = 0.1 + 0.1j
EXCITED = 0.9 - 0.2j


@dataclass
class FakeLab:
    """What every fake session of a test shares: connections, runs, and failure switches."""

    connects: list[dict[str, Any]] = field(default_factory=list)
    disconnects: int = 0
    experiments: list[FakeExperiment] = field(default_factory=list)
    device_setups: list[dict[str, Any]] = field(default_factory=list)
    run_seconds: float = 0.0
    fail_run: BaseException | None = None
    fail_connect: BaseException | None = None
    active: int = 0
    max_active: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)


@dataclass(frozen=True)
class FakeElement:
    uid: str
    parameters: SimpleNamespace

    def replace(self, **changes: Any) -> FakeElement:
        return replace(self, parameters=SimpleNamespace(**{**vars(self.parameters), **changes}))


@dataclass
class FakeQpu:
    quantum_elements: list[FakeElement]


@dataclass
class FakeExperiment:
    kind: str
    qubit: FakeElement
    sweep: np.ndarray
    options: dict[str, Any]
    detunings: list[float] | None = None


class FakeExperimentModule:
    def __init__(self, kind: str, lab: FakeLab) -> None:
        self.kind = kind
        self.lab = lab

    def create_experiment(self, qpu, qubits, sweeps, detunings=None, options=None):
        assert isinstance(qpu, FakeQpu)
        [qubit] = qubits
        [sweep] = sweeps
        if self.kind == "ramsey":
            assert detunings is not None
        else:
            assert detunings is None
        return FakeExperiment(self.kind, qubit, np.asarray(sweep), dict(options or {}), detunings)


def _hardware_response(experiment: FakeExperiment) -> np.ndarray:
    parameters = experiment.qubit.parameters
    x = experiment.sweep
    if experiment.kind == "resonator_spectroscopy":
        center = parameters.readout_resonator_frequency + HARDWARE_RESONATOR_OFFSET_HZ
        return (1.0 - 0.5 / (1.0 + ((x - center) / 800_000.0) ** 2)) * np.exp(1j * 0.2)
    if experiment.kind == "qubit_spectroscopy":
        center = parameters.resonance_frequency_ge - 200_000.0
        return GROUND + (EXCITED - GROUND) * 0.7 / (1.0 + ((x - center) / 400_000.0) ** 2)
    if experiment.kind == "amplitude_rabi":
        return GROUND + (EXCITED - GROUND) * (0.5 - 0.5 * np.cos(np.pi * x / 0.42))
    if experiment.kind == "lifetime_measurement":
        return GROUND + (EXCITED - GROUND) * np.exp(-x / HARDWARE_T1_S)
    [detuning] = experiment.detunings or [0.0]
    fringe = abs(detuning - 150_000.0)
    population = 0.5 - 0.5 * np.exp(-x / 20e-6) * np.cos(2 * np.pi * fringe * x)
    return GROUND + (EXCITED - GROUND) * population


class FakeResults:
    def __init__(self, handles: dict[str, tuple[np.ndarray, list[str]]]) -> None:
        self.acquired_results = {
            name: SimpleNamespace(data=data, axis_name=axes)
            for name, (data, axes) in handles.items()
        }


class FakeSession:
    def __init__(self, lab: FakeLab, device_setup: Any) -> None:
        self.lab = lab
        self.device_setup = device_setup
        self.emulated: bool | None = None

    def connect(self, do_emulation: bool = False, timeout: float | None = None) -> None:
        if self.lab.fail_connect is not None:
            raise self.lab.fail_connect
        self.emulated = do_emulation
        self.lab.connects.append({"do_emulation": do_emulation, "timeout": timeout})

    def compile(self, experiment: FakeExperiment) -> FakeExperiment:
        assert self.emulated is not None, "compile before connect"
        return experiment

    def run(self, experiment: FakeExperiment) -> FakeResults:
        with self.lab.lock:
            self.lab.active += 1
            self.lab.max_active = max(self.lab.max_active, self.lab.active)
        try:
            if self.lab.run_seconds:
                time.sleep(self.lab.run_seconds)
            if self.lab.fail_run is not None:
                raise self.lab.fail_run
            with self.lab.lock:
                self.lab.experiments.append(experiment)
            uid = experiment.qubit.uid
            points = experiment.sweep.size
            if self.emulated is True:
                data = np.full(points, PLACEHOLDER)
                ground = excited = np.asarray(PLACEHOLDER)
            else:
                rng = np.random.default_rng(3)
                data = _hardware_response(experiment) + 0.005 * rng.normal(size=points)
                ground, excited = np.asarray(GROUND), np.asarray(EXCITED)
            handles = {f"{uid}/result": (data, [uid])}
            if experiment.kind in _CAL_TRACE_EXPERIMENTS:
                handles[f"{uid}/cal_trace/g"] = (ground, [])
                handles[f"{uid}/cal_trace/e"] = (excited, [])
            return FakeResults(handles)
        finally:
            with self.lab.lock:
                self.lab.active -= 1

    def disconnect(self) -> None:
        with self.lab.lock:
            self.lab.disconnects += 1


def _qpu_from_dict(document: dict[str, Any]) -> FakeQpu:
    assert document["__serializer__"].endswith("QPUSerializer")
    return FakeQpu(
        [
            FakeElement(
                uid=entry["__data__"]["uid"],
                parameters=SimpleNamespace(**entry["__data__"]["parameters"]),
            )
            for entry in document["__data__"]["quantum_elements"]
        ]
    )


def fake_api(lab: FakeLab) -> LabOneQApi:
    def from_descriptor(text: str, *, server_host: str, server_port: int, setup_name: str):
        setup = {"text": text, "host": server_host, "port": server_port, "name": setup_name}
        lab.device_setups.append(setup)
        return setup

    kinds = ("resonator_spectroscopy", "qubit_spectroscopy", "amplitude_rabi")
    kinds += ("lifetime_measurement", "ramsey")
    return LabOneQApi(
        device_setup_from_descriptor=from_descriptor,
        session_factory=lambda device_setup: FakeSession(lab, device_setup),
        qpu_from_dict=_qpu_from_dict,
        experiments={kind: FakeExperimentModule(kind, lab) for kind in kinds},
        experiment_options={kind: (lambda **kwargs: dict(kwargs)) for kind in kinds},
        versions="fake-laboneq 0.0",
    )


def request(experiment: str = "lifetime_measurement", qubit: str = "q0", **kwargs: Any):
    """Return a small valid request for ``experiment``."""
    sweeps = {
        "resonator_spectroscopy": np.linspace(7.095e9, 7.105e9, 11),
        "qubit_spectroscopy": np.linspace(4.995e9, 5.005e9, 11),
        "amplitude_rabi": np.linspace(0.0, 1.0, 11),
        "lifetime_measurement": np.linspace(0.0, 100e-6, 11),
        "ramsey": np.linspace(0.0, 10e-6, 21),
    }
    options = {"count": 16, **({"detuning": 1e6} if experiment == "ramsey" else {})}
    return ExperimentRequest(
        experiment=experiment,  # ty: ignore[invalid-argument-type]
        qubit=qubit,
        sweep=kwargs.pop("sweep", sweeps[experiment]),
        options=kwargs.pop("options", options),
        **kwargs,
    )
