"""Typed configuration of the ``minimal_lab`` backend, read from its session config."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Self

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.plugin_sdk import BackendSessionConfig

MOCK_SCHEME: Final = "mock://"
DEFAULT_CONTROLLER: Final = f"{MOCK_SCHEME}minimal-lab"
DEFAULT_LOCK_TIMEOUT_S: Final = 60.0


@dataclass(frozen=True)
class MinimalLabConfig:
    """What one backend instance needs, read from ``chip_id`` and its ``backend_options``.

    Attributes:
        chip_id: The chip the execution calibrates.
        controller: Address of the controller; a ``mock://`` address runs the in-memory mock.
        lock_dir: Shared directory for cross-process lock files, or ``None`` to lock only
            within this process.
        lock_timeout_s: Seconds a measurement waits for the controller before it fails.
    """

    chip_id: str
    controller: str = DEFAULT_CONTROLLER
    lock_dir: Path | None = None
    lock_timeout_s: float = DEFAULT_LOCK_TIMEOUT_S

    def __post_init__(self) -> None:
        """Check every field.

        Raises:
            ValueError: If ``chip_id`` or ``controller`` is empty, or the lock timeout is
                not a finite non-negative number.
        """
        if not self.chip_id:
            raise ValueError("The backend needs a chip_id")
        if not self.controller:
            raise ValueError("The backend needs a controller address")
        timeout = self.lock_timeout_s
        if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout < 0:
            raise ValueError(f"lock_timeout_s must be a finite non-negative number: {timeout!r}")

    @property
    def is_mock(self) -> bool:
        """Whether the backend drives the in-memory mock controller."""
        return self.controller.startswith(MOCK_SCHEME)

    @classmethod
    def from_session(cls, config: BackendSessionConfig) -> Self:
        """Read the configuration from a session config.

        Options this backend does not know, such as the ``muxes`` QDash adds, are ignored.

        Raises:
            TypeError: If an option has the wrong type.
            ValueError: If an option has an invalid value.
        """
        options: Mapping[str, Any] = config.get("backend_options") or {}
        controller = options.get("controller", DEFAULT_CONTROLLER)
        if not isinstance(controller, str):
            raise TypeError(f"controller must be a string: {controller!r}")
        lock_dir = options.get("lock_dir")
        if lock_dir is not None and not isinstance(lock_dir, str | Path):
            raise TypeError(f"lock_dir must be a path: {lock_dir!r}")
        timeout = options.get("lock_timeout_s", DEFAULT_LOCK_TIMEOUT_S)
        if isinstance(timeout, bool) or not isinstance(timeout, int | float):
            raise TypeError(f"lock_timeout_s must be a number: {timeout!r}")
        return cls(
            chip_id=config["chip_id"],
            controller=controller,
            lock_dir=None if lock_dir is None else Path(lock_dir),
            lock_timeout_s=float(timeout),
        )
