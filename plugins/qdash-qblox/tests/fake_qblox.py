"""Stand-ins for ``qblox_scheduler``, its ``HardwareAgent``, and the QCoDeS registry.

:func:`fake_qblox_module` returns a module object with the names the schedule builders and
the runtime use (``Schedule``, gates, ``linspace``, ``HardwareAgent``...). Its ``Schedule``
records what a builder adds, and its ``HardwareAgent`` mimics the real one where the backend
depends on it: a Cluster without an ``ip``, or any Cluster with
``create_dummy_connections=True``, comes up as a dummy, and ``run`` returns a dataset with
one ``S_21`` value per sweep point. A live Cluster answers from :class:`FakeLab`, a model with
different true values than the shipped replay data, so a test can tell live from replay.
"""

from __future__ import annotations

import contextlib
import enum
import math
import types
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Callable

LIVE_READOUT_OFFSET_HZ = -400e3
LIVE_QUBIT_OFFSET_HZ = 700e3
LIVE_PI_AMPLITUDE = 0.152
LIVE_T1_NS = 55_000.0
LIVE_T2_STAR_NS = 9_000.0


@dataclass
class Op:
    kind: str
    args: tuple[Any, ...]
    kwargs: dict[str, Any]


def _op(kind: str):
    def make(*args: Any, **kwargs: Any) -> Op:
        return Op(kind, args, kwargs)

    make.__name__ = kind
    return make


class DType(enum.Enum):
    NUMBER = "number"
    AMPLITUDE = "amplitude"
    TIME = "time"
    FREQUENCY = "frequency"


@dataclass(frozen=True)
class Domain:
    kind: str
    start: float
    stop: float
    num: int
    dtype: DType


@dataclass(frozen=True)
class Variable:
    domain: Domain


def linspace(start: float, stop: float, num: int, dtype: DType) -> Domain:
    return Domain("linspace", float(start), float(stop), int(num), dtype)


def arange(start: float, stop: float, step: float, dtype: DType) -> Domain:
    return Domain("arange", float(start), float(stop), int((stop - start) / step), dtype)


@dataclass
class Schedule:
    name: str
    operations: list[tuple[int, Op]] = field(default_factory=list)
    loops: list[Domain] = field(default_factory=list)
    _depth: int = 0

    def add(self, operation: Op, **_: Any) -> None:
        self.operations.append((self._depth, operation))

    @contextlib.contextmanager
    def loop(self, domain: Domain, **_: Any):
        self.loops.append(domain)
        self._depth += 1
        try:
            yield Variable(domain)
        finally:
            self._depth -= 1

    def ops(self, kind: str) -> list[Op]:
        return [op for _, op in self.operations if op.kind == kind]

    @property
    def sweep(self) -> Domain:
        return next(d for d in self.loops if d.kind == "linspace")

    @property
    def repetitions(self) -> int:
        return next(d for d in self.loops if d.kind == "arange").num

    def top_clocks(self) -> dict[str, float]:
        return {
            op.kwargs["clock"]: op.kwargs["frequency"]
            for depth, op in self.operations
            if depth == 0 and op.kind == "SetClockFrequency"
        }


@dataclass
class FakePorts:
    microwave: str
    readout: str


@dataclass
class FakeElement:
    name: str
    f01: float
    readout: float

    @property
    def ports(self) -> FakePorts:
        return FakePorts(f"{self.name}:mw", f"{self.name}:res")


class FakeQuantumDevice:
    def __init__(self, document: dict[str, Any]) -> None:
        self.document = document
        self.elements = {
            name: FakeElement(name, e["clock_freqs"]["f01"], e["clock_freqs"]["readout"])
            for name, e in document["elements"].items()
        }

    def get_element(self, name: str) -> FakeElement:
        return self.elements[name]


def _unregister(instrument: object) -> None:
    # QCoDeS removes a closed instrument from its registry by identity, never by name alone.
    for name, registered in list(REGISTRY.items()):
        if registered is instrument:
            del REGISTRY[name]


@dataclass(eq=False)
class FakeCluster:
    name: str
    is_dummy: bool
    closed: bool = False
    ip: str | None = None

    def close(self) -> None:
        self.closed = True
        _unregister(self)


