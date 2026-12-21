"""Build the Execution an ``ExecutionRuntime`` opens: runner config or history only."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from qdash.plugin_sdk import SessionModeCapability
from qdash.workflow.backends.adapters import resolve_backend_class_capability
from qdash.workflow.backends.registry import backend_class
from qdash.workflow.engine import CalibConfig
from qdash.workflow.engine.execution.record import ExecutionRecord

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.common.mux_mapping import MuxMapping
    from qdash.plugin_sdk import BaseTask
    from qdash.workflow.engine.task.snapshot_loader import SnapshotParameterLoader
    from qdash.workflow.service._internal.settings import RuntimeSettings

logger = logging.getLogger(__name__)


def build_calib_config(
    settings: RuntimeSettings,
    *,
    qids: list[str],
    execution_id: str,
    note: dict[str, Any],
    worker: bool,
    connect_backend: bool,
    mux_mapping: MuxMapping | None,
    configuration_mode: str | None,
    project_tasks: Mapping[str, type[BaseTask]] | None = None,
) -> CalibConfig:
    """The runner configuration for ``qids`` under ``settings``.

    ``project_tasks`` holds the classes of the tasks the runtime's project defines.

    ``configuration_mode`` overrides the ``default_mode`` of the backend's
    ``SessionModeCapability``; ``None`` keeps that default. A worker
    skips Execution creation because it borrows its owner's.
    """
    return CalibConfig(
        username=settings.username,
        chip_id=settings.chip_id,
        qids=qids,
        execution_id=execution_id,
        backend_name=settings.backend_name,
        flow_name=settings.flow_name,
        tags=settings.tags,
        note=note,
        project_id=settings.project_id,
        enable_github_pull=settings.github.pull,
        skip_execution=worker,
        connect_backend=connect_backend,
        default_run_parameters=settings.default_run_parameters,
        task_parameters=settings.task_defaults,
        force_update_params=settings.force_update_params,
        mux_mapping=mux_mapping,
        project_tasks=dict(project_tasks or {}),
        configuration_mode=(
            configuration_mode
            if configuration_mode is not None
            else _default_configuration_mode(settings.backend_name)
        ),
    )


def _default_configuration_mode(backend_name: str | None) -> str | None:
    session_mode = resolve_backend_class_capability(
        backend_class(backend_name), SessionModeCapability
    )
    return None if session_mode is None else session_mode.default_mode


def build_snapshot_loader(settings: RuntimeSettings) -> SnapshotParameterLoader | None:
    """The parameter loader of a snapshot re-execution, or ``None`` for a normal run."""
    snapshot = settings.snapshot
    if not snapshot.active:
        return None
    from qdash.workflow.engine.task.snapshot_loader import SnapshotParameterLoader

    loader = SnapshotParameterLoader(
        source_execution_id=snapshot.execution_id,
        project_id=settings.project_id,
        source_task_id=snapshot.task_id,
        snapshot_exempt_tasks=set(snapshot.exempt_tasks),
    )
    logger.info(
        "Created SnapshotParameterLoader for source_task_id=%s, source_execution_id=%s",
        snapshot.task_id,
        snapshot.execution_id,
    )
    return loader


def create_transform_record(
    settings: RuntimeSettings, *, execution_id: str, note: dict[str, Any]
) -> ExecutionRecord:
    """An unsaved, history-only Execution for a transform step: no backend or tasks."""
    from qdash.workflow.paths import get_path_resolver

    name = settings.flow_name or "Python Flow Execution"
    return ExecutionRecord.create(
        username=settings.username,
        execution_id=execution_id,
        calib_data_path=str(
            get_path_resolver().execution_data_dir(
                settings.project_id, settings.chip_id, execution_id
            )
        ),
        chip_id=settings.chip_id,
        name=name,
        tags=settings.tags if settings.tags is not None else [name],
        note=note,
        project_id=settings.project_id,
    )
