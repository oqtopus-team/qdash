"""Open and close the Executions an :class:`ExecutionRuntime` runs in.

:func:`open_execution` reserves the targets (or validates a worker's borrowed
reservation) and starts the runner of a calibration step. An owner's Execution is
closed by exactly one terminal transition: :func:`finish`, :func:`fail` or
:func:`cancel`, or none after an external termination signal, which leaves it to the
Prefect terminal hooks. :func:`owned_execution` and :func:`transform_execution` pick
that transition from how their block ends. Workers borrow their owner's Execution and
never record a terminal status.

The runtime exposes each of these as a method; the functions take it as their first
argument.
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from prefect import get_run_logger

from qdash.workflow.backends.registry import backend_class
from qdash.workflow.engine import ExecutionRunner
from qdash.workflow.service._internal import prefect_context
from qdash.workflow.service._internal.lifecycle import (
    is_cancellation,
    is_external_termination,
)
from qdash.workflow.service._internal.runtime.execution_config import (
    build_calib_config,
    build_snapshot_loader,
    create_transform_record,
)
from qdash.workflow.service._internal.runtime.publication import (
    PublicationContext,
    push_to_github_if_configured,
)
from qdash.workflow.service._internal.runtime.publication import (
    update_chip_history as publish_chip_history,
)
from qdash.workflow.service._internal.runtime.task_finalization import (
    finalize_stale_running_tasks,
    finalize_tasks_on_cancel,
)
from qdash.workflow.service.github import GitHubIntegration

if TYPE_CHECKING:
    from collections.abc import Generator

    from qdash.common.execution_resources import ExecutionResourceScope
    from qdash.common.mux_mapping import MuxMapping
    from qdash.plugin_sdk import BaseBackend
    from qdash.workflow.engine.execution.record import ExecutionRecord
    from qdash.workflow.engine.task.context import TaskContext
    from qdash.workflow.service._internal.settings import RuntimeSettings
    from qdash.workflow.service._internal.types import (
        GitHubPushResultsDict,
        HardwareReservationNoteDict,
    )
    from qdash.workflow.service.github import GitHubPushConfig


class _ReservationState(Protocol):
    """The hardware reservation state a runtime's lifecycle reads."""

    lock_acquired: bool
    reserved_scope: ExecutionResourceScope | None


class _TopologyView(Protocol):
    """The MUX topology query an Execution opens with."""

    def backend_mux_mapping(self, backend: type[BaseBackend]) -> MuxMapping | None: ...


class _ExecutionRuntime(Protocol):
    """The members of ``ExecutionRuntime`` this module reads and sets.

    A structural mirror, so this module never imports :mod:`.runtime`, which imports it.
    The private members are runtime state this module owns together with the runtime.
    """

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
    def _reservation(self) -> _ReservationState: ...

    @property
    def _topology(self) -> _TopologyView: ...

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


_Runtime = TypeVar("_Runtime", bound="_ExecutionRuntime")


def open_execution(
    runtime: _ExecutionRuntime, qids: list[str], *, connect_backend: bool = True
) -> None:
    """Create ``runtime``'s Execution state and backend for ``qids``.

    An owner reserves ``qids`` first unless it already holds a reservation;
    a worker validates ``qids`` against the reservation it borrows.
    """
    if runtime._initialized:
        return

    runtime.qids = qids
    # Reject a MUX layout the backend cannot drive before any lock,
    # Execution or hardware session exists.
    execution_mux_mapping = runtime._topology.backend_mux_mapping(
        backend_class(runtime.backend_name)
    )
    flow_run_id = prefect_context.read_flow_run_id_from_context()

    execution_id = runtime._ensure_execution_id()
    runtime._validate_resource_scope({"qids": qids})

    runtime.github_integration = GitHubIntegration(
        username=runtime.username,
        chip_id=runtime.chip_id,
        execution_id=execution_id,
        project_id=runtime.project_id,
        backend_name=runtime.backend_name,
    )

    # A pipeline reserves its complete plan before any step starts. Later
    # step execution IDs never change the reservation owner or narrow scope.
    if not runtime.is_worker and not runtime._reservation.lock_acquired:
        runtime._acquire_resource_scope(runtime.resource_scope({"qids": qids}))

    # Interruptions before the caller holds a session also release the claim.
    try:
        note = runtime._execution_note(flow_run_id)

        config = build_calib_config(
            runtime.settings,
            qids=qids,
            execution_id=execution_id,
            note=note,
            worker=runtime.is_worker,
            connect_backend=connect_backend,
            mux_mapping=execution_mux_mapping,
            configuration_mode=runtime._configuration_mode,
        )
        # Keep CalibConfig's environment-backed default when no mode is set, and
        # hand the resolved value to this session's workers.
        runtime._configuration_mode = config.configuration_mode
        runner = ExecutionRunner(
            config=config,
            snapshot_loader=build_snapshot_loader(runtime.settings),
            github_pull_fn=runtime._pull_github_config,
        )
        runtime._runner = runner
        runner._source_task_id = runtime.settings.snapshot.task_id
        runner.initialize()

        runtime._initialized = True
    except BaseException:
        runtime._release_lock_if_acquired()
        raise


def execution_note(runtime: _ExecutionRuntime, flow_run_id: str | None) -> dict[str, Any]:
    """The note of an Execution ``runtime`` opens: settings note, flow run, run identity
    and reservation."""
    note = dict(runtime.note or {})
    if flow_run_id is not None and flow_run_id != "":
        note["flow_run_id"] = flow_run_id
    if not runtime.is_worker:
        # Every owned step execution names its calibration session and run.
        note.update(runtime._calibration_note(runtime.flow_name))
    reserved_scope = runtime._reservation.reserved_scope
    if reserved_scope is not None:
        reservation: HardwareReservationNoteDict = {
            "chip_id": reserved_scope.chip_id,
            "resources": list(reserved_scope.resources),
            "exclusive": reserved_scope.exclusive,
        }
        note["hardware_reservation"] = reservation
    return note


