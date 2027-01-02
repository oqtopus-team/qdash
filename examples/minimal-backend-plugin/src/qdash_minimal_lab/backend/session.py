"""The controller session of the ``minimal_lab`` backend and the lease that guards it.

Instruments behind one controller are shared, and only one measurement may drive them at a
time. :class:`MinimalLabLease` claims the controller through the SDK's
:class:`~qdash.plugin_sdk.ResourceLease` for the length of one measurement, so backends built
concurrently, as a run that measures MUXes in parallel builds them, connect freely and wait only for each
other's measurements. With a ``lock_dir`` on a shared filesystem, workers on other hosts wait
too.

Each task builds the :class:`~qdash_minimal_lab.backend.experiment.ExperimentRequest` it needs and runs
it through :meth:`MinimalLabSession.run`, the session's one way to measure, so a new task adds no
method here. The session drives its controller through a
:class:`~qdash_minimal_lab.backend.experiment.ControllerRunner` that a runner factory builds when the
session opens. :func:`default_runner_factory` runs the in-memory
:class:`~qdash_minimal_lab.backend.mock.MockController` for a ``mock://`` controller and otherwise loads
:mod:`~qdash_minimal_lab.backend.runtime`, the only module that imports the vendor SDK. Tests inject a
factory of their own, so they never need the SDK or hardware.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Final, Self

from qdash.plugin_sdk import ResourceBusyError, ResourceLease

from qdash_minimal_lab.backend.experiment import ExperimentResult
from qdash_minimal_lab.backend.mock import MockController

if TYPE_CHECKING:
    from pathlib import Path
    from types import TracebackType

    from qdash_minimal_lab.backend.config import (
        MinimalLabConfig,
    )
    from qdash_minimal_lab.backend.experiment import (
        ControllerRunner,
        ExperimentRequest,
        RunnerFactory,
    )

LOCK_NAMESPACE: Final = "qdash-minimal-lab"
"""Prefix of the controller's lock files and scope of its in-process locks."""


class MinimalLabBusyError(ResourceBusyError):
    """The controller stayed claimed by another measurement for longer than the timeout."""


class MinimalLabLease:
    """An exclusive claim on one controller, held for one measurement.

    Args:
        controller: The controller address, used as the lease key.
        timeout_s: How long :meth:`acquire` waits for the controller.
        lock_dir: Shared directory for the lock file, or ``None`` to lock only in-process.
    """

    def __init__(self, controller: str, *, timeout_s: float, lock_dir: Path | None) -> None:
        """Prepare a claim on ``controller``; nothing is locked until :meth:`acquire`."""
        self.controller = controller
        self._lease = ResourceLease(
            controller, timeout_s=timeout_s, lock_dir=lock_dir, namespace=LOCK_NAMESPACE
        )

    @property
    def lock_file(self) -> Path | None:
        """The controller's lock file, or ``None`` without a ``lock_dir``."""
        if self._lease.lock_dir is None:
            return None
        return self._lease.lock_file_path(self.controller)

    @property
    def held(self) -> bool:
        """Whether this lease holds the controller."""
        return self._lease.held

    def acquire(self) -> None:
        """Claim the controller.

        Raises:
            MinimalLabBusyError: If the controller stays claimed for the whole timeout.
        """
        try:
            self._lease.acquire()
        except ResourceBusyError as err:
            raise MinimalLabBusyError(
                err.key, err.waited_s, holder=err.holder, what=f"controller {self.controller}"
            ) from err

    def release(self) -> None:
        """Release the controller; releasing a lease that is not held does nothing."""
        self._lease.release()

    def __enter__(self) -> Self:
        """Acquire the lease."""
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Release the lease."""
        self.release()


def default_runner_factory(config: MinimalLabConfig) -> ControllerRunner:
    """Run the mock for a ``mock://`` controller, and the vendor SDK's runner otherwise.

    Raises:
        ImportError: If a real controller is configured and the vendor SDK is not installed.
    """
    if config.is_mock:
        return MockController()
    # The runtime module imports the vendor SDK, so it is loaded only for a real controller.
    from qdash_minimal_lab.backend.runtime import build_runtime_runner

    return build_runtime_runner(config)


class MinimalLabSession:
    """One open connection to the controller, used by one backend instance.

    Args:
        config: The backend configuration.
        runner_factory: Builds the controller runner when the session opens; the default is
            :func:`default_runner_factory`.
    """

    def __init__(
        self,
        config: MinimalLabConfig,
        *,
        runner_factory: RunnerFactory | None = None,
    ) -> None:
        """Prepare a session for ``config``; nothing connects until :meth:`open`."""
        self.config = config
        self._runner_factory = runner_factory or default_runner_factory
        self._runner: ControllerRunner | None = None
        self._state = threading.Lock()

    @property
    def is_open(self) -> bool:
        """Whether the session is connected to its controller."""
        return self._runner is not None

    def open(self) -> None:
        """Connect to the controller; opening an open session does nothing.

        Raises:
            ImportError: If a real controller is configured, no runner factory was injected,
                and the vendor SDK is not installed.
        """
        with self._state:
            if self._runner is None:
                self._runner = self._runner_factory(self.config)

    def close(self) -> None:
        """Disconnect from the controller; closing a closed session does nothing."""
        with self._state:
            runner, self._runner = self._runner, None
        if runner is not None:
            runner.close()

    def lease(self) -> MinimalLabLease:
        """A new, unacquired lease on this session's controller."""
        return MinimalLabLease(
            self.config.controller,
            timeout_s=self.config.lock_timeout_s,
            lock_dir=self.config.lock_dir,
        )

    def run(self, request: ExperimentRequest) -> ExperimentResult:
        """Run ``request`` on the controller while holding the controller lease.

        Raises:
            RuntimeError: If the session is not open.
            MinimalLabBusyError: If another measurement holds the controller too long.
        """
        runner = self._runner
        if runner is None:
            raise RuntimeError("The session is not open; connect the backend first")
        with self.lease():
            signal = runner.run(request)
        return ExperimentResult(
            qid=request.qid,
            experiment=request.experiment,
            axis=request.axis,
            sweep=request.sweep,
            signal=tuple(signal),
            shots=request.shots,
        )
