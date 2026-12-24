"""QDash backend that runs native LabOne Q tune-up experiments, on hardware or in emulation.

The backend is database-only on the API side: chips live in MongoDB, and the worker reads the
device setup descriptor and the serialized QPU from the paths in ``backend_options``. ``laboneq``
and ``laboneq_applications`` are imported only when :meth:`LabOneQBackend.connect` builds the
default runner, so QDash can import this module and the API can list the tasks without the
``backend`` extra.

The runner behind the backend is pluggable: :class:`LabOneQBackend` takes an optional
``runner_factory``. The default, ``qdash_laboneq.backend.runtime.open_laboneq_runner``,
connects LabOne Q in the configured mode; the tests substitute an offline runner.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib import metadata
from typing import TYPE_CHECKING, Any, ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    BackendCapability,
    BaseBackend,
    ParameterExportCapability,
    SharedResourceCapability,
)
from qdash_laboneq.backend.config import LabOneQBackendOptions, Mode
from qdash_laboneq.backend.documents import LabOneQConfigError
from qdash_laboneq.backend.export import NativeLoader, QpuExporter, laboneq_native_loader
from qdash_laboneq.backend.preflight import LabOneQSetup, load_setup, resolve_element_uid
from qdash_laboneq.backend.session import (
    ExperimentRunner,
    LabOneQSession,
    SessionClosedError,
    SetupLease,
)

if TYPE_CHECKING:
    from qdash_laboneq.backend.qpu import QuantumElementView
    from qdash_laboneq.backend.session import AcquisitionResult, ExperimentRequest

RunnerFactory = Callable[[LabOneQBackendOptions, LabOneQSetup], ExperimentRunner]


@dataclass(frozen=True)
class LabOneQSetupCapability(SharedResourceCapability):
    """How the backend reaches and shares its LabOne Q setup.

    The shared-resource fields come from :class:`~qdash.plugin_sdk.SharedResourceCapability`:
    ``mode`` is ``hardware`` or ``emulation``; ``resource_keys`` are the resources the setup
    lease claims, the Data Server and each instrument in hardware mode and
    ``emulation/<name>`` alone in emulation, so emulation never waits for hardware runs;
    ``lock_scope`` is ``execution`` (claim per experiment) or ``session`` (claim per
    connection); ``lock_timeout_s`` is the longest wait for the setup lock; and
    ``cross_process`` says whether the claim is a shared lock file other processes honor.

    Attributes:
        setup_key: The Data Server and setup, for diagnostics (``emulation/<name>`` when
            emulated).
        run_timeout_s: Longest wait for one experiment.

    """

    setup_key: str = ""
    run_timeout_s: float = 0.0

    @property
    def lock_keys(self) -> tuple[str, ...]:
        """The resources the setup lease claims; the same as ``resource_keys``."""
        return self.resource_keys


@dataclass(frozen=True)
class LabOneQExportCapability(ParameterExportCapability):
    """Accepted parameters are exported into versioned serialized QPUs; never synced with Git.

    Attributes:
        backend: The backend whose exporter :meth:`create_params_updater` returns.

    """

    backend: LabOneQBackend | None = None

    @override
    def create_params_updater(self, chip_id: str | None = None) -> QpuExporter | None:
        """The backend's exporter, or ``None`` without ``export_dir``."""
        return None if self.backend is None else self.backend.create_params_updater(chip_id)


def _default_runner_factory(
    options: LabOneQBackendOptions, setup: LabOneQSetup
) -> ExperimentRunner:
    # runtime.py imports laboneq only inside load_laboneq_api, which raises an ImportError
    # naming the backend extra when it is missing.
    from qdash_laboneq.backend.runtime import open_laboneq_runner

    return open_laboneq_runner(options, setup)


