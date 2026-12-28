"""The runners that execute schedule requests: Qblox's ``HardwareAgent``, and replay alone.

:func:`open_runner` builds the runner the options call for:

- ``mode: hardware`` builds a ``HardwareAgent`` from the native hardware configuration and
  quantum device, connects the Clusters at the addresses the configuration names, and
  refuses to continue if any of them came up as a dummy, which the ``HardwareAgent`` does on
  its own for a Cluster without an address. Each request runs its native schedule and
  returns the acquired signal as a ``live`` result. Nothing in this path reads replay data.
- ``mode: dummy`` with ``dummy_cluster: true`` (the default) builds the ``HardwareAgent``
  with ``create_dummy_connections=True``, so the same native schedule compiles and executes
  on dummy Clusters, then serves the matching replay dataset as a ``replay`` result. The
  dummy Cluster's own acquisitions carry no signal and are discarded.
- ``mode: dummy`` with ``dummy_cluster: false`` serves replay datasets without running
  anything from ``qblox_scheduler``; the provenance records that no schedule executed.

``qblox_scheduler`` and the device-element modules are imported only inside
:func:`open_runner`, so this module imports without the ``worker`` extra.
"""

from __future__ import annotations

import copy
import math
import threading
import uuid
from collections.abc import Mapping
from contextlib import suppress
from importlib import import_module, metadata
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Self

import numpy as np

