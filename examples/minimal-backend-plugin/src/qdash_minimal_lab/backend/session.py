"""The controller session of the ``minimal_lab`` backend and the lease that guards it.

Instruments behind one controller are shared, and only one measurement may drive them at a
time. :class:`MinimalLabLease` claims the controller through the SDK's
:class:`~qdash.plugin_sdk.ResourceLease` for the length of one measurement, so backends built
concurrently, as ``parallel_by_mux`` builds them, connect freely and wait only for each
other's measurements. With a ``lock_dir`` on a shared filesystem, workers on other hosts wait
too.

The session drives its controller through a :class:`ControllerRunner` that a
:data:`RunnerFactory` builds when the session opens. The default factory runs the in-memory
:class:`MockController` for a ``mock://`` controller and otherwise loads
:mod:`~qdash_minimal_lab.backend.runtime`, the only module that imports the vendor SDK. Tests inject a
factory of their own, so they never need the SDK or hardware.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Protocol, Self, TypeAlias

from qdash.plugin_sdk import ResourceBusyError, ResourceLease

from qdash_minimal_lab.backend.config import (
    MinimalLabConfig,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path
    from types import TracebackType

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


class ControllerRunner(Protocol):
    """What the session needs from a connected controller: the mock, or your SDK's client."""

    def measure_t1(self, qid: str, delays_us: Sequence[float], *, shots: int) -> list[float]:
        """Return qubit ``qid``'s excited population after each delay in μs."""

    def close(self) -> None:
        """Disconnect from the controller."""


RunnerFactory: TypeAlias = Callable[[MinimalLabConfig], ControllerRunner]
"""Builds the runner of an opening session from the backend configuration."""


@dataclass(frozen=True)
class Acquisition:
    """One measurement's pre-fit signal and the sweep it was taken over.

    Attributes:
        qid: The measured qubit.
        experiment: What was measured, such as ``"t1"``.
        axis: The sweep's name with its unit, such as ``"delay_us"``.
        sweep: The swept values, in the unit ``axis`` names.
        signal: The measured value at each sweep point.
        shots: Shots per sweep point.
    """

    qid: str
    experiment: str
    axis: str
    sweep: tuple[float, ...]
    signal: tuple[float, ...]
    shots: int


class MockController:
    """Synthetic qubits with fixed parameters, so every measurement is deterministic."""

    def t1_us(self, qid: str) -> float:
        """The energy relaxation time of qubit ``qid`` in μs."""
        return 40.0 + 5.0 * (int(qid) if qid.isdigit() else 0)

    def measure_t1(self, qid: str, delays_us: Sequence[float], *, shots: int) -> list[float]:
        """Excited population after each delay, with a small deterministic ripple."""
        t1 = self.t1_us(qid)
        ripple = 0.02 / math.sqrt(shots)
        return [
            0.05 + 0.9 * math.exp(-delay / t1) + ripple * math.sin(3.0 * index)
            for index, delay in enumerate(delays_us)
        ]

    def close(self) -> None:
        """Nothing to disconnect."""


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

    def measure_t1(self, qid: str, delays_us: Sequence[float], *, shots: int) -> Acquisition:
        """Measure qubit ``qid``'s relaxation while holding the controller lease.

        Raises:
            RuntimeError: If the session is not open.
            MinimalLabBusyError: If another measurement holds the controller too long.
        """
        runner = self._runner
        if runner is None:
            raise RuntimeError("The session is not open; connect the backend first")
        with self.lease():
            signal = runner.measure_t1(qid, delays_us, shots=shots)
        return Acquisition(
            qid=qid,
            experiment="t1",
            axis="delay_us",
            sweep=tuple(delays_us),
            signal=tuple(signal),
            shots=shots,
        )
