"""Open and close the Executions a :class:`CalibrationRuntime` runs in.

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

from qdash.repository.backend_apply_lease import (
    LeaseHolder,
    hold_backend_resources,
    repository_claim,
)
from qdash.workflow.backends.registry import backend_class
from qdash.workflow.engine import ExecutionRunner
from qdash.workflow.service._internal import run_identity
from qdash.workflow.service._internal.lifecycle import (
    is_cancellation,
    is_external_termination,
)
from qdash.workflow.service._internal.runtime.execution_config import (
    build_execution_config,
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
    from qdash.workflow.engine.task.context import TaskRunContext
    from qdash.workflow.service._internal.settings import RuntimeSettings
    from qdash.workflow.service._internal.types import (
        GitHubPushResultsDict,
        HardwareReservationNoteDict,
    )
    from qdash.workflow.service.github import GitHubPushConfig


class _CalibrationRuntime(Protocol):
    """The members of ``CalibrationRuntime`` this module reads and sets.

    A structural mirror, so this module never imports :mod:`.runtime`, which imports it.
    """

    settings: RuntimeSettings
    qids: list[str] | None
    execution_id: str | None
    github_integration: GitHubIntegration | None
    execution_record: ExecutionRecord | None
    configuration_mode: str | None
    transform_record: ExecutionRecord | None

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
    def task_context(self) -> TaskRunContext | None: ...

    @property
    def backend(self) -> BaseBackend | None: ...

    @property
    def lock_acquired(self) -> bool: ...

    @property
    def reserved_scope(self) -> ExecutionResourceScope | None: ...

    def backend_mux_mapping(self, backend: type[BaseBackend]) -> MuxMapping | None: ...

    def resource_scope(self, parameters: dict[str, Any]) -> ExecutionResourceScope: ...

    def finish_calibration(
        self,
        update_chip_history: bool = True,
        push_to_github: bool | None = None,
    ) -> GitHubPushResultsDict | None: ...

    def fail_calibration(self, error_message: str = "") -> None: ...

    def cancel_calibration(self) -> None: ...

    def abandon_calibration(self) -> None: ...

    def initialize(self, qids: list[str], *, connect_backend: bool = True) -> None: ...

    def attach_runner(self, runner: ExecutionRunner) -> None: ...

    def ensure_execution_id(self) -> str: ...

    def acquire_resource_scope(self, scope: ExecutionResourceScope) -> None: ...

    def validate_resource_scope(self, parameters: dict[str, Any]) -> None: ...

    def release_lock_if_acquired(self) -> None: ...

    def release_resources(self, *, reset_initialized: bool = True) -> None: ...

    def calibration_note(self, run_name: str | None) -> dict[str, str]: ...

    def pull_github_config(self) -> str | None: ...


PULL_WAIT_SECONDS = 60.0
"""How long a run waits for another transaction on the configuration checkout."""

_Runtime = TypeVar("_Runtime", bound="_CalibrationRuntime")


def open_execution(
    runtime: _CalibrationRuntime, qids: list[str], *, connect_backend: bool = True
) -> None:
    """Create ``runtime``'s Execution state and backend for ``qids``.

    An owner reserves ``qids`` first unless it already holds a reservation;
    a worker validates ``qids`` against the reservation it borrows. The runtime
    calls this only while uninitialized and marks itself initialized when it returns.
    """
    runtime.qids = qids
    # Reject a MUX layout the backend cannot drive before any lock,
    # Execution or hardware session exists.
    execution_mux_mapping = runtime.backend_mux_mapping(backend_class(runtime.backend_name))
    flow_run_id = run_identity.read_flow_run_id_from_context()

    execution_id = runtime.ensure_execution_id()
    runtime.validate_resource_scope({"qids": qids})

    runtime.github_integration = GitHubIntegration(
        username=runtime.username,
        chip_id=runtime.chip_id,
        execution_id=execution_id,
        project_id=runtime.project_id,
        backend_name=runtime.backend_name,
    )

    # A run reserves its complete plan before any step starts. Later
    # step execution IDs never change the reservation owner or narrow scope.
    if not runtime.is_worker and not runtime.lock_acquired:
        runtime.acquire_resource_scope(runtime.resource_scope({"qids": qids}))

    # Interruptions before the caller holds a session also release the claim.
    try:
        note = execution_note(runtime, flow_run_id)

        config = build_execution_config(
            runtime.settings,
            qids=qids,
            execution_id=execution_id,
            note=note,
            worker=runtime.is_worker,
            connect_backend=connect_backend,
            mux_mapping=execution_mux_mapping,
            configuration_mode=runtime.configuration_mode,
        )
        # Keep ExecutionConfig's environment-backed default when no mode is set, and
        # hand the resolved value to this session's workers.
        runtime.configuration_mode = config.configuration_mode
        runner = ExecutionRunner(
            config=config,
            snapshot_loader=build_snapshot_loader(runtime.settings),
            github_pull_fn=runtime.pull_github_config,
            source_task_id=runtime.settings.snapshot.task_id,
        )
        runtime.attach_runner(runner)
        runner.initialize()
    except BaseException:
        runtime.release_lock_if_acquired()
        raise


def execution_note(runtime: _CalibrationRuntime, flow_run_id: str | None) -> dict[str, Any]:
    """The note of an Execution ``runtime`` opens: settings note, flow run, run identity
    and reservation."""
    note = dict(runtime.note or {})
    if flow_run_id is not None and flow_run_id != "":
        note["flow_run_id"] = flow_run_id
    if not runtime.is_worker:
        # Every owned step execution names its calibration session and run.
        note.update(runtime.calibration_note(runtime.flow_name))
    reserved_scope = runtime.reserved_scope
    if reserved_scope is not None:
        reservation: HardwareReservationNoteDict = {
            "chip_id": reserved_scope.chip_id,
            "resources": list(reserved_scope.resources),
            "exclusive": reserved_scope.exclusive,
        }
        note["hardware_reservation"] = reservation
    return note


def pull_github_config(runtime: _CalibrationRuntime) -> str | None:
    """Pull the GitHub configuration for the runner and return its commit id."""
    if not GitHubIntegration.check_credentials() or runtime.github_integration is None:
        get_run_logger().warning("GitHub credentials not configured, skipping pull")
        return None
    try:
        # A pull rewrites the files of every chip in the checkout.
        resources = hold_backend_resources(
            repository_claim("exclusive"),
            LeaseHolder(
                holder_id=f"config-pull:{runtime.execution_id}",
                description=f"the configuration pull of execution {runtime.execution_id}",
            ),
            wait_seconds=PULL_WAIT_SECONDS,
        )
    except Exception as error:
        get_run_logger().warning("Skipping the GitHub pull: %s", error)
        return None
    with resources:
        return runtime.github_integration.pull_config()


def publication_context(runtime: _CalibrationRuntime) -> PublicationContext:
    """Snapshot what publishing ``runtime``'s owned Execution reads."""
    record = runtime.execution_record
    if record is None:
        raise RuntimeError("ExecutionRecord not initialized")
    return PublicationContext(
        record=record,
        backend=runtime.backend,
        chip_id=runtime.chip_id,
        project_id=runtime.project_id,
        execution_id=runtime.execution_id,
        push_config=runtime.github_push_config,
        github_integration=runtime.github_integration,
    )