class LabOneQBackend(BaseBackend):
    """Run native LabOne Q tune-up experiments for QDash tasks of the ``laboneq`` backend."""

    name: str = "laboneq"
    # Instance-independent capabilities; get_capabilities() adds what the options configure.
    capabilities: ClassVar[tuple[BackendCapability, ...]] = ()

    def __init__(
        self,
        config: Mapping[str, Any],
        *,
        runner_factory: RunnerFactory | None = None,
        native_loader: Callable[[], NativeLoader | None] = laboneq_native_loader,
    ) -> None:
        """Validate the session config's ``backend_options``; nothing connects yet.

        Raises:
            LabOneQConfigError: If an option is unknown, missing, or invalid for the mode.

        """
        self._config: dict[str, Any] = dict(config)
        self.options = LabOneQBackendOptions.from_mapping(self._config.get("backend_options") or {})
        self._runner_factory = runner_factory or _default_runner_factory
        self._native_loader = native_loader
        # Guards _session and _setup; LabOneQSession serializes the experiments themselves.
        self._lock = threading.RLock()
        self._session: LabOneQSession | None = None
        self._setup: LabOneQSetup | None = None

    @property
    def config(self) -> Mapping[str, Any]:
        """The session config this backend was created with."""
        return self._config

    @property
    def mode(self) -> Mode:
        """``hardware`` or ``emulation``, as the options set it."""
        return self.options.mode

    def preflight(self) -> LabOneQSetup:
        """Load and check the descriptor and the serialized QPU, once per connection.

        Raises:
            LabOneQConfigError: If a file is missing or malformed.
            PreflightError: If the configuration does not fit the mode or itself.

        """
        with self._lock:
            if self._setup is None:
                self._setup = load_setup(self.options)
            return self._setup

    def lock_keys(self) -> tuple[str, ...]:
        """Return the lock keys of the setup: its Data Server and each of its instruments."""
        instruments = self.preflight().descriptor.instruments
        return self.options.lock_keys(instrument.address for instrument in instruments.values())

    def _lease(self) -> SetupLease:
        return SetupLease(
            self.lock_keys(),
            timeout_s=self.options.lock_timeout_s,
            poll_interval_s=self.options.poll_interval_s,
            lock_dir=self.options.lock_dir,
        )

    @override
    def connect(self) -> None:
        """Run the preflight and open the LabOne Q session; idempotent.

        A session that a failed or timed-out run closed is replaced, so ``connect()`` always
        leaves the backend connected or raises.

        Raises:
            PreflightError: If the configuration fails preflight.
            SetupBusyError: If the ``session`` lock scope cannot claim the setup in time.
            ExperimentTimeoutError: If connecting takes longer than ``connect_timeout_s``.
            ImportError: If the default runner needs the ``backend`` extra.

        """
        with self._lock:
            if self._session is not None:
                if self._session.is_open:
                    return
                # A failed or timed-out run closed it; connect again from the files.
                self._session = None
                self._setup = None
            setup = self.preflight()
            factory = self._runner_factory
            session = LabOneQSession(
                setup_key=self.options.setup_key,
                runner_factory=lambda: factory(self.options, setup),
                lease_factory=self._lease,
                lock_scope=self.options.lock_scope,
                connect_timeout_s=self.options.connect_timeout_s,
                run_timeout_s=self.options.run_timeout_s,
            )
            try:
                session.open()
            except BaseException:
                # Read the files again on the next attempt; they may have been fixed.
                self._setup = None
                raise
            self._session = session

    @override
    def disconnect(self) -> None:
        """Close the LabOne Q session under the setup lease.

        Raises:
            SetupBusyError: If the ``execution`` scope cannot claim the setup in time; the
                backend then stays connected, so a later ``disconnect()`` can try again.

        """
        with self._lock:
            session = self._session
        if session is not None:
            session.close()
        with self._lock:
            if self._session is session:
                self._session = None
                self._setup = None

    @property
    @override
    def is_connected(self) -> bool:
        session = self._session
        return session is not None and session.is_open

    @override
    def version(self) -> str:
        session = self._session
        if session is not None:
            try:
                return session.version()
            except SessionClosedError:
                pass
        try:
            return f"laboneq {metadata.version('laboneq')} ({self.mode})"
        except metadata.PackageNotFoundError:
            return f"laboneq (not installed, {self.mode})"

    @override
    def get_instance(self) -> LabOneQSession:
        """Return the open LabOne Q session, connecting (or reconnecting) first when needed."""
        with self._lock:
            self.connect()
            if self._session is None:
                raise RuntimeError("The LabOne Q session failed to open")
            return self._session

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        """Return the class capabilities, the setup coordination, and the export when set."""
        capabilities: list[BackendCapability] = [
            *self.capabilities,
            LabOneQSetupCapability(
                mode=self.mode,
                setup_key=self.options.setup_key,
                resource_keys=self._capability_lock_keys(),
                lock_scope=self.options.lock_scope,
                lock_timeout_s=self.options.lock_timeout_s,
                run_timeout_s=self.options.run_timeout_s,
                cross_process=self.options.lock_dir is not None,
            ),
        ]
        if self.options.export_dir is not None:
            capabilities.append(LabOneQExportCapability(backend=self))
        return tuple(capabilities)

    def _capability_lock_keys(self) -> tuple[str, ...]:
        try:
            return self.lock_keys()
        except LabOneQConfigError:
            # Capabilities are listed even when the files are broken; preflight reports why.
            # Without the descriptor's instruments, the Data Server key alone still names
            # the shared resource.
            return self.options.lock_keys(())

    def resolve_qubit(self, qid: str) -> str:
        """Return the quantum element UID of QDash ``qid``, checking the tasks can drive it.

        Raises:
            LabOneQConfigError: If ``qid`` maps to no element, or the element is not a
                ``TunableTransmonQubit`` with drive, measure, and acquire signals.

        """
        qpu = self.preflight().qpu
        uid = resolve_element_uid(self.options, qpu, qid)
        qpu.require_transmon(uid)
        return uid

    def baseline(self, uid: str) -> QuantumElementView:
        """Return quantum element ``uid`` as the serialized QPU records it."""
        return self.preflight().qpu.element(uid)

    def run_experiment(self, request: ExperimentRequest) -> AcquisitionResult:
        """Run a task's experiment on the setup and return its acquisition.

        The backend owns everything around the experiment: the setup lock of the configured
        scope, the LabOne Q session, timeouts and cleanup, and, in emulation, the replay data.
        The task owns the experiment's parameters and the analysis.

        Raises:
            SetupBusyError: If the setup stays claimed too long.
            ExperimentTimeoutError: If the experiment takes longer than ``run_timeout_s``.

        """
        return self.get_instance().run(request)

    def calibration_data(self, qid: str) -> Mapping[str, Any]:
        """Return the stored calibration parameters of ``qid``, keyed by parameter name."""
        return self.get_qubit_calibration_data(qid)

    def create_params_updater(self, chip_id: str | None = None) -> QpuExporter | None:
        """Return the exporter of accepted parameters, or ``None`` without ``export_dir``."""
        del chip_id
        if self.options.export_dir is None:
            return None
        setup = self.preflight()
        return QpuExporter(
            self.options.export_dir,
            baseline=setup.qpu,
            mode=self.mode,
            resolve_uid=self.resolve_qubit,
            native_loader=self._native_loader(),
        )
