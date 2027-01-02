"""Default runner: the QM Python SDK (``qm-qua``) and QuAM against a real cluster.

The adapter imports this module only when it connects, and the module imports ``qm`` and
``quam`` only inside :func:`open_qm_runner`, so the runner's queue, port, and timeout handling
can be tested with stand-ins and without the ``worker`` extra. The runner knows no task: it
calls the builder a :class:`~qdash_qm.backend.session.QuaProgramRequest` carries with the QuAM
qubit object, then runs and fetches whatever program comes back.

Shared-cluster rules the runner follows:

- It opens its quantum machine with ``close_other_machines=False``, so it never closes
  another user's machine. When the controller ports it needs are taken, opening fails, and
  the runner retries every ``poll_interval_s`` until ``queue_timeout_s`` runs out.
- It submits each program through the QM job queue and waits at most ``queue_timeout_s``
  for it to start, cancelling it on timeout, then at most ``result_timeout_s`` for results.
- With the ``execution`` lock scope it closes its quantum machine after every program, so the
  ports are free for others between QDash tasks; with ``session`` it keeps the machine open
  until :meth:`QMRuntimeRunner.close`.
"""

from __future__ import annotations

import copy
import importlib
import importlib.metadata
import inspect
import threading
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Final

import numpy as np

from qdash_qm.backend.adapter import MISSING_QM_MESSAGE
from qdash_qm.backend.config import (
    QMBackendOptions,
    QuamState,
    QuamStateError,
    resolve_cluster_target,
)
from qdash_qm.backend.session import ClusterBusyError, QuaProgramResult
from qdash_qm.plugin import PLUGIN

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash_qm.backend.session import QuaBatchRequest, QuaProgramRequest

# Job states after which a queued program has left the queue.
_STARTED_STATES: Final = ("Running", "Completed")