@dataclass(eq=False)
class FakeClusterComponent:
    """Mimics ``ClusterComponent``: an instrument named ``ic_<name>`` holding its Cluster."""

    cluster: FakeCluster
    closed: bool = False

    @property
    def name(self) -> str:
        return f"ic_{self.cluster.name}"

    def close(self) -> None:
        self.closed = True
        _unregister(self)


class FakeCoordinator:
    # Called at the start of stop(), to make a driver's stop block.
    stop_hook: ClassVar[Callable[[], None] | None] = None

    def __init__(self) -> None:
        self.stops = 0
        self.closed = False

    def stop(self) -> None:
        hook = type(self).stop_hook
        if hook is not None:
            hook()
        self.stops += 1

    def close(self) -> None:
        self.closed = True


class FakeLab:
    """The physical response of a live Cluster's qubits, unlike the replay data's model."""

    def signal(self, schedule: Schedule, element: FakeElement) -> np.ndarray:
        sweep = schedule.sweep
        x = np.linspace(sweep.start, sweep.stop, sweep.num)
        ground, excited = complex(1e-3, 0), complex(0.2e-3, 0.5e-3)
        clocks = schedule.top_clocks()
        if schedule.name == "qblox.resonator_spectroscopy":
            dip = 1 / (1 + ((x - element.readout - LIVE_READOUT_OFFSET_HZ) / 300e3) ** 2)
            return 1e-3 * (1 - 0.7 * dip) + 0j
        if schedule.name == "qblox.qubit_spectroscopy":
            p = 0.5 / (1 + ((x - element.f01 - LIVE_QUBIT_OFFSET_HZ) / 250e3) ** 2)
        elif schedule.name == "qblox.rabi":
            p = 0.5 * (1 - np.cos(np.pi * x / LIVE_PI_AMPLITUDE))
        elif schedule.name == "qblox.t1":
            p = 0.9 * np.exp(-x * 1e9 / LIVE_T1_NS)
        elif schedule.name == "qblox.ramsey":
            drive = clocks.get(f"{element.name}.01", element.f01)
            detuning = drive - (element.f01 + LIVE_QUBIT_OFFSET_HZ)
            p = 0.5 * (1 - np.exp(-x * 1e9 / LIVE_T2_STAR_NS) * np.cos(2 * math.pi * detuning * x))
        else:
            raise ValueError(schedule.name)
        rng = np.random.default_rng(7)
        noise = 5e-6 * (rng.standard_normal(x.size) + 1j * rng.standard_normal(x.size))
        return ground + (excited - ground) * p + noise