from qdash_qblox.backend.config import NativeConfig, NativeConfigError, QbloxBackendOptions
from qdash_qblox.backend.replay import BUNDLED_REPLAY_DIR, ReplayStore
from qdash_qblox.backend.session import (
    AbandonedCallError,
    MeasurementResult,
    ScheduleRequest,
    ScheduleRunner,
    abandoned_call,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import TracebackType

MISSING_QBLOX_MESSAGE: Final = (
    "The qblox backend needs qblox-scheduler to run schedules. Install the plugin with its "
    "worker extra into the QDash worker environment: "
    "`uv pip install -e 'plugins/qdash-qblox[worker]'`."
)


class HardwareModeError(RuntimeError):
    """Hardware mode found a dummy Cluster, so it refuses to acquire anything."""


class DummyModeError(RuntimeError):
    """Dummy mode found a Cluster connected to an instrument, so it refuses to run."""


class AcquisitionError(RuntimeError):
    """The ``HardwareAgent`` returned no usable acquisition for a request."""


def package_version(name: str) -> str:
    """Return the installed version of distribution ``name``, or ``not installed``."""
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return "not installed"


class _CaptureError:
    """Keep whatever the ``with`` body raises, ``BaseException`` included, in ``error``.

    A helper thread runs its work under it, so the thread that waits can raise the error
    itself instead of ``threading.excepthook`` printing it.
    """

    def __init__(self) -> None:
        self.error: BaseException | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        self.error = exc
        return True


def call_with_timeout(
    function: Callable[[], Any],
    timeout_s: float,
    what: str,
    *,
    on_late: Callable[[], object] | None = None,
) -> Any:
    """Return ``function()``, or raise :class:`AbandonedCallError` if it runs too long.

    The call runs on a daemon thread, so a hung connection cannot block the worker. The
    thread cannot be stopped, so on a timeout the call is abandoned, not cancelled: it may
    still finish and open what the caller has already cleaned up. When it does, ``on_late``
    runs on that thread to close what it created, and only then do the callbacks handed to
    :meth:`AbandonedCallError.hand_off` run, such as releasing the instrument lease. Exactly
    one side decides under one lock: either the caller sees the result, or the call is
    abandoned, ``on_late`` runs once, and every handed-off callback runs once.

    An interrupt that stops the wait (``KeyboardInterrupt``) abandons the call the same way
    and is re-raised as itself, its cause the :class:`AbandonedCallError` (see
    ``abandoned_call``), so the instruments stay claimed until the thread is done.

    Raises:
        AbandonedCallError: If the call does not finish in time.

    """
    values: list[Any] = []
    captured = _CaptureError()
    guard = threading.Lock()
    finished = threading.Event()
    abandoned = threading.Event()
    cleaned_up = threading.Event()
    deferred: list[Callable[[], object]] = []

    def target() -> None:
        try:
            with captured:  # Re-raised in the caller's thread.
                values.append(function())
        finally:
            with guard:
                finished.set()
                late = abandoned.is_set()
            if late:
                if on_late is not None:
                    with suppress(Exception):
                        on_late()
                with guard:
                    cleaned_up.set()
                    pending = list(deferred)
                    deferred.clear()
                for callback in pending:
                    with suppress(Exception):
                        callback()

    def hand_off(callback: Callable[[], object]) -> None:
        with guard:
            if not cleaned_up.is_set():
                deferred.append(callback)
                return
        callback()

    def abandon(reason: str) -> AbandonedCallError | None:
        with guard:
            if finished.is_set():
                return None
            abandoned.set()
        return AbandonedCallError(
            f"{reason} waiting to {what}; the instruments stay claimed until the abandoned "
            "attempt finishes and is cleaned up",
            hand_off,
        )

    thread = threading.Thread(target=target, name=f"qdash-qblox-{what}", daemon=True)
    thread.start()
    try:
        thread.join(timeout_s)
    except BaseException as interrupt:
        error = abandon("Interrupted")
        if error is None:
            raise
        raise interrupt from error
    error = abandon(f"Timed out after {timeout_s:.1f} s")
    if error is not None:
        raise error
    if captured.error is not None:
        raise captured.error
    return values[0]


def extract_signal(dataset: Any, request: ScheduleRequest) -> np.ndarray:
    """Return the averaged complex signal of ``request`` from a ``HardwareAgent`` dataset.

    The ``HardwareAgent`` averages acquisitions with equal coordinates, so the variable
    under the request's acquisition label holds one value per sweep point. A dataset that
    kept every repetition is averaged here.

    Raises:
        AcquisitionError: If the label is missing or its size does not fit the sweep.

    """
    try:
        variable = dataset[request.acq_label]
    except (KeyError, TypeError) as e:
        raise AcquisitionError(
            f"Schedule {request.name} returned no acquisition {request.acq_label!r}"
        ) from e
    values = np.asarray(getattr(variable, "values", variable), dtype=np.complex128)
    points = request.points
    if values.size == points:
        return values.ravel()
    if values.size and values.size % points == 0:
        return values.reshape(-1, points).mean(axis=0)
    raise AcquisitionError(
        f"Schedule {request.name} returned {values.size} acquisitions for a sweep of "
        f"{points} points"
    )


def replay_store(options: QbloxBackendOptions) -> ReplayStore:
    """Return the replay datasets the dummy mode serves."""
    return ReplayStore(
        Path(options.replay_dir).expanduser()
        if options.replay_dir is not None
        else BUNDLED_REPLAY_DIR
    )


class ReplayOnlyRunner:
    """Dummy mode without a dummy Cluster: replay datasets, and nothing executed."""

    def __init__(self, store: ReplayStore) -> None:
        """Serve the datasets of ``store``."""
        self.store = store

    def run(self, request: ScheduleRequest) -> MeasurementResult:
        """Return the replay dataset recorded for exactly ``request``."""
        dataset = self.store.lookup(request)
        return MeasurementResult(
            request=request,
            signal=dataset.signal,
            origin="replay",
            provenance={
                "mode": "dummy",
                "schedule_executed": False,
                **self.store.provenance(dataset, request),
            },
        )

    def version(self) -> str:
        """Describe the runner."""
        return "qdash-qblox replay (no qblox-scheduler execution)"

    def close(self) -> None:
        """Nothing to release."""


class HardwareAgentRunner:
    """Run native schedules through a connected ``HardwareAgent``.

    In hardware mode the acquired signal is the result. In dummy mode the schedule runs on
    dummy Clusters and the result is the matching replay dataset.
    """

    def __init__(
        self,
        agent: Any,
        options: QbloxBackendOptions,
        *,
        store: ReplayStore | None = None,
        versions: dict[str, str] | None = None,
    ) -> None:
        """Drive the connected ``agent``; ``store`` is required in dummy mode.

        Raises:
            ValueError: If dummy mode has no replay store.

        """
        if options.mode == "dummy" and store is None:
            raise ValueError("Dummy mode needs a replay store")
        self.agent = agent
        self.options = options
        self.store = store if options.mode == "dummy" else None
        self.versions = dict(versions or {})
        self._timeout_s = max(1, math.ceil(options.result_timeout_s))

    def run(self, request: ScheduleRequest) -> MeasurementResult:
        """Run the request's schedule; stop the instruments if it fails or is cancelled.

        Raises:
            ReplayError: In dummy mode, before anything runs, if no dataset matches.
            AcquisitionError: If the acquisitions do not fit the sweep.
            TimeoutError: If the acquisitions do not arrive within ``result_timeout_s``.

        """
        # Look the replay up before executing, so a mismatch fails without running anything.
        dataset = None if self.store is None else self.store.lookup(request)
        element = self.agent.quantum_device.get_element(request.element)
        schedule = request.build(element)
        save = self.options.output_dir is not None
        try:
            acquired = self.agent.run(
                schedule,
                timeout=self._timeout_s,
                save_to_experiment=save,
                save_snapshot=save,
            )
        except BaseException:
            self.stop()
            raise
        provenance: dict[str, Any] = {
            "mode": self.options.mode,
            "schedule_executed": True,
            "result_timeout_s": self._timeout_s,
            **self.versions,
        }
        if dataset is None or self.store is None:
            return MeasurementResult(
                request=request,
                signal=extract_signal(acquired, request),
                origin="live",
                provenance=provenance,
            )
        return MeasurementResult(
            request=request,
            signal=dataset.signal,
            origin="replay",
            provenance={**provenance, **self.store.provenance(dataset, request)},
        )

    def stop(self) -> None:
        """Stop every sequencer the instrument coordinator started; never raises."""
        with suppress(Exception):
            self.agent.instrument_coordinator.stop()

    def version(self) -> str:
        """Describe the software stack and the mode."""
        stack = ", ".join(f"{name} {value}" for name, value in sorted(self.versions.items()))
        return f"{stack} ({self.options.mode} mode)"

    def close(self) -> None:
        """Stop the sequencers, then close the Clusters and the coordinator; never raises."""
        close_agent(self.agent)


def owned_instruments(agent: Any) -> list[Any]:
    """Return the QCoDeS instruments ``agent`` itself created, never one found by name.

    The ``HardwareAgent`` keeps the instrument-coordinator component it made for each
    Cluster (``ClusterComponent``, itself an instrument named ``ic_<name>``) in
    ``_clusters``, and each component holds the exact Cluster instance it wraps. Closing
    those objects closes only this agent's connections: QCoDeS removes an instrument from
    its registry by identity, so another connection that registered the same name keeps
    its instrument. ``get_clusters()`` is not used, because on an agent with no Clusters it
    starts connecting. A Cluster the agent created but never stored (a connection that
    failed part way) is not reachable here and is left to the next connection, which
    recreates it.
    """
    components = vars(agent).get("_clusters")
    if not isinstance(components, Mapping):
        return []
    owned: list[Any] = []
    for component in components.values():
        owned.append(component)
        cluster = getattr(component, "cluster", None)
        if cluster is not None and cluster is not component:
            owned.append(cluster)
    return owned


def close_agent(agent: Any) -> None:
    """Stop the sequencers, close the agent's Clusters and its coordinator; never raises.

    Only the instruments ``agent`` created are closed (:func:`owned_instruments`), so
    closing an abandoned or failed attempt never reaches a Cluster another connection
    holds under the same name. Every caller holds the instrument lease, so stopping the
    agent's own coordinator never interrupts another holder's schedule.
    """
    with suppress(Exception):
        agent.instrument_coordinator.stop()
    for instrument in owned_instruments(agent):
        with suppress(Exception):
            instrument.close()
    with suppress(Exception):
        agent.instrument_coordinator.close()


def import_element_modules(options: QbloxBackendOptions) -> None:
    """Import the modules that register the quantum device's element types.

    Raises:
        ImportError: Naming the option, if a module is missing.

    """
    for module in options.device_element_modules:
        try:
            import_module(module)
        except ImportError as e:
            raise ImportError(
                f"Cannot import {module!r} from backend_options.device_element_modules: {e}. "
                "It defines the device element classes (such as BasicTransmonElement) the "
                "quantum device names; install it in the worker or list the module that "
                "defines them."
            ) from e


def session_hardware_config(
    config: NativeConfig, suffix: str | None = None
) -> tuple[dict[str, Any], dict[str, str]]:
    """Return a copy of the hardware configuration whose Clusters have connection-unique names.

    QCoDeS keeps one instrument per name in a process, the ``HardwareAgent`` recreates (closes
    and replaces) a Cluster that already exists under its name, and the instrument
    coordinator dispatches to components by name. Two connections in one worker that both
    call a Cluster ``cluster0``, at different addresses, would therefore replace each other's
    instruments although they hold different locks. Each connection renames its Clusters to
    ``<name>_qdash_<suffix>``: the ``hardware_description`` keys, every ``<name>.…`` endpoint
    of the connectivity, and every ``<name>.module…`` reference elsewhere. The native file
    and the backend's own view keep the configured names; returns the copy and the map from
    each configured name to its connection name.
    """
    unique = suffix if suffix is not None else uuid.uuid4().hex[:10]
    names = {cluster.name: f"{cluster.name}_qdash_{unique}" for cluster in config.clusters()}

    def rename(value: Any, prefixes: tuple[str, ...]) -> Any:
        if isinstance(value, str):
            for old, new in names.items():
                for prefix in prefixes:
                    if value.startswith(f"{old}{prefix}"):
                        return f"{new}{value[len(old) :]}"
            return value
        if isinstance(value, Mapping):
            return {rename(key, prefixes): rename(item, prefixes) for key, item in value.items()}
        # Inline configurations may give edges and fan-out targets as tuples.
        if isinstance(value, tuple):
            return tuple(rename(item, prefixes) for item in value)
        if isinstance(value, list):
            return [rename(item, prefixes) for item in value]
        return value

    document = copy.deepcopy(dict(config.hardware_config))
    for section, value in list(document.items()):
        if section == "hardware_description" and isinstance(value, Mapping):
            document[section] = {names.get(key, key): item for key, item in value.items()}
        elif section == "connectivity":
            document[section] = rename(value, (".",))
        elif section != "config_type":
            document[section] = rename(value, (".module",))
    return document, names


def check_cluster_kinds(
    agent: Any, options: QbloxBackendOptions, names: Mapping[str, str] | None = None
) -> dict[str, bool]:
    """Return each Cluster's ``is_dummy`` flag after checking it suits the mode.

    ``names`` maps configured Cluster names to the connection's (see
    :func:`session_hardware_config`); the result and the errors use the configured names.

    Raises:
        HardwareModeError: In hardware mode, if any Cluster is a dummy.
        DummyModeError: In dummy mode, if any Cluster is connected to an instrument.

    """
    configured = {new: old for old, new in (names or {}).items()}
    kinds = {
        configured.get(str(name), str(name)): bool(cluster.is_dummy)
        for name, cluster in agent.get_clusters().items()
    }
    if options.mode == "hardware":
        dummies = sorted(name for name, is_dummy in kinds.items() if is_dummy)
        if dummies:
            raise HardwareModeError(
                f"Hardware mode connected {', '.join(dummies)} as dummy Clusters. It never "
                "falls back to dummy acquisition; set each Cluster's ip in the hardware "
                "configuration, or select mode 'dummy' explicitly."
            )
    else:
        live = sorted(name for name, is_dummy in kinds.items() if not is_dummy)
        if live:
            raise DummyModeError(
                f"Dummy mode connected {', '.join(live)} to an instrument; it must never "
                "touch hardware"
            )
    return kinds


def build_hardware_agent(
    options: QbloxBackendOptions, config: NativeConfig, agent_class: Any
) -> Any:
    """Construct and connect a ``HardwareAgent`` for ``options.mode``, checking the Clusters.

    The native documents are passed as deep copies, so the agent never changes the backend's
    view of them, and the Clusters get connection-unique instrument names
    (:func:`session_hardware_config`), so no other connection in the worker can replace them.

    Raises:
        TimeoutError: If the Clusters do not connect within ``connect_timeout_s``.
        HardwareModeError: In hardware mode, if a Cluster came up as a dummy.
        DummyModeError: In dummy mode, if a Cluster came up connected.
        NativeConfigError: If an element of the configuration is missing from the agent.

    """
    hardware, names = session_hardware_config(config)
    agent = agent_class(
        hardware,
        copy.deepcopy(dict(config.quantum_device)),
        create_dummy_connections=options.mode == "dummy",
        output_dir=options.output_dir,
    )
    try:
        call_with_timeout(
            agent.connect_clusters,
            options.connect_timeout_s,
            "connect the Qblox Clusters",
            # An abandoned connection is cleaned up on its own thread once it returns, not
            # here: stop() and close() may block as long as the connection did, and the
            # caller must get control back within connect_timeout_s. The session keeps the
            # instrument lease until this cleanup has run (AbandonedCallError).
            on_late=lambda: close_agent(agent),
        )
        check_cluster_kinds(agent, options, names)
        for name in config.element_names:
            try:
                agent.quantum_device.get_element(name)
            except Exception as e:
                raise NativeConfigError(
                    f"The HardwareAgent's quantum device has no element {name!r}"
                ) from e
    except BaseException as e:
        if abandoned_call(e) is None:
            close_agent(agent)
        raise
    return agent


def open_runner(options: QbloxBackendOptions, config: NativeConfig) -> ScheduleRunner:
    """Return the runner ``options`` call for, connected and checked.

    Raises:
        ImportError: If ``qblox_scheduler`` or a device-element module is missing.
        TimeoutError: If the Clusters do not connect in time.
        HardwareModeError: In hardware mode, if a Cluster came up as a dummy.
        DummyModeError: In dummy mode, if a Cluster came up connected.

    """
    if options.mode == "dummy" and not options.dummy_cluster:
        return ReplayOnlyRunner(replay_store(options))
    try:
        from qblox_scheduler import HardwareAgent
    except ImportError as e:
        raise ImportError(MISSING_QBLOX_MESSAGE) from e
    import_element_modules(options)
    agent = build_hardware_agent(options, config, HardwareAgent)
    versions = {
        "qblox-scheduler": package_version("qblox-scheduler"),
        "qblox-instruments": package_version("qblox-instruments"),
    }
    store = replay_store(options) if options.mode == "dummy" else None
    return HardwareAgentRunner(
        agent,
        options,
        store=store,
        versions=versions,
    )


__all__ = [
    "MISSING_QBLOX_MESSAGE",
    "AcquisitionError",
    "DummyModeError",
    "HardwareAgentRunner",
    "HardwareModeError",
    "ReplayOnlyRunner",
    "build_hardware_agent",
    "call_with_timeout",
    "check_cluster_kinds",
    "close_agent",
    "extract_signal",
    "import_element_modules",
    "open_runner",
    "owned_instruments",
    "package_version",
    "replay_store",
    "session_hardware_config",
]