class QMRuntimeRunner:
    """Runs tasks' QUA programs on one Quantum Machines Manager connection."""

    def __init__(
        self,
        options: QMBackendOptions,
        *,
        machine: Any,
        manager: Any,
        qua_config: Mapping[str, Any],
        open_errors: tuple[type[BaseException], ...],
        cluster_key: str,
        fatal_open_errors: tuple[type[BaseException], ...] = (),
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Wrap a connected manager; the quantum machine opens with the first program.

        Args:
            options: The backend options (timeouts, lock scope).
            machine: The QuAM root whose ``qubits`` the builders drive.
            manager: A ``QuantumMachinesManager``.
            qua_config: The QUA configuration QuAM generated.
            open_errors: Errors from ``open_qm`` that mean the ports are taken, so the
                runner retries instead of failing.
            cluster_key: The resolved cluster, as the cluster lock names it, for messages.
            fatal_open_errors: Errors from ``open_qm``, possibly subclasses of
                ``open_errors``, that retrying cannot fix (an invalid QUA configuration);
                they propagate at once.
            clock: Monotonic clock, injectable for tests.
            sleep: Sleep function, injectable for tests.

        """
        self.options = options
        self.cluster_key = cluster_key
        self._machine = machine
        self._manager = manager
        self._qua_config = qua_config
        self._open_errors = open_errors
        self._fatal_open_errors = fatal_open_errors
        self._clock = clock
        self._sleep = sleep
        self._keep_open = options.lock_scope == "session"
        self._lock = threading.Lock()
        self._qm: Any = None

    def _quantum_machine(self) -> Any:
        if self._qm is not None:
            return self._qm
        start = self._clock()
        while True:
            try:
                self._qm = self._manager.open_qm(self._qua_config, close_other_machines=False)
            except self._open_errors as e:
                # qm-qua derives its config validation errors from the same base class as a
                # busy port; a broken configuration fails the same way on every retry.
                if isinstance(e, self._fatal_open_errors):
                    raise
                waited = self._clock() - start
                if waited >= self.options.queue_timeout_s:
                    raise ClusterBusyError(
                        self.cluster_key,
                        waited,
                        holder=None,
                        what=f"free controller ports ({e})",
                    ) from e
                self._sleep(
                    min(self.options.poll_interval_s, self.options.queue_timeout_s - waited)
                )
            else:
                return self._qm

    def _close_qm(self) -> None:
        qm, self._qm = self._qm, None
        if qm is not None:
            qm.close()

    def _submit(self, qm: Any, program: Any) -> Any:
        """Queue ``program`` and wait for it to start, cancelling it on timeout."""
        timeout = self.options.queue_timeout_s
        start = self._clock()
        if hasattr(qm, "add_to_queue"):
            job = qm.add_to_queue(program)
            try:
                job.wait_until(_STARTED_STATES, timeout=timeout)
            except TimeoutError as e:
                job.cancel()
                raise ClusterBusyError(
                    self.cluster_key,
                    self._clock() - start,
                    holder=None,
                    what="the QM queue",
                ) from e
            return job
        pending = qm.queue.add(program)
        try:
            return pending.wait_for_execution(timeout=timeout)
        except TimeoutError as e:
            pending.cancel()
            raise ClusterBusyError(
                self.cluster_key, self._clock() - start, holder=None, what="the QM queue"
            ) from e

    def _fetch(self, job: Any, streams: tuple[str, ...]) -> dict[str, np.ndarray]:
        handles = job.result_handles
        message = (
            f"QM job on {self.cluster_key} returned no results within "
            f"{self.options.result_timeout_s:.0f} s"
        )
        # qm-qua 1.2 raises TimeoutError; older releases return False. Either way the job
        # keeps the controller busy until it is cancelled.
        try:
            done = handles.wait_for_all_values(timeout=self.options.result_timeout_s)
        except TimeoutError as e:
            job.cancel()
            raise TimeoutError(message) from e
        if not done:
            job.cancel()
            raise TimeoutError(message)
        fetched: dict[str, np.ndarray] = {}
        for name in streams:
            handle = handles.get(name)
            if handle is None:
                raise KeyError(f"QM job on {self.cluster_key} returned no {name!r} stream")
            fetched[name] = fetch_stream(handle)
        return fetched

    def run(self, request: QuaProgramRequest) -> QuaProgramResult:
        """Build the request's QUA program on its QuAM qubit, queue it, and fetch its streams.

        Raises:
            ClusterBusyError: If the ports or the queue stay busy past ``queue_timeout_s``.
            TimeoutError: If results do not arrive within ``result_timeout_s``.
            KeyError: If the QuAM machine has no such qubit.

        """
        built = request.build(self._machine.qubits[request.qubit])
        streams, job_id = self._execute(built.program, request.streams)
        return QuaProgramResult(
            request=request, streams=streams, metadata={**built.metadata, "job_id": job_id}
        )

    def run_batch(self, batch: QuaBatchRequest) -> tuple[QuaProgramResult, ...]:
        """Build ``batch``'s one program on its QuAM qubits, queue it, and split its streams
        into one result per request.

        Raises:
            ClusterBusyError: If the ports or the queue stay busy past ``queue_timeout_s``.
            TimeoutError: If results do not arrive within ``result_timeout_s``.
            KeyError: If the QuAM machine has no such qubit.

        """
        built = batch.build([self._machine.qubits[qubit] for qubit in batch.qubits])
        streams, job_id = self._execute(built.program, batch.streams)
        return batch.split(streams, {**built.metadata, "job_id": job_id})

    def _execute(
        self, program: Any, streams: tuple[str, ...]
    ) -> tuple[dict[str, np.ndarray], str | None]:
        """Run ``program`` and fetch ``streams``; also the job's id."""
        with self._lock:
            qm = self._quantum_machine()
            try:
                job = self._submit(qm, program)
                fetched = self._fetch(job, streams)
            finally:
                if not self._keep_open:
                    self._close_qm()
        job_id = getattr(job, "id", None)
        return fetched, None if job_id is None else str(job_id)

    def version(self) -> str:
        """Return the plugin, qm-qua, QuAM, and (when installed) quam-builder versions."""
        described = (
            f"qdash-qm {PLUGIN.version}, qm-qua {_package_version('qm-qua')}, "
            f"quam {_package_version('quam')}"
        )
        builder = _package_version("quam-builder")
        return described if builder == "unknown" else f"{described}, quam-builder {builder}"

    def close(self) -> None:
        """Close the quantum machine this runner opened and the manager connection."""
        with self._lock:
            try:
                self._close_qm()
            finally:
                close = getattr(self._manager, "close", None)
                if callable(close):
                    close()


def _accepts_flat_struct(fetch_all: Callable[..., Any]) -> bool:
    try:
        parameters = inspect.signature(fetch_all).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        p.name == "flat_struct" or p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters
    )


def fetch_stream(handle: Any) -> np.ndarray:
    """Return every value of a result stream as a plain array.

    A ``save_all`` stream comes back from qm-qua as a structured array with a ``value``
    field; ``flat_struct=True`` (qm-qua 1.2 and later) returns the values themselves. A
    release or stand-in without ``flat_struct`` is fetched as is, and a ``value`` field is
    unwrapped here instead.
    """
    if _accepts_flat_struct(handle.fetch_all):
        values = np.asarray(handle.fetch_all(flat_struct=True))
    else:
        values = np.asarray(handle.fetch_all())
    names = values.dtype.names
    if names is not None and "value" in names:
        values = np.asarray(values["value"])
    return values


def _package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _split_class_path(path: str) -> tuple[str, str]:
    module_name, sep, attribute = path.partition(":")
    if not sep:
        module_name, _, attribute = path.rpartition(".")
    if not module_name or not attribute:
        raise QuamStateError(f"QuAM root class {path!r} is not 'module:Class' or 'module.Class'")
    return module_name, attribute


