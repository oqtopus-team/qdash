"""Open and close the Executions a :class:`CalibrationRuntime` runs in.

:func:`open_execution` reserves the targets (or validates a worker's borrowed
reservation) and starts the runner of a calibration step. An owner's Execution is
closed by exactly one terminal transition: :func:`finish`, :func:`fail` or
:func:`cancel`, or none after an external termination signal, which leaves it to the
Prefect terminal hooks. :func:`owned_execution` and :func:`transform_execution` pick
that transition from how their block ends. Workers borrow their owner's Execution and
never record a terminal status.

Callers open them through ``CalibrationRuntime.owned_execution`` and
``CalibrationRuntime.transform_execution``.
"""

from __future__ import annotations

import contextlib
import logging
import os
from typing import TYPE_CHECKING, Any, TypeVar

from prefect import get_run_logger

from qdash.workflow.backends.registry import backend_class
from qdash.workflow.execution import ExecutionRunner
from qdash.workflow.execution.config import (
    build_execution_config,
    build_snapshot_loader,
    create_transform_record,
)
from qdash.workflow.execution.task_finalization import (
    finalize_stale_running_tasks,
    finalize_tasks_on_cancel,
)
from qdash.workflow.service import run_identity
from qdash.workflow.service.github import GitHubIntegration
from qdash.workflow.service.lifecycle import is_cancellation, is_external_termination
from qdash.workflow.service.publication import PublicationContext, push_to_github_if_configured
from qdash.workflow.service.publication import update_chip_history as publish_chip_history

if TYPE_CHECKING:
    from collections.abc import Generator

    from qdash.workflow.execution.config import ExecutionConfig
    from qdash.workflow.execution.record.record import ExecutionRecord
    from qdash.workflow.execution.settings import RuntimeSettings
    from qdash.workflow.service.reservation import RuntimeReservation
    from qdash.workflow.service.runtime import CalibrationRuntime
    from qdash.workflow.service.topology import RuntimeTopology
    from qdash.workflow.service.types import HardwareReservationNoteDict


logger = logging.getLogger(__name__)

PLOTLY_RENDERER_ENV = "PLOTLY_RENDERER"

_LEFT_TO_HOOKS = (
    "Interrupted by a termination signal; leaving the execution for the flow run hooks to close"
)

_Runtime = TypeVar("_Runtime", bound="CalibrationRuntime")


def disable_interactive_plotly() -> None:
    """Make ``fig.show()`` a no-op unless ``PLOTLY_RENDERER`` names a renderer explicitly.

    Backend fitting helpers and tasks call ``fig.show()``. On a host with a discoverable
    browser (macOS, desktop Linux) Plotly then defaults to its ``"browser"`` renderer, which
    starts a local HTTP server per figure; with many MUXes running in parallel that exhausts
    socket buffers (``OSError: [Errno 55] No buffer space available``) and stalls the run.
    Workflow execution never has a viewer, so the renderer is disabled unless the operator
    chooses one.
    """
    if os.environ.get(PLOTLY_RENDERER_ENV, "").strip():
        return
    # Plotly reads this variable on first import and rejects a blank value, so a blank
    # setting is treated as unset rather than passed through.
    os.environ.pop(PLOTLY_RENDERER_ENV, None)
    try:
        import plotly.io as pio
    except ImportError:
        return
    if pio.renderers.default:
        logger.debug("Disabling Plotly renderer %r for headless execution", pio.renderers.default)
    pio.renderers.default = ""


