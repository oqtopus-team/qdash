"""QDash backend that runs native Qblox Scheduler schedules through the ``HardwareAgent``.

The backend is database-only on the API side: chips live in MongoDB, and the native
``hardware_config.json`` and ``quantum_device.json`` are read by the worker from the paths in
``backend_options``. ``qblox_scheduler`` is imported only when :meth:`QbloxBackend.connect`
builds the default runner, so QDash can import this module and the API can list the tasks
without the ``backend`` extra.

The mode is explicit (``backend_options.mode``) and fixed for the backend's lifetime:
``hardware`` acquires live and never replays, ``dummy`` replays and never touches an
instrument. The runner behind the backend is pluggable: :class:`QbloxBackend` takes an
optional ``runner_factory``; the default, :func:`qdash_qblox.backend.runtime.open_runner`,
builds the ``HardwareAgent``. The tests substitute fakes of the ``HardwareAgent``.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    BackendCapability,
    BaseBackend,
    BeforeTaskRunHook,
    SharedResourceCapability,
)
from qdash_qblox.backend.config import (
    Mode,
    NativeConfig,
    NativeConfigError,
    QbloxBackendOptions,
    load_native_config,
    preflight_problems,
    require_preflight,
    resolve_element_name,
)
from qdash_qblox.backend.export import QuantumDeviceExportCapability, QuantumDeviceExporter
from qdash_qblox.backend.runtime import package_version
from qdash_qblox.backend.session import (
    InstrumentLease,
    InstrumentSession,
    InstrumentSessionClosedError,
    ScheduleRunner,
)

if TYPE_CHECKING:
    from qdash_qblox.backend.session import MeasurementResult, ScheduleRequest

RunnerFactory = Callable[[QbloxBackendOptions, NativeConfig], ScheduleRunner]


@dataclass(frozen=True)
class SharedInstrumentCapability(SharedResourceCapability):
    """The backend coordinates with other users of the Qblox Clusters it drives.

    The shared-resource fields come from :class:`~qdash.plugin_sdk.SharedResourceCapability`:
    ``resource_keys`` holds the lock key of each physical Cluster claimed, its address in
    hardware mode (``ip-192.0.2.10``) and its name in dummy mode; ``mode`` is ``hardware``
    or ``dummy``; ``lock_scope`` is ``execution`` (claim per schedule) or ``session`` (per
    connection); ``lock_timeout_s`` is the longest wait for the instrument lock; and
    ``cross_process`` says whether the claim is a shared lock file other processes honor.

    Attributes:
        instrument_key: ``resource_keys`` comma-separated, for diagnostics.
        connect_timeout_s: Longest wait for the Clusters to connect.
        result_timeout_s: Longest wait for a schedule's acquisitions.

    """

    instrument_key: str = ""
    connect_timeout_s: float = 0.0
    result_timeout_s: float = 0.0


@dataclass(frozen=True)
class ElementPreflightHook(BeforeTaskRunHook):
    """Check a task's target against the native configuration just before it measures.

    Attributes:
        check: Raises if ``qid`` maps to no element, or its element fails the preflight.

    """

    check: Callable[[str], object] = field(default=lambda qid: None, compare=False)

    @override
    def before_task_run(self, task_name: str, qid: str) -> None:
        """Refuse the run when the target's element fails the preflight."""
        if qid and "-" not in qid:
            self.check(qid)


def _default_runner_factory(options: QbloxBackendOptions, config: NativeConfig) -> ScheduleRunner:
    # runtime.open_runner imports qblox_scheduler only when a schedule must execute, and
    # raises an ImportError naming the backend extra when it is missing.
    from qdash_qblox.backend.runtime import open_runner

    return open_runner(options, config)