class FakeHardwareAgent:
    """Mimics ``qblox_scheduler.HardwareAgent`` where the backend depends on it."""

    instances: ClassVar[list[FakeHardwareAgent]] = []
    connect_delay_s: float = 0.0
    # Called first in connect_clusters with the agent, to block or fail one attempt.
    connect_hook: Callable[[FakeHardwareAgent], None] | None = None
    fail_connect: Exception | None = None
    fail_run: BaseException | None = None
    force_dummy: bool = False
    force_live: bool = False

    def __init__(
        self,
        hardware_configuration: dict[str, Any],
        quantum_device_configuration: dict[str, Any],
        *,
        create_dummy_connections: bool = False,
        output_dir: str | None = None,
    ) -> None:
        self.hardware_configuration = hardware_configuration
        self.quantum_device = FakeQuantumDevice(quantum_device_configuration)
        self.create_dummy_connections = create_dummy_connections
        self.output_dir = output_dir
        self.instrument_coordinator = FakeCoordinator()
        # Like the HardwareAgent, keep the component made for each Cluster.
        self._clusters: dict[str, FakeClusterComponent] = {}
        self.runs: list[dict[str, Any]] = []
        self.lab = FakeLab()
        FakeHardwareAgent.instances.append(self)

    @property
    def components(self) -> dict[str, FakeClusterComponent]:
        """The agent's own Cluster components, keyed by the configured name."""
        return {name.split("_qdash_", 1)[0]: c for name, c in self._clusters.items()}

    @property
    def clusters(self) -> dict[str, FakeCluster]:
        """The agent's own Clusters, keyed by the configured name (without the session suffix)."""
        return {
            name.split("_qdash_", 1)[0]: component.cluster
            for name, component in self._clusters.items()
        }

    def connect_clusters(self) -> None:
        hook = type(self).connect_hook
        if hook is not None:
            hook(self)
        if self.connect_delay_s:
            import time

            time.sleep(self.connect_delay_s)
        if self.fail_connect is not None:
            raise self.fail_connect
        for name, description in self.hardware_configuration["hardware_description"].items():
            if description.get("instrument_type") != "Cluster":
                continue
            dummy = self.create_dummy_connections or description.get("ip") is None
            if self.force_dummy:
                dummy = True
            if self.force_live:
                dummy = False
            # Like find_or_create_instrument(recreate=True) and the HardwareAgent's
            # ClusterComponent handling: an instrument already registered under the name,
            # whoever owns it, is closed and replaced.
            for registered_name in (f"ic_{name}", name):
                existing = REGISTRY.get(registered_name)
                if existing is not None:
                    existing.close()
            cluster = FakeCluster(name, dummy, ip=description.get("ip"))
            component = FakeClusterComponent(cluster)
            self._clusters[name] = component
            REGISTRY[name] = cluster
            REGISTRY[component.name] = component

    def get_clusters(self) -> dict[str, FakeCluster]:
        return self.clusters

    def run(
        self,
        schedule: Schedule,
        *,
        timeout: int = 10,
        save_to_experiment: bool = True,
        save_snapshot: bool = True,
    ) -> dict[str, Any]:
        # Like InstrumentCoordinator.get_component(): the component is found by its global
        # QCoDeS name, whoever registered it last.
        components = []
        for name, description in self.hardware_configuration["hardware_description"].items():
            if description.get("instrument_type") != "Cluster":
                continue
            component = REGISTRY.get(f"ic_{name}")
            if not isinstance(component, FakeClusterComponent) or component.closed:
                raise KeyError(f"'{name}' was not added as a component to the coordinator")
            components.append(component)
        self.runs.append(
            {
                "schedule": schedule,
                "timeout": timeout,
                "save": save_to_experiment,
                "dispatched_to": [component.cluster for component in components],
            }
        )
        if self.fail_run is not None:
            raise self.fail_run
        [measure] = schedule.ops("Measure")
        element = self.quantum_device.get_element(measure.args[0])
        if any(component.cluster.is_dummy for component in components):
            values = np.zeros(schedule.sweep.num, dtype=complex)
        else:
            values = self.lab.signal(schedule, element)
        return {"S_21": types.SimpleNamespace(values=values)}


REGISTRY: dict[str, FakeCluster | FakeClusterComponent] = {}


class FakeInstrument:
    @staticmethod
    def exist(name: str) -> bool:
        return name in REGISTRY

    @staticmethod
    def find_instrument(name: str) -> FakeCluster | FakeClusterComponent:
        return REGISTRY[name]


def fake_qblox_module() -> types.ModuleType:
    module = types.ModuleType("qblox_scheduler")
    vars(module).update(
        Schedule=Schedule,
        DType=DType,
        linspace=linspace,
        arange=arange,
        HardwareAgent=FakeHardwareAgent,
    )
    for kind in ("SetClockFrequency", "Reset", "Measure", "X", "X90", "IdlePulse", "SquarePulse"):
        setattr(module, kind, _op(kind))
    return module


def fake_qcodes_modules() -> dict[str, types.ModuleType]:
    qcodes = types.ModuleType("qcodes")
    instrument = types.ModuleType("qcodes.instrument")
    vars(instrument).update(Instrument=FakeInstrument)
    vars(qcodes).update(instrument=instrument)
    return {"qcodes": qcodes, "qcodes.instrument": instrument}


def reset() -> None:
    FakeHardwareAgent.instances = []
    FakeHardwareAgent.connect_delay_s = 0.0
    FakeHardwareAgent.connect_hook = None
    FakeCoordinator.stop_hook = None
    FakeHardwareAgent.fail_connect = None
    FakeHardwareAgent.fail_run = None
    FakeHardwareAgent.force_dummy = False
    FakeHardwareAgent.force_live = False
    REGISTRY.clear()