def finish(
    runtime: _CalibrationRuntime,
    *,
    update_chip_history: bool,
    push_to_github: bool | None,
) -> GitHubPushResultsDict | None:
    """Complete the owned Execution, publish it, and release the backend and lock.

    See :meth:`CalibrationRuntime.finish_calibration` for the arguments.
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
            raise RuntimeError("TaskRunContext not initialized")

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
        runtime.release_resources(reset_initialized=False)


def fail(runtime: _CalibrationRuntime, error_message: str) -> None:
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
        runtime.release_resources()


def cancel(runtime: _CalibrationRuntime) -> None:
    """Mark the owned Execution as cancelled and release its resources."""
    try:
        record = runtime.execution_record
        if runtime.is_worker or not record:
            return
        finalize_tasks_on_cancel(record, runtime.execution_id, get_run_logger())
        runtime.execution_record = record.reload().cancel()
    finally:
        runtime.release_resources()


def close_after(runtime: _CalibrationRuntime, exc: BaseException) -> None:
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

    See :meth:`CalibrationRuntime.owned_execution`.
    """
    if runtime.is_worker:
        raise RuntimeError("A worker session borrows its Execution and cannot own one")
    try:
        runtime.initialize(qids, connect_backend=connect_backend)
        yield runtime
        runtime.finish_calibration()
    except BaseException as exc:
        with contextlib.suppress(Exception):
            close_after(runtime, exc)
        raise


@contextlib.contextmanager
def transform_execution(runtime: _CalibrationRuntime) -> Generator[ExecutionRecord, None, None]:
    """Record a transform step in its own Execution, without hardware.

    See :meth:`CalibrationRuntime.transform_execution`.
    """
    if runtime.is_worker:
        raise RuntimeError("A worker session borrows its Execution and cannot own one")
    flow_run_id = run_identity.read_flow_run_id_from_context()
    execution_id = runtime.ensure_execution_id()
    record = create_transform_record(
        runtime.settings, execution_id=execution_id, note=execution_note(runtime, flow_run_id)
    )
    runtime.transform_record = record
    try:
        record.save()
        record.start()
        yield record
        runtime.transform_record = record.reload().complete()
    except BaseException as exc:
        with contextlib.suppress(Exception):
            close_transform_after(runtime, exc)
        raise


def close_transform_after(runtime: _CalibrationRuntime, exc: BaseException) -> None:
    """Record how a transform step's Execution ended; it holds no resource."""
    record = runtime.transform_record
    if record is None:
        return
    if is_cancellation(exc):
        get_run_logger().info("Execution was cancelled")
        runtime.transform_record = record.reload().cancel()
    elif is_external_termination(exc):
        get_run_logger().info(
            "Interrupted by a termination signal; "
            "leaving the execution for the flow run hooks to close"
        )
    else:
        runtime.transform_record = record.reload().fail(str(exc))