def open_execution(
    runtime: CalibrationRuntime, qids: list[str], *, connect_backend: bool = True
) -> None:
    """Create ``runtime``'s Execution state and backend for ``qids``.

    An owner reserves ``qids`` first unless it already holds a reservation;
    a worker validates ``qids`` against the reservation it borrows. The runtime
    calls this only while uninitialized and marks itself initialized when it returns.
    """
    # Interruptions before the caller holds a session also release the claim.
    try:
        config = (
            worker_execution_config(
                runtime.settings,
                qids,
                execution_id=runtime.ensure_execution_id(),
                reservation=runtime.reservation,
                topology=runtime.topology,
                note=execution_note(runtime),
                connect_backend=connect_backend,
            )
            if runtime.is_worker
            else _owner_execution_config(runtime, qids, connect_backend=connect_backend)
        )
        # The backend's default mode is resolved once, here, and inherited by the workers.
        runtime.settings = runtime.settings.with_configuration_mode(config.configuration_mode)
        # Kept before it initializes, so a runner whose initialization fails still exposes
        # the Execution it opened to the failure handling.
        runtime.runner = ExecutionRunner(
            config=config,
            snapshot_loader=build_snapshot_loader(runtime.settings),
            github_pull_fn=lambda: pull_github_config(runtime),
            source_task_id=runtime.settings.snapshot.task_id,
        )
        runtime.runner.initialize()
    except BaseException:
        runtime.release_lock_if_acquired()
        raise


def worker_execution_config(
    settings: RuntimeSettings,
    qids: list[str],
    *,
    execution_id: str,
    reservation: RuntimeReservation,
    topology: RuntimeTopology,
    note: dict[str, Any],
    connect_backend: bool,
) -> ExecutionConfig:
    """What a worker process sets its backend up with, borrowing its owner's Execution.

    Raises:
        MuxMappingError: The backend cannot drive the chip's MUX layout.
        RuntimeError: The owner's reservation does not cover ``qids``.
    """
    disable_interactive_plotly()
    mux_mapping = topology.backend_mux_mapping(backend_class(settings.backend_name))
    reservation.validate({"qids": qids}, topology.resource_scope)
    return build_execution_config(
        settings,
        qids=qids,
        execution_id=execution_id,
        note=note,
        worker=True,
        connect_backend=connect_backend,
        mux_mapping=mux_mapping,
        configuration_mode=settings.configuration_mode,
    )


def _owner_execution_config(
    runtime: CalibrationRuntime, qids: list[str], *, connect_backend: bool
) -> ExecutionConfig:
    """What an owner opens its Execution with, once it holds the hardware of ``qids``."""
    disable_interactive_plotly()
    settings = runtime.settings
    # Reject a MUX layout the backend cannot drive before any lock,
    # Execution or hardware session exists.
    mux_mapping = runtime.topology.backend_mux_mapping(backend_class(settings.backend_name))
    execution_id = runtime.ensure_execution_id()
    runtime.validate_resource_scope({"qids": qids})
    # A run reserves its complete plan before any step starts. Later
    # step execution IDs never change the reservation owner or narrow scope.
    if not runtime.reservation.lock_acquired:
        runtime.acquire_resource_scope(runtime.topology.resource_scope({"qids": qids}))
    return build_execution_config(
        settings,
        qids=qids,
        execution_id=execution_id,
        note=execution_note(runtime),
        worker=False,
        connect_backend=connect_backend,
        mux_mapping=mux_mapping,
        configuration_mode=settings.configuration_mode,
    )


def execution_note(runtime: CalibrationRuntime) -> dict[str, Any]:
    """The note of an Execution ``runtime`` opens: settings note, flow run, run identity
    and reservation."""
    settings = runtime.settings
    note = dict(settings.note or {})
    flow_run_id = run_identity.read_flow_run_id_from_context()
    if flow_run_id is not None and flow_run_id != "":
        note["flow_run_id"] = flow_run_id
    if not runtime.is_worker:
        # Every owned step execution names its calibration session and run.
        note.update(
            run_identity.calibration_note(
                project_id=settings.project_id,
                chip_id=settings.chip_id,
                username=settings.username,
                run_name=settings.flow_name,
            )
        )
    reserved_scope = runtime.reservation.reserved_scope
    if reserved_scope is not None:
        reservation: HardwareReservationNoteDict = {
            "chip_id": reserved_scope.chip_id,
            "resources": list(reserved_scope.resources),
            "exclusive": reserved_scope.exclusive,
        }
        note["hardware_reservation"] = reservation
    return note


