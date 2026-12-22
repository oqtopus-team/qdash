"""The runtime surface :mod:`.execution_lifecycle` operates on.

The lifecycle module implements ``ExecutionRuntime`` methods. It depends on this
protocol instead of on :mod:`.runtime`, so the runtime can import it without an
import cycle. ``ExecutionRuntime`` satisfies the protocol structurally; the private
members listed here are the runtime state the lifecycle owns with it.

This module imports no sibling module of the runtime package.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from qdash.common.execution_resources import ExecutionResourceScope
    from qdash.common.mux_mapping import MuxMapping
    from qdash.plugin_sdk import BaseBackend
    from qdash.workflow.engine import ExecutionRunner
    from qdash.workflow.engine.execution.record import ExecutionRecord
    from qdash.workflow.engine.task.context import TaskContext
    from qdash.workflow.service._internal.settings import RuntimeSettings
    from qdash.workflow.service._internal.types import GitHubPushResultsDict
    from qdash.workflow.service.github import GitHubIntegration, GitHubPushConfig


class ReservationState(Protocol):
    """The hardware reservation state a runtime's lifecycle reads."""

    lock_acquired: bool
    reserved_scope: ExecutionResourceScope | None


class TopologyView(Protocol):
    """The MUX topology query an Execution opens with."""

    def backend_mux_mapping(self, backend: type[BaseBackend]) -> MuxMapping | None: ...


class LifecycleRuntime(Protocol):
    """What :mod:`.execution_lifecycle` reads and sets to open and close Executions."""

    settings: RuntimeSettings
    qids: list[str] | None
    execution_id: str | None
    github_integration: GitHubIntegration | None
    execution_record: ExecutionRecord | None
    _initialized: bool
    _configuration_mode: str | None
    _runner: ExecutionRunner | None
    _transform_record: ExecutionRecord | None

    @property
    def is_worker(self) -> bool: ...

    @property
    def username(self) -> str: ...

    @property
    def chip_id(self) -> str: ...

    @property
    def project_id(self) -> str: ...

    @property
    def backend_name(self) -> str: ...

    @property
    def flow_name(self) -> str | None: ...

    @property
    def note(self) -> dict[str, Any] | None: ...

    @property
    def github_push_config(self) -> GitHubPushConfig: ...

    @property
    def task_context(self) -> TaskContext | None: ...

    @property
    def backend(self) -> BaseBackend | None: ...

    @property
    def _record(self) -> ExecutionRecord: ...

    @property
    def _reservation(self) -> ReservationState: ...

    @property
    def _topology(self) -> TopologyView: ...

    def resource_scope(self, parameters: dict[str, Any]) -> ExecutionResourceScope: ...

    def finish_calibration(
        self,
        update_chip_history: bool = True,
        push_to_github: bool | None = None,
    ) -> GitHubPushResultsDict | None: ...

    def fail_calibration(self, error_message: str = "") -> None: ...

    def cancel_calibration(self) -> None: ...

    def abandon_calibration(self) -> None: ...

    def _initialize(self, qids: list[str], *, connect_backend: bool = True) -> None: ...

    def _ensure_execution_id(self) -> str: ...

    def _acquire_resource_scope(self, scope: ExecutionResourceScope) -> None: ...

    def _validate_resource_scope(self, parameters: dict[str, Any]) -> None: ...

    def _release_lock_if_acquired(self) -> None: ...

    def _release_resources(self, *, reset_initialized: bool = True) -> None: ...

    def _execution_note(self, flow_run_id: str | None) -> dict[str, Any]: ...

    def _calibration_note(self, run_name: str | None) -> dict[str, str]: ...

    def _pull_github_config(self) -> str | None: ...

    def _close_after(self, exc: BaseException) -> None: ...

    def _close_transform_after(self, exc: BaseException) -> None: ...