def pull_github_config(runtime: _ExecutionRuntime) -> str | None:
    """Pull the GitHub configuration for the runner and return its commit id."""
    if not GitHubIntegration.check_credentials() or runtime.github_integration is None:
        get_run_logger().warning("GitHub credentials not configured, skipping pull")
        return None
    return runtime.github_integration.pull_config()


def publication_context(runtime: _ExecutionRuntime) -> PublicationContext:
    """Snapshot what publishing ``runtime``'s owned Execution reads."""
    return PublicationContext(
        record=runtime._record,
        backend=runtime.backend,
        chip_id=runtime.chip_id,
        project_id=runtime.project_id,
        execution_id=runtime.execution_id,
        push_config=runtime.github_push_config,
        github_integration=runtime.github_integration,
    )


def finish(
    runtime: _ExecutionRuntime,
    *,
    update_chip_history: bool,
    push_to_github: bool | None,
) -> GitHubPushResultsDict | None:
    """Complete the owned Execution, publish it, and release the backend and lock.

    See :meth:`ExecutionRuntime.finish_calibration` for the arguments.
    """
    logger = get_run_logger()
    try:
        # Workers borrow their owner's Execution and must not close it.
        record = runtime.execution_record
        if record is None or runtime.is_worker:
            logger.info("Skipping finalization (no owned Execution)")
            return None
        task_context = runtime.task_context
        if task_context is None:
            raise RuntimeError("TaskContext not initialized")

        finalize_stale_running_tasks(record, runtime.execution_id, logger)
        runtime.execution_record = record.reload().complete()
        if update_chip_history:
            publish_chip_history(
                username=runtime.username,
                chip_id=runtime.chip_id,
                project_id=runtime.project_id,
                logger=logger,
            )
        return push_to_github_if_configured(publication_context(runtime), logger, push_to_github)
    finally:
        # A completed session stays initialized; only fail, cancel and abandon reset it.
        runtime._release_resources(reset_initialized=False)


def fail(runtime: _ExecutionRuntime, error_message: str) -> None:
    """Mark the owned Execution as failed and release its resources."""
    try:
        # Workers borrow their owner's Execution and must not close it.
        record = runtime.execution_record
        if runtime.is_worker or not record:
            return
        finalize_stale_running_tasks(
            record,
            runtime.execution_id,
            get_run_logger(),
            message="Task was still running when execution failed",
        )
        runtime.execution_record = record.reload().fail(error_message)
    finally:
        runtime._release_resources()


def cancel(runtime: _ExecutionRuntime) -> None:
    """Mark the owned Execution as cancelled and release its resources."""
    try:
        record = runtime.execution_record
        if runtime.is_worker or not record:
            return
        finalize_tasks_on_cancel(record, runtime.execution_id, get_run_logger())
        runtime.execution_record = record.reload().cancel()
    finally:
        runtime._release_resources()


def close_after(runtime: _ExecutionRuntime, exc: BaseException) -> None:
    """Record how an owned Execution ended and release its resources."""
    run_logger = get_run_logger()
    if is_cancellation(exc):
        run_logger.info("Execution was cancelled")
        runtime.cancel_calibration()
    elif is_external_termination(exc):
        run_logger.info(
            "Interrupted by a termination signal; "
            "leaving the execution for the flow run hooks to close"
        )
        runtime.abandon_calibration()
    else:
        runtime.fail_calibration(str(exc))


@contextlib.contextmanager
def owned_execution(
    runtime: _Runtime, qids: list[str], *, connect_backend: bool = True
) -> Generator[_Runtime, None, None]:
    """Open ``runtime``'s Execution for ``qids`` and close it however the block ends.

    See :meth:`ExecutionRuntime.owned_execution`.
    """
    if runtime.is_worker:
        raise RuntimeError("A worker session borrows its Execution and cannot own one")
    try:
        runtime._initialize(qids, connect_backend=connect_backend)
        yield runtime
        runtime.finish_calibration()
    except BaseException as exc:
        with contextlib.suppress(Exception):
            runtime._close_after(exc)
        raise


@contextlib.contextmanager
def transform_execution(runtime: _ExecutionRuntime) -> Generator[ExecutionRecord, None, None]:
    """Record a transform step in its own Execution, without hardware.

    See :meth:`ExecutionRuntime.transform_execution`.
    """
    if runtime.is_worker:
        raise RuntimeError("A worker session borrows its Execution and cannot own one")
    flow_run_id = prefect_context.read_flow_run_id_from_context()
    execution_id = runtime._ensure_execution_id()
    record = create_transform_record(
        runtime.settings, execution_id=execution_id, note=runtime._execution_note(flow_run_id)
    )
    runtime._transform_record = record
    try:
        record.save()
        record.start()
        yield record
        runtime._transform_record = record.reload().complete()
    except BaseException as exc:
        with contextlib.suppress(Exception):
            runtime._close_transform_after(exc)
        raise


def close_transform_after(runtime: _ExecutionRuntime, exc: BaseException) -> None:
    """Record how a transform step's Execution ended; it holds no resource."""
    record = runtime._transform_record
    if record is None:
        return
    if is_cancellation(exc):
        get_run_logger().info("Execution was cancelled")
        runtime._transform_record = record.reload().cancel()
    elif is_external_termination(exc):
        get_run_logger().info(
            "Interrupted by a termination signal; "
            "leaving the execution for the flow run hooks to close"
        )
    else:
        runtime._transform_record = record.reload().fail(str(exc))
