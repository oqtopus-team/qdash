"""QDash backend that runs native QUA programs on a shared Quantum Machines cluster.

The backend is database-only: chips live in MongoDB, and the QuAM state and wiring are read
from the paths in ``backend_options``. ``qm`` and ``quam`` are imported only when
:meth:`QMBackend.connect` builds the default runner, so QDash can import this module and the
API can list the tasks without the ``worker`` extra installed.

The runner behind the backend is pluggable: :class:`QMBackend` takes an optional
``runner_factory``. The default, ``qdash_qm.backend.runtime.open_qm_runner``, connects to the
Quantum Machines Manager; the tests substitute an offline runner that synthesizes data.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib import metadata
from typing import TYPE_CHECKING, Any, ClassVar, Final, Protocol

from typing_extensions import override

from qdash.plugin_sdk import (
    BackendCapability,
    BaseBackend,
    BatchCapability,
    SharedResourceCapability,
)
from qdash_qm.backend.config import (
    ClusterTarget,
    QMBackendOptions,
    QuamState,
    QuamStateError,
    load_quam_state,
    resolve_cluster_target,
    resolve_qubit_name,
)
from qdash_qm.backend.session import (
    ClusterLease,
    ClusterSession,
    ClusterSessionClosedError,
    ProgramRunner,
)
from qdash_qm.backend.wiring import quam_wiring_ir

if TYPE_CHECKING:
    from qdash.plugin_sdk import TargetPlanKind, TargetPlanner, WiringIR
    from qdash_qm.backend.session import QuaBatchRequest, QuaProgramRequest, QuaProgramResult

MISSING_QM_MESSAGE: Final = (
    "The qm backend needs the QM Python SDK (qm-qua) and QuAM. Install the plugin with its "
    "worker extra into the QDash worker environment: "
    "`uv pip install -e 'plugins/qdash-qm[worker]'`."
)

RunnerFactory = Callable[[QMBackendOptions, QuamState], ProgramRunner]


@dataclass(frozen=True)
class SharedClusterCapability(SharedResourceCapability):
    """The backend coordinates with other users of a shared Quantum Machines cluster.

    The shared-resource fields come from :class:`~qdash.plugin_sdk.SharedResourceCapability`:
    ``resource_keys`` holds ``cluster_key`` when it is set; ``lock_scope`` is ``execution``
    (claim per program) or ``session`` (claim per connection); ``lock_timeout_s`` is the
    longest wait for the cluster lock; and ``cross_process`` says whether the claim is a
    shared lock file other processes honor, rather than only an in-process lock. The backend
    has one mode, so ``mode`` stays empty.

    Attributes:
        cluster_key: The cluster the backend addresses (``host:port/cluster``), resolved from
            the options and the QuAM ``network`` section exactly as the runtime connects.
        queue_timeout_s: Longest wait for the QM queue and controller ports.

    """

    cluster_key: str = ""
    queue_timeout_s: float = 0.0


class _WiringLoader(Protocol):
    def __call__(self, chip_id: str) -> WiringIR | None: ...


def _no_wiring(chip_id: str) -> WiringIR | None:
    return None


class _QuamWiring:
    """``QMBackend.load_wiring_ir``: the QuAM wiring of the backend it is read from.

    The wiring lives in a backend's options, so the class alone describes none, as
    ``BaseBackend.load_wiring_ir`` does, while a backend instance describes its QuAM
    state's wiring. QDash asks the backend instance it plans with.
    """

    def __get__(self, backend: QMBackend | None, owner: type[QMBackend]) -> _WiringLoader:
        return _no_wiring if backend is None else backend.quam_wiring_ir


def _default_runner_factory(options: QMBackendOptions, state: QuamState) -> ProgramRunner:
    # runtime.py imports qm and quam only inside open_qm_runner, which raises an ImportError
    # naming the worker extra when they are missing.
    from qdash_qm.backend.runtime import open_qm_runner

    return open_qm_runner(options, state)


class QMBackend(BaseBackend):
    """Run QUA calibration programs for QDash tasks of the ``qm`` backend."""

    name: str = "qm"
    # Instance-independent capabilities; get_capabilities() adds the batching and the
    # cluster coordination this instance's options and QuAM state configure.
    capabilities: ClassVar[tuple[BackendCapability, ...]] = ()
    load_wiring_ir = _QuamWiring()

    def __init__(
        self,
        config: Mapping[str, Any],
        *,
        runner_factory: RunnerFactory | None = None,
    ) -> None:
        """Validate the session config's ``backend_options``; nothing connects yet.

        Raises:
            ValueError: If an option is unknown or invalid.

        """
        self._config: dict[str, Any] = dict(config)
        self.options = QMBackendOptions.from_mapping(self._config.get("backend_options") or {})
        self._runner_factory = runner_factory or _default_runner_factory
        # Guards _session and _resolved; ClusterSession serializes the programs themselves.
        self._lock = threading.RLock()
        self._session: ClusterSession | None = None
        # The loaded QuAM state and the cluster it resolves to, kept until disconnect().
        self._resolved: tuple[QuamState, ClusterTarget] | None = None

    @override
    @classmethod
    def default_target_planner(cls, kind: TargetPlanKind) -> TargetPlanner | None:
        """``qm-cluster`` for every step it plans: the cluster has no MUX to order by, so it
        only hints which targets share a QUA program."""
        # Imported here, so building the backend never loads the planner module.
        from qdash_qm.schedulers import QMTargetPlanner

        planner = QMTargetPlanner()
        return planner if kind in planner.supported_kinds else None

    def quam_wiring_ir(self, chip_id: str) -> WiringIR | None:
        """The controller ports of each qubit of this backend's QuAM wiring, as a
        ``WiringIR`` (see :mod:`qdash_qm.backend.wiring`).

        ``None`` for a chip other than the backend's own, or a state without wiring.

        Raises:
            QuamStateError: If the QuAM state cannot be loaded.

        """
        own = self._config.get("chip_id")
        if own is not None and str(own) != chip_id:
            return None
        state, _ = self._resolve()
        return quam_wiring_ir(self.options, state)

    @property
    def config(self) -> Mapping[str, Any]:
        """The session config this backend was created with."""
        return self._config

    def _resolve(self) -> tuple[QuamState, ClusterTarget]:
        """Load the QuAM state and resolve the cluster it and the options name, once.

        Raises:
            QuamStateError: If the state cannot be loaded or its ``network`` is malformed.

        """
        with self._lock:
            if self._resolved is None:
                state = load_quam_state(self.options)
                self._resolved = (state, resolve_cluster_target(self.options, state))
            return self._resolved

    @property
    def cluster_target(self) -> ClusterTarget:
        """The cluster this backend connects to and locks, loading the QuAM state if needed.

        Raises:
            QuamStateError: If the state cannot be loaded or its ``network`` is malformed.

        """
        return self._resolve()[1]

    def _lease_factory(self, cluster_key: str) -> Callable[[], ClusterLease]:
        def new_lease() -> ClusterLease:
            return ClusterLease(
                cluster_key,
                timeout_s=self.options.lock_timeout_s,
                poll_interval_s=self.options.poll_interval_s,
                lock_dir=self.options.lock_dir,
            )

        return new_lease

    @override
    def connect(self) -> None:
        """Load the QuAM state and open the cluster session; idempotent.

        Raises:
            QuamStateError: If the QuAM state or wiring cannot be loaded.
            ClusterBusyError: If the ``session`` lock scope cannot claim the cluster in time.
            ImportError: If the default runner needs the ``worker`` extra.

        """
        with self._lock:
            if self._session is not None:
                return
            state, target = self._resolve()
            factory = self._runner_factory
            session = ClusterSession(
                cluster_key=target.key,
                runner_factory=lambda: factory(self.options, state),
                lease_factory=self._lease_factory(target.key),
                lock_scope=self.options.lock_scope,
            )
            try:
                session.open()
            except BaseException:
                # Read the state again on the next attempt; it may have been fixed.
                self._resolved = None
                raise
            self._session = session

    @override
    def disconnect(self) -> None:
        with self._lock:
            session, self._session = self._session, None
            self._resolved = None
        if session is not None:
            session.close()

    @property
    def is_connected(self) -> bool:
        return self._session is not None

    @override
    def version(self) -> str:
        session = self._session
        if session is not None:
            try:
                return session.version()
            except ClusterSessionClosedError:
                pass
        try:
            return f"qm-qua {metadata.version('qm-qua')}"
        except metadata.PackageNotFoundError:
            return "qm-qua (not installed)"

    def get_instance(self) -> ClusterSession:
        """Return the open cluster session, connecting first when needed."""
        with self._lock:
            self.connect()
            if self._session is None:
                raise RuntimeError("The QM cluster session failed to open")
            return self._session

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        """Return the class capabilities plus this instance's batching and cluster coordination.

        One QUA program measures up to ``max_batch_qubits`` qubits simultaneously, or every
        qubit of the QuAM state (at least two); one coupling at a time. A step batches the
        tasks whose runner measures simultaneously without being asked.

        The cluster key is resolved from the options and the QuAM ``network`` section, as the
        lock uses it. When the state cannot be loaded, the key falls back to the options
        alone; such a backend fails to connect, so it never holds a lease under that key.
        """
        try:
            state, target = self._resolve()
            qubits = len(state.qubit_names)
        except QuamStateError:
            target, qubits = self.options.configured_target, 0
        return (
            *self.capabilities,
            BatchCapability(
                max_one_qubit_batch=self.options.max_batch_qubits or max(2, qubits),
                max_two_qubit_batch=1,
                auto_batch_modes=frozenset({"simultaneous"}),
            ),
            SharedClusterCapability(
                resource_keys=(target.key,) if target.key else (),
                cluster_key=target.key,
                lock_scope=self.options.lock_scope,
                lock_timeout_s=self.options.lock_timeout_s,
                queue_timeout_s=self.options.queue_timeout_s,
                cross_process=self.options.lock_dir is not None,
            ),
        )

    @property
    def quam_state(self) -> QuamState:
        """The QuAM state loaded at connect, connecting first when needed."""
        with self._lock:
            self.connect()
            if self._resolved is None:
                raise RuntimeError("The QuAM state failed to load")
            return self._resolved[0]

    def resolve_qubit(self, qid: str) -> str:
        """Return the QuAM qubit name of QDash ``qid``, checking its channels.

        Only the QuAM state is read: nothing connects and no cluster lease is claimed, so a
        task's ``prepare_run`` can validate its target before it reaches the cluster, with
        either lock scope.

        Raises:
            QuamStateError: If the state cannot be loaded, ``qid`` maps to no qubit, or the
                qubit lacks a channel.

        """
        state, _ = self._resolve()
        name = resolve_qubit_name(self.options, state, qid)
        state.require_qubit(name)
        return name

    def run_qua_program(self, request: QuaProgramRequest) -> QuaProgramResult:
        """Run a task's QUA program on the cluster and return its averaged streams.

        The backend owns everything around the program: the cluster lock of the configured
        scope, the QuAM machine and the quantum machine, queueing, timeouts and cancellation,
        and fetching the streams. The task owns the program itself.

        Raises:
            ClusterBusyError: If the cluster, its queue, or its ports stay busy too long.

        """
        return self.get_instance().run(request)

    def run_qua_batch(self, batch: QuaBatchRequest) -> tuple[QuaProgramResult, ...]:
        """Run one QUA program that measures ``batch``'s qubits simultaneously.

        The cluster is claimed once for the program, as for :meth:`run_qua_program`; each
        request gets its own result.

        Raises:
            ClusterBusyError: If the cluster, its queue, or its ports stay busy too long.

        """
        return self.get_instance().run_batch(batch)