class QbloxBackend(BaseBackend):
    """Run native Qblox Scheduler schedules for QDash tasks of the ``qblox`` backend."""

    name: str = "qblox"
    # Instance-independent capabilities; get_capabilities() adds what the options configure.
    capabilities: ClassVar[tuple[BackendCapability, ...]] = ()

    def __init__(
        self,
        config: Mapping[str, Any],
        *,
        runner_factory: RunnerFactory | None = None,
    ) -> None:
        """Validate the session config's ``backend_options``; nothing is read or connected yet.

        Raises:
            ValueError: If an option is unknown, missing, or invalid.

        """
        self._config: dict[str, Any] = dict(config)
        self.options = QbloxBackendOptions.from_mapping(self._config.get("backend_options") or {})
        self._runner_factory = runner_factory or _default_runner_factory
        # Guards _session and _native; InstrumentSession serializes the schedules themselves.
        self._lock = threading.RLock()
        self._session: InstrumentSession | None = None
        self._native: NativeConfig | None = None

    @property
    def config(self) -> Mapping[str, Any]:
        """The session config this backend was created with."""
        return self._config

    @property
    def mode(self) -> Mode:
        """``hardware`` or ``dummy``, as the options select."""
        return self.options.mode

    @property
    def native_config(self) -> NativeConfig:
        """The native configuration, read once and kept until :meth:`disconnect`.

        Raises:
            NativeConfigError: If a native file cannot be read.

        """
        with self._lock:
            if self._native is None:
                self._native = load_native_config(self.options)
            return self._native

    def preflight(self, qids: list[str] | None = None) -> list[str]:
        """Return the problems of the native configuration for ``qids`` (all elements if none).

        It reads the files but touches no instrument, so it is safe to run before deploying.
        """
        try:
            config = self.native_config
        except NativeConfigError as e:
            return [str(e), *e.problems]
        elements: list[str] | None = None
        problems: list[str] = []
        if qids is not None:
            elements = []
            for qid in qids:
                try:
                    elements.append(resolve_element_name(self.options, config, qid))
                except NativeConfigError as e:
                    problems.append(str(e))
        return [*problems, *preflight_problems(config, self.mode, elements)]

    def _lease_factory(self, keys: tuple[str, ...]) -> Callable[[], InstrumentLease]:
        def new_lease() -> InstrumentLease:
            return InstrumentLease(
                keys,
                timeout_s=self.options.lock_timeout_s,
                poll_interval_s=self.options.poll_interval_s,
                lock_dir=self.options.lock_dir,
            )

        return new_lease

    @override
    def connect(self) -> None:
        """Read and preflight the native configuration, then open the session; idempotent.

        Raises:
            NativeConfigError: If the configuration fails the preflight of the mode.
            InstrumentBusyError: If the instruments stay claimed by someone else.
            ImportError: If the default runner needs the ``backend`` extra.

        """
        with self._lock:
            if self._session is not None:
                return
            try:
                config = self.native_config
                # The HardwareAgent loads every element, so every element the deployment
                # uses must pass before an instrument is touched; each task checks its own
                # element again before it runs.
                require_preflight(config, self.mode, elements=self._configured_elements(config))
                factory = self._runner_factory
                keys = config.lock_keys(self.mode)
                session = InstrumentSession(
                    key=",".join(keys),
                    runner_factory=lambda: factory(self.options, config),
                    lease_factory=self._lease_factory(keys),
                    lock_scope=self.options.lock_scope,
                )
                session.open()
            except BaseException:
                # Read the files again on the next attempt; they may have been fixed.
                self._native = None
                raise
            self._session = session

    def _configured_elements(self, config: NativeConfig) -> tuple[str, ...]:
        """The elements the ``qubit_map`` names, or every element of the quantum device."""
        if self.options.qubit_map:
            return tuple(dict.fromkeys(self.options.qubit_map.values()))
        return config.element_names

    @override
    def disconnect(self) -> None:
        """Close the session, waiting for another holder of the instruments to finish.

        Raises:
            InstrumentBusyError: If the instruments stay claimed for the whole lock timeout;
                the backend then stays connected, and disconnecting can be tried again.

        """
        with self._lock:
            session = self._session
            if session is not None:
                session.close()
            self._session = None
            self._native = None

    @property
    @override
    def is_connected(self) -> bool:
        return self._session is not None

    @override
    def version(self) -> str:
        session = self._session
        if session is not None:
            try:
                return session.version()
            except InstrumentSessionClosedError:
                pass
        return f"qblox-scheduler {package_version('qblox-scheduler')} ({self.mode} mode)"

    @override
    def get_instance(self) -> InstrumentSession:
        """Return the open session, connecting first when needed."""
        with self._lock:
            self.connect()
            if self._session is None:
                raise RuntimeError("The Qblox instrument session failed to open")
            return self._session

    def _resource_keys(self) -> tuple[str, ...]:
        try:
            return tuple(self.native_config.lock_keys(self.mode))
        except NativeConfigError:
            # Capabilities are listed even when the configuration is broken; preflight
            # reports why.
            return ()

    def _exporter(self) -> QuantumDeviceExporter:
        target = self.options.quantum_device_export
        if target is None:
            raise RuntimeError("backend_options.quantum_device_export is not set")
        return QuantumDeviceExporter(
            source=self.options.quantum_device,
            target=Path(target),
            element_of=self.resolve_element_name,
            mode=self.mode,
        )

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        """Return the instrument coordination, the element preflight, and any export.

        The export capability appears only when ``quantum_device_export`` is set, so by
        default QDash never writes a native file.
        """
        resource_keys = self._resource_keys()
        capabilities: list[BackendCapability] = [
            *self.capabilities,
            SharedInstrumentCapability(
                resource_keys=resource_keys,
                instrument_key=",".join(resource_keys) or "unreadable-hardware-config",
                mode=self.mode,
                lock_scope=self.options.lock_scope,
                lock_timeout_s=self.options.lock_timeout_s,
                connect_timeout_s=self.options.connect_timeout_s,
                result_timeout_s=self.options.result_timeout_s,
                cross_process=self.options.lock_dir is not None,
            ),
            ElementPreflightHook(check=self.resolve_element),
        ]
        if self.options.quantum_device_export is not None:
            capabilities.append(
                QuantumDeviceExportCapability(
                    target=self.options.quantum_device_export,
                    exporter_factory=self._exporter,
                )
            )
        return tuple(capabilities)

    def resolve_element_name(self, qid: str) -> str:
        """Return the device-element name of ``qid`` without checking the element.

        Raises:
            NativeConfigError: If ``qid`` maps to no element.

        """
        return resolve_element_name(self.options, self.native_config, qid)

    def resolve_element(self, qid: str) -> str:
        """Return the device element of ``qid``, after checking it passes the preflight.

        Raises:
            NativeConfigError: If ``qid`` maps to no element, or the element lacks a setting
                the tasks read or is not wired.

        """
        config = self.native_config
        name = resolve_element_name(self.options, config, qid)
        require_preflight(config, self.mode, [name])
        return name

    def run_schedule(self, request: ScheduleRequest) -> MeasurementResult:
        """Run a task's native schedule and return its averaged signal and provenance.

        The backend owns everything around the schedule: the instrument lock of the
        configured scope, the ``HardwareAgent``, the timeouts, and stopping the instruments
        when a run fails or is cancelled. The task owns the schedule itself.
        """
        return self.get_instance().run(request)

    def calibration_data(self, qid: str) -> Mapping[str, Any]:
        """Return the stored calibration parameters of ``qid``, keyed by parameter name."""
        return self.get_qubit_calibration_data(qid)


__all__ = [
    "ElementPreflightHook",
    "QbloxBackend",
    "RunnerFactory",
    "SharedInstrumentCapability",
]