def _import_class(path: str, *, hint: str = "") -> Any:
    module_name, attribute = _split_class_path(path)
    try:
        cls = getattr(importlib.import_module(module_name), attribute)
    except (ImportError, AttributeError) as e:
        raise QuamStateError(f"Cannot import QuAM root class {path!r}: {e}{hint}") from e
    if not isinstance(cls, type):
        raise QuamStateError(f"QuAM root class {path!r} is not a class")
    return cls


def convert_int_keys(value: Any) -> Any:
    """Return ``value`` with every mapping key that parses as an integer turned into an ``int``.

    QuAM's JSON serialiser does this to every object it reads from a file (``object_hook=
    convert_int_keys``), so integer-keyed mappings such as an MW-FEM port's ``upconverters``
    (``{1: ...}``) round-trip. ``QuamRoot.load`` skips the serialiser when given a mapping, so
    the backend applies the same conversion to the document it passes. Nested lists are walked
    too, as ``json.load`` reaches every object in them.
    """
    if isinstance(value, Mapping):
        converted: dict[Any, Any] = {}
        for key, item in value.items():
            new_key: Any = key
            if isinstance(key, str):
                try:
                    new_key = int(key)
                except ValueError:
                    new_key = key
            converted[new_key] = convert_int_keys(item)
        return converted
    if isinstance(value, list):
        return [convert_int_keys(item) for item in value]
    return value


def load_quam_machine(options: QMBackendOptions, state: QuamState) -> Any:
    """Build the QuAM root from the merged state, with the configured or recorded class.

    A state saved from a project's own QuAM subclass records it under ``__class__``, such as
    ``quam_config.my_quam.Quam``, which the worker may not be able to import. Setting
    ``quam_root_class`` (for example
    ``quam_builder.architecture.superconducting.qpu:FixedFrequencyQuam``) loads the state
    with that class instead, and the copy QuAM receives records it as its ``__class__``, so
    QuAM does not try to import the recorded one. Integer-string keys are turned into ``int``
    as QuAM's JSON loader would (see :func:`convert_int_keys`).

    Raises:
        QuamStateError: If no root class is known or it cannot be imported.

    """
    document: dict[str, Any] = convert_int_keys(copy.deepcopy(dict(state.document)))
    if options.quam_root_class is not None:
        root_class = _import_class(options.quam_root_class)
        if "__class__" in document:
            # The class's own path, as QuAM records it, not the re-exporting one configured.
            document["__class__"] = f"{root_class.__module__}.{root_class.__qualname__}"
        return root_class.load(document)
    if state.root_class is None:
        raise QuamStateError(
            f"QuAM state {state.source} records no __class__; set "
            "backend_options.quam_root_class to the QuAM root class ('module:Class')"
        )
    root_class = _import_class(
        state.root_class,
        hint=(
            "; set backend_options.quam_root_class to an importable QuAM root class, such as "
            "'quam_builder.architecture.superconducting.qpu:FixedFrequencyQuam'"
        ),
    )
    return root_class.load(document)


def open_qm_runner(options: QMBackendOptions, state: QuamState) -> QMRuntimeRunner:
    """Load QuAM, generate the QUA config, and connect to the Quantum Machines Manager.

    Raises:
        ImportError: If qm-qua or QuAM is not installed.
        QuamStateError: If the QuAM root or the manager address cannot be resolved.

    """
    try:
        from qm import QuantumMachinesManager
        from qm import exceptions as qm_exceptions
        from qm.exceptions import QmQuaException
    except ImportError as e:
        raise ImportError(MISSING_QM_MESSAGE) from e
    # The same resolution the backend locks under, so the lock and the connection agree.
    target = resolve_cluster_target(options, state)
    address = target.manager_kwargs()
    machine = load_quam_machine(options, state)
    manager = QuantumMachinesManager(**address)
    return QMRuntimeRunner(
        options,
        machine=machine,
        manager=manager,
        qua_config=machine.generate_config(),
        open_errors=(QmQuaException,),
        cluster_key=target.key,
        fatal_open_errors=config_error_types(qm_exceptions),
    )


# qm-qua exceptions that mean the QUA configuration itself is invalid; the set differs between
# releases, so each is looked up by name and missing ones are skipped.
_CONFIG_ERROR_NAMES: Final = (
    "ConfigValidationException",
    "ConfigSchemaError",
    "InvalidConfigError",
    "QopConfigValidationError",
    "QmInvalidSchemaError",
)


def config_error_types(qm_exceptions: Any) -> tuple[type[BaseException], ...]:
    """Return the config validation exception classes ``qm.exceptions`` defines."""
    found: list[type[BaseException]] = []
    for name in _CONFIG_ERROR_NAMES:
        error = getattr(qm_exceptions, name, None)
        if isinstance(error, type) and issubclass(error, BaseException):
            found.append(error)
    return tuple(found)
