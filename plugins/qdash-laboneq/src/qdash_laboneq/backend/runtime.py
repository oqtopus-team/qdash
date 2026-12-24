"""Default runner: LabOne Q and laboneq-applications against a Data Server or the emulator.

The adapter imports this module only when it connects, and the module imports ``laboneq`` and
``laboneq_applications`` only inside :func:`load_laboneq_api`, so the runner can be tested with
doubles and without the ``backend`` extra. Both modes take the same path:

1. ``DeviceSetup.from_descriptor`` reads the descriptor text unchanged, bound to the Data
   Server in the options (the emulator's placeholder host in emulation).
2. ``laboneq.serializers.from_dict`` loads the serialized QPU.
3. ``Session.connect`` connects with ``do_emulation`` set from the mode, and nothing else.
4. Each request builds its experiment with the laboneq-applications ``create_experiment`` of
   its kind on a copy of the quantum element carrying the request's temporary parameters,
   then compiles and runs it, and reads the ``<uid>/result`` and ``<uid>/cal_trace/<state>``
   handles.

In ``hardware`` mode those handles are the measurement. In ``emulation`` mode the emulator's
handles are placeholders, so the runner keeps their shapes and handle names and takes the
values from the replay source, refusing values of another shape; the result records which
origin it has. There is no path from hardware mode to a replay source.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import threading
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

import numpy as np

from qdash_laboneq.backend.session import AcquisitionResult, ExperimentRequest
from qdash_laboneq.plugin import PLUGIN

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash_laboneq.backend.config import LabOneQBackendOptions
    from qdash_laboneq.backend.preflight import LabOneQSetup
    from qdash_laboneq.backend.replay import ReplaySource

MISSING_LABONEQ_MESSAGE: Final = (
    "The laboneq backend needs LabOne Q and laboneq-applications. Install the plugin with its "
    "backend extra into the QDash worker environment: "
    "`uv pip install -e 'plugins/qdash-laboneq[backend]'`."
)
# The options class each experiment's create_experiment accepts.
_OPTIONS_CLASSES: Final[dict[str, str]] = {
    "resonator_spectroscopy": "ResonatorSpectroscopyExperimentOptions",
    "qubit_spectroscopy": "QubitSpectroscopyExperimentOptions",
    "amplitude_rabi": "TuneupExperimentOptions",
    "lifetime_measurement": "TuneupExperimentOptions",
    "ramsey": "TuneupExperimentOptions",
}
_CAL_STATES: Final = ("g", "e", "f")


@dataclass(frozen=True)
class LabOneQApi:
    """The parts of LabOne Q the runner calls, gathered so tests can substitute doubles.

    Attributes:
        device_setup_from_descriptor: ``DeviceSetup.from_descriptor``.
        session_factory: Builds a ``Session`` for a device setup.
        qpu_from_dict: ``laboneq.serializers.from_dict``.
        experiments: Experiment kind to its laboneq-applications module.
        experiment_options: Experiment kind to its ``create_experiment`` options class.
        versions: The installed releases, for provenance.

    """

    device_setup_from_descriptor: Callable[..., Any]
    session_factory: Callable[[Any], Any]
    qpu_from_dict: Callable[[Any], Any]
    experiments: Mapping[str, Any]
    experiment_options: Mapping[str, Callable[..., Any]]
    versions: str


def _package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def load_laboneq_api() -> LabOneQApi:
    """Import LabOne Q and laboneq-applications.

    Raises:
        ImportError: If either is missing, naming the ``backend`` extra.

    """
    try:
        from laboneq import serializers
        from laboneq.simple import DeviceSetup, Session
        from laboneq_applications.experiments import options as experiment_options
    except ImportError as e:
        raise ImportError(MISSING_LABONEQ_MESSAGE) from e

    def session_factory(device_setup: Any) -> Any:
        # QDash owns the worker's logging; LabOne Q must not reconfigure it.
        return Session(device_setup, configure_logging=False)

    return LabOneQApi(
        device_setup_from_descriptor=DeviceSetup.from_descriptor,
        session_factory=session_factory,
        qpu_from_dict=serializers.from_dict,
        experiments={
            kind: importlib.import_module(f"laboneq_applications.experiments.{kind}")
            for kind in _OPTIONS_CLASSES
        },
        experiment_options={
            kind: getattr(experiment_options, name) for kind, name in _OPTIONS_CLASSES.items()
        },
        versions=(
            f"laboneq {_package_version('laboneq')}, "
            f"laboneq-applications {_package_version('laboneq-applications')}"
        ),
    )


def _handle_data(results: Any, handle: str) -> np.ndarray:
    return np.asarray(results.acquired_results[handle].data, dtype=np.complex128)


def _handle_axes(results: Any, handle: str) -> list[Any]:
    axis_name = getattr(results.acquired_results[handle], "axis_name", None)
    return list(axis_name) if axis_name is not None else []


class LabOneQRuntimeRunner:
    """Runs native tune-up experiments on one connected LabOne Q session."""

    def __init__(
        self,
        options: LabOneQBackendOptions,
        setup: LabOneQSetup,
        api: LabOneQApi,
        *,
        replay: ReplaySource | None,
    ) -> None:
        """Build the device setup and the QPU and connect in the configured mode.

        Raises:
            ValueError: If emulation has no replay source or hardware has one.

        """
        if options.is_emulation != (replay is not None):
            raise ValueError(
                "Emulation needs a replay source and hardware must not have one; the mode "
                "decides where data come from"
            )
        self.options = options
        self.setup = setup
        self._api = api
        self._replay = replay
        self._lock = threading.Lock()
        self.device_setup = api.device_setup_from_descriptor(
            setup.descriptor.text,
            server_host=options.bound_server_host,
            server_port=options.server_port,
            setup_name=options.setup_name,
        )
        self.qpu = api.qpu_from_dict(dict(setup.qpu.document))
        self._session = api.session_factory(self.device_setup)
        try:
            self._session.connect(
                do_emulation=options.is_emulation, timeout=options.connect_timeout_s
            )
        except BaseException:
            # A connect that fails part way may leave instrument connections open; nobody
            # else holds this Session, so close it here before reporting the failure.
            with suppress(Exception):
                self._session.disconnect()
            raise

    def _quantum_element(self, request: ExperimentRequest) -> Any:
        by_uid = {element.uid: element for element in self.qpu.quantum_elements}
        element = by_uid.get(request.qubit)
        if element is None:
            raise KeyError(f"The QPU has no quantum element {request.qubit!r}")
        if request.temporary_parameters:
            # A copy: the loaded baseline stays as the serialized QPU recorded it.
            return element.replace(**dict(request.temporary_parameters))
        return element

    def _experiment(self, request: ExperimentRequest, element: Any) -> Any:
        module = self._api.experiments[request.experiment]
        options = self._api.experiment_options[request.experiment](
            count=int(request.options.get("count", 1024))
        )
        # Each create_experiment takes one sweep per qubit: frequencies, amplitudes, or delays.
        sweep = [np.asarray(request.sweep, dtype=np.float64)]
        if request.experiment == "ramsey":
            return module.create_experiment(
                self.qpu,
                [element],
                sweep,
                detunings=[float(request.options.get("detuning", 0.0))],
                options=options,
            )
        return module.create_experiment(self.qpu, [element], sweep, options=options)

    def run(self, request: ExperimentRequest) -> AcquisitionResult:
        """Build, compile, and run ``request``, and read its result handles.

        Raises:
            KeyError: If the QPU has no such quantum element or a handle is missing.
            ValueError: If replayed values do not have the native acquisition's shape.

        """
        with self._lock:
            element = self._quantum_element(request)
            compiled = self._session.compile(self._experiment(request, element))
            results = self._session.run(compiled)
        uid = request.qubit
        result_handle = f"{uid}/result"
        native = _handle_data(results, result_handle)
        handles = {result_handle: _handle_axes(results, result_handle)}
        cal_states: list[str] = []
        native_traces: dict[str, complex] = {}
        for state in _CAL_STATES:
            handle = f"{uid}/cal_trace/{state}"
            if handle in results.acquired_results:
                cal_states.append(state)
                native_traces[state] = complex(_handle_data(results, handle).reshape(-1)[0])
                handles[handle] = _handle_axes(results, handle)
        metadata: dict[str, Any] = {
            "mode": self.options.mode,
            "setup": self.options.setup_key,
            "software": self.version(),
            "handles": handles,
            "temporary_parameters": dict(request.temporary_parameters),
            "count": int(request.options.get("count", 1024)),
        }
        if self._replay is None:
            return AcquisitionResult(
                request=request,
                data=native.reshape(request.points),
                origin="hardware",
                cal_traces=native_traces,
                metadata=metadata,
            )
        replay = self._replay.acquire(request, self.setup.qpu.element(uid), tuple(cal_states))
        if np.shape(replay.data) != native.shape:
            raise ValueError(
                f"Replay data for {request.name} on {uid} have shape {np.shape(replay.data)}; "
                f"the emulated acquisition has {native.shape}"
            )
        metadata.update(replay.metadata)
        metadata["emulator_placeholder"] = True
        return AcquisitionResult(
            request=request,
            data=np.asarray(replay.data).reshape(request.points),
            origin=replay.origin,
            cal_traces=replay.cal_traces,
            metadata=metadata,
        )

    def version(self) -> str:
        """Return the plugin and LabOne Q releases and the mode."""
        return f"qdash-laboneq {PLUGIN.version}, {self._api.versions}, {self.options.mode}"

    def abort(self) -> None:
        """Disconnect the session so a blocked compile or run stops talking to the setup."""
        with suppress(Exception):
            self._session.disconnect()

    def close(self) -> None:
        """Disconnect the LabOne Q session, after a compile or run in progress returns.

        The session calls this only when no run is in progress, or, after a timed-out run, on
        the helper thread once the abandoned run has returned, so it never holds up a caller.
        """
        with self._lock:
            self._session.disconnect()


def open_laboneq_runner(
    options: LabOneQBackendOptions,
    setup: LabOneQSetup,
    *,
    api: LabOneQApi | None = None,
) -> LabOneQRuntimeRunner:
    """Load LabOne Q and connect a runner in the configured mode.

    Raises:
        ImportError: If LabOne Q or laboneq-applications is not installed.

    """
    from qdash_laboneq.backend.replay import replay_source

    resolved = api if api is not None else load_laboneq_api()
    replay = (
        replay_source(options.replay_dir, options.replay_seed) if options.is_emulation else None
    )
    return LabOneQRuntimeRunner(options, setup, resolved, replay=replay)