def github_integration(runtime: CalibrationRuntime) -> GitHubIntegration:
    """The configuration repository, as ``runtime``'s open Execution pulls and pushes it."""
    if runtime.execution_id is None:
        raise RuntimeError("GitHub sync needs an open Execution")
    return GitHubIntegration(
        username=runtime.username,
        chip_id=runtime.chip_id,
        execution_id=runtime.execution_id,
        project_id=runtime.project_id,
        backend_name=runtime.backend_name,
    )


def pull_github_config(runtime: CalibrationRuntime) -> str | None:
    """Pull the GitHub configuration for the runner and return its commit id."""
    if not GitHubIntegration.check_credentials():
        get_run_logger().warning("GitHub credentials not configured, skipping pull")
        return None
    return github_integration(runtime).pull_config()


def finish(runtime: CalibrationRuntime) -> None:
    """Complete the owned Execution, publish it (chip history, GitHub push), and release the
    backend and lock."""
    logger = get_run_logger()
    try:
        record = runtime.execution_record
        if record is None:
            raise RuntimeError("ExecutionRecord not initialized")
        finalize_stale_running_tasks(record, runtime.execution_id, logger)
        record = record.reload().complete()
        runtime.execution_record = record
        publish_chip_history(
            username=runtime.username,
            chip_id=runtime.chip_id,
            project_id=runtime.project_id,
            logger=logger,
        )
        push_to_github_if_configured(
            PublicationContext(
                record=record,
                backend=runtime.backend,
                chip_id=runtime.chip_id,
                project_id=runtime.project_id,
                execution_id=runtime.execution_id,
                push_config=runtime.settings.github.push,
                github_integration=github_integration(runtime),
            ),
            logger,
        )
    finally:
        # A completed session stays initialized; only fail, cancel and abandon reset it.
        runtime.release_resources(reset_initialized=False)


def fail(runtime: CalibrationRuntime, error_message: str) -> None:
    """Mark the owned Execution as failed and release its resources."""
    try:
        record = runtime.execution_record
        if record is None:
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


def cancel(runtime: CalibrationRuntime) -> None:
    """Mark the owned Execution as cancelled and release its resources."""
    try:
        record = runtime.execution_record
        if record is None:
            return
        finalize_tasks_on_cancel(record, runtime.execution_id, get_run_logger())
        runtime.execution_record = record.reload().cancel()
    finally:
        runtime.release_resources()


def close_after(runtime: CalibrationRuntime, exc: BaseException) -> None:
    """Record how an owned Execution ended and release its resources."""
    run_logger = get_run_logger()
    if is_cancellation(exc):
        run_logger.info("Execution was cancelled")
        cancel(runtime)
    elif is_external_termination(exc):
        # Whether the run was cancelled or killed is only known from the flow run's
        # terminal state, which the hooks and the API reconciliation read.
        run_logger.info(_LEFT_TO_HOOKS)
        runtime.release_resources()
    else:
        fail(runtime, str(exc))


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
        finish(runtime)
    except BaseException as exc:
        with contextlib.suppress(Exception):
            close_after(runtime, exc)
        raise


@contextlib.contextmanager
def transform_execution(runtime: CalibrationRuntime) -> Generator[ExecutionRecord, None, None]:
    """Record a transform step in its own Execution, without hardware.

    See :meth:`CalibrationRuntime.transform_execution`.
    """
    if runtime.is_worker:
        raise RuntimeError("A worker session borrows its Execution and cannot own one")
    execution_id = runtime.ensure_execution_id()
    record = create_transform_record(
        runtime.settings, execution_id=execution_id, note=execution_note(runtime)
    )
    try:
        record.save()
        record.start()
        yield record
        record.reload().complete()
    except BaseException as exc:
        with contextlib.suppress(Exception):
            _close_transform_after(record, exc)
        raise


def _close_transform_after(record: ExecutionRecord, exc: BaseException) -> None:
    """Record how a transform step's Execution ended; it holds no resource."""
    if is_cancellation(exc):
        get_run_logger().info("Execution was cancelled")
        record.reload().cancel()
    elif is_external_termination(exc):
        get_run_logger().info(_LEFT_TO_HOOKS)
    else:
        record.reload().fail(str(exc))
