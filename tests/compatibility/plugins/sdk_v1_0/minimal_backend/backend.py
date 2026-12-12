"""The ``frozen_lab`` backend: a deterministic in-memory controller.

FROZEN FIXTURE for ``qdash-plugin-sdk`` API 1.0.0; never rewrite it to fit a core change.
The backend overrides only the abstract methods and the lifecycle calls it records, so it
needs none of the optional capabilities.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from typing_extensions import override

from qdash.plugin_sdk import BaseBackend

if TYPE_CHECKING:
    from qdash.plugin_sdk import BackendSessionConfig

REQUIRED_SDK_API_VERSION = "1.0.0"


class FrozenController:
    """Synthetic qubits whose parameters depend only on their index."""

    def t1_us(self, qid: str) -> float:
        """Energy relaxation time of qubit ``qid`` in microseconds."""
        return 40.0 + float(qid)

    def resonator_ghz(self, qid: str) -> float:
        """Readout resonator frequency of qubit ``qid`` in GHz."""
        return 7.0 + 0.01 * float(qid)


class FrozenLabBackend(BaseBackend):
    """Backend QDash builds from each execution's session config."""

    name = "frozen_lab"
    sdk_api_version: ClassVar[str | None] = REQUIRED_SDK_API_VERSION

    def __init__(self, config: BackendSessionConfig) -> None:
        self.chip_id = config["chip_id"]
        self.options = dict(config.get("backend_options") or {})
        self.calls: list[str] = []
        self._controller: FrozenController | None = None

    @override
    def connect(self) -> None:
        self.calls.append("connect")
        self.get_instance()

    @override
    def disconnect(self) -> None:
        self.calls.append("disconnect")
        self._controller = None

    @property
    @override
    def is_connected(self) -> bool:
        return self._controller is not None

    @override
    def version(self) -> str:
        return "frozen_lab 1.0.0"

    @override
    def get_instance(self) -> FrozenController:
        if self._controller is None:
            self._controller = FrozenController()
        return self._controller

    @override
    def before_task_run(self, task_name: str, qid: str) -> None:
        self.calls.append(f"before_task_run:{task_name}:{qid}")
