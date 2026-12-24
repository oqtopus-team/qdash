"""The ``minimal_lab`` backend QDash builds from the session config of each execution.

The controller behind the backend is pluggable: :class:`MinimalLabBackend` takes an optional
``runner_factory`` and hands it to its session. The default runs the in-memory mock for a
``mock://`` controller and loads the vendor SDK only for a real one, through
:mod:`~qdash_minimal_lab.backend.runtime`, so QDash imports this module without the plugin's
``backend`` extra.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from qdash.plugin_sdk import BaseBackend
from typing_extensions import override

from qdash_minimal_lab import __version__
from qdash_minimal_lab.backend.config import (
    MinimalLabConfig,
)
from qdash_minimal_lab.backend.session import (
    MinimalLabSession,
)
from qdash_minimal_lab.manifest import BACKEND_NAME

if TYPE_CHECKING:
    from qdash.plugin_sdk import BackendSessionConfig

    from qdash_minimal_lab.backend.experiment import RunnerFactory


class MinimalLabBackend(BaseBackend):
    """Backend QDash builds for each calibration execution.

    Every instance owns its session, so backends built and connected concurrently on worker
    threads share no mutable state.

    Args:
        config: The session config QDash passes.
        runner_factory: Builds the controller runner when the backend connects; the default
            is :func:`~qdash_minimal_lab.backend.session.default_runner_factory`.
    """

    name = BACKEND_NAME

    def __init__(
        self,
        config: BackendSessionConfig,
        *,
        runner_factory: RunnerFactory | None = None,
    ) -> None:
        """Read the configuration; nothing connects until :meth:`connect`."""
        self._config = MinimalLabConfig.from_session(config)
        self._runner_factory = runner_factory
        self._session: MinimalLabSession | None = None
        self._state = threading.Lock()

    @property
    def config(self) -> MinimalLabConfig:
        """The backend's configuration."""
        return self._config

    @override
    def connect(self) -> None:
        self._open_session()

    @override
    def disconnect(self) -> None:
        with self._state:
            session, self._session = self._session, None
        if session is not None:
            session.close()

    @property
    @override
    def is_connected(self) -> bool:
        return self._session is not None

    @override
    def version(self) -> str:
        return f"{BACKEND_NAME} {__version__}"

    @override
    def get_instance(self) -> MinimalLabSession:
        return self._open_session()

    def _open_session(self) -> MinimalLabSession:
        with self._state:
            if self._session is None:
                session = MinimalLabSession(
                    self._config,
                    runner_factory=self._runner_factory,
                )
                session.open()
                self._session = session
            return self._session
