"""System flow for single-task re-execution.

This flow is registered as a Prefect deployment on worker startup
and allows re-executing a single calibration task from the task detail page.

Unlike user flows, this flow does not require a FlowDocument to exist.
It is always available as a system deployment.

This top-level flow owns its hardware reservation and its Execution through the
same session lifecycle as a step of a run, Configure included: success, failure
and cancellation close the Execution and release the reservation in process.
Its terminal hooks release the reservation when the process is terminated
before that cleanup runs. The shared finalizer preserves reservations belonging
to other executions.
"""

from __future__ import annotations

import warnings
from typing import TYPE_CHECKING, Any, NamedTuple

from prefect import flow, get_run_logger

from qdash.common.config.plugins import get_default_backend
from qdash.datamodel.task_settings import (
    LEGACY_UPDATE_CALIBRATION_PARAMETERS_DEPRECATION,
    TaskParametersDict,
    resolve_update_calibration_parameters_alias,
)
from qdash.workflow.planning.task_parameters import (
    UPDATE_CALIBRATION_PARAMETERS,
    merge_task_parameters,
    normalize_task_parameters,
    task_parameters_from_run_parameters,
)
from qdash.workflow.service._internal.lifecycle import (
    on_flow_cancellation,
    on_flow_crashed,
    on_flow_failure,
)
from qdash.workflow.service._internal.runs import run_single_task
from qdash.workflow.service._internal.settings import (
    GitHubPolicy,
    RuntimeSettings,
    SnapshotSource,
)
from qdash.workflow.service.context import resolve_calib_context

if TYPE_CHECKING:
    from logging import Logger, LoggerAdapter

    _RunLogger = Logger | LoggerAdapter[Logger]


class _ResolvedWriteback(NamedTuple):
    """The write-back control of a single-task run and its settings with nested values removed."""

    update_calibration_parameters: bool
    parameter_overrides: dict[str, Any] | None
    task_run_parameters: dict[str, dict[str, Any]] | None


class _NestedWriteback(NamedTuple):
    """Nested write-back values, keyed by where they were found, and the stripped settings."""

    values: dict[str, Any]
    parameter_overrides: dict[str, Any] | None
    task_run_parameters: dict[str, dict[str, Any]] | None


def _warn_deprecated(message: str, logger: _RunLogger) -> None:
    # stacklevel=3 attributes the warning to the flow body, past this helper and its caller.
    warnings.warn(message, DeprecationWarning, stacklevel=3)
    logger.warning(message)


def _strip_nested_writeback(
    executed: list[str],
    parameter_overrides: dict[str, Any] | None,
    task_run_parameters: dict[str, dict[str, Any]] | None,
) -> _NestedWriteback:
    """Pop ``update_calibration_parameters`` out of the settings of the executed calls."""
    nested: dict[str, Any] = {}
    overrides = dict(parameter_overrides) if parameter_overrides is not None else None
    if overrides is not None and UPDATE_CALIBRATION_PARAMETERS in overrides:
        nested["parameter_overrides"] = overrides.pop(UPDATE_CALIBRATION_PARAMETERS)
    run_parameters = (
        {name: dict(entries) for name, entries in task_run_parameters.items()}
        if isinstance(task_run_parameters, dict)
        else task_run_parameters
    )
    if isinstance(run_parameters, dict):
        for name in executed:
            entries = run_parameters.get(name)
            if isinstance(entries, dict) and UPDATE_CALIBRATION_PARAMETERS in entries:
                nested[f"task_run_parameters[{name!r}]"] = entries.pop(
                    UPDATE_CALIBRATION_PARAMETERS
                )
    return _NestedWriteback(nested, overrides, run_parameters)


def _reconcile_nested_writeback(top_level: bool | None, nested: dict[str, Any]) -> bool:
    """The control that nested values agreeing with ``top_level`` (or each other) select."""
    for source, value in nested.items():
        if not isinstance(value, bool):
            raise ValueError(  # noqa: TRY004  # invalid flow parameter, like the conflict checks
                f"{source}.update_calibration_parameters must be a boolean"
            )
    sources = ", ".join(f"{source}={value}" for source, value in nested.items())
    if top_level is not None:
        conflicting = {s: v for s, v in nested.items() if v is not top_level}
        if conflicting:
            raise ValueError(
                f"update_calibration_parameters={top_level} conflicts with the nested "
                f"update_calibration_parameters in {sources}; remove the nested value and "
                "set only the top-level update_calibration_parameters"
            )
        return top_level
    if len(set(nested.values())) > 1:
        raise ValueError(
            f"Nested update_calibration_parameters values disagree ({sources}); one "
            "control applies to every call of a single-task run, so set only the "
            "top-level update_calibration_parameters"
        )
    return bool(next(iter(nested.values())))


def _resolve_single_task_writeback(
    task_name: str,
    *,
    update_calibration_parameters: bool | None,
    persist_output_parameters: bool | None,
    parameter_overrides: dict[str, Any] | None,
    task_run_parameters: dict[str, dict[str, Any]] | None,
    reconfigure: bool,
) -> _ResolvedWriteback:
    """Resolve the one write-back control of a single-task run.

    The top-level ``update_calibration_parameters`` controls the requested task
    and the optional Configure call. Two migration inputs are still read:

    - the deprecated top-level ``persist_output_parameters`` alias;
    - an ``update_calibration_parameters`` nested in ``parameter_overrides`` or
      in the ``task_run_parameters`` entry of a call this run executes.

    A nested value that matches the top-level control is redundant; one that
    differs is rejected. Without a top-level control, nested values that agree
    become the control. Every legacy form warns. Nested values are stripped from
    the returned settings so they cannot override the control. Raises
    ``ValueError`` before any hardware session exists.
    """
    logger = get_run_logger()
    top_level = resolve_update_calibration_parameters_alias(
        update_calibration_parameters, persist_output_parameters
    )
    if persist_output_parameters is not None:
        _warn_deprecated(LEGACY_UPDATE_CALIBRATION_PARAMETERS_DEPRECATION, logger)

    executed = [task_name, *(["Configure"] if reconfigure else [])]
    nested = _strip_nested_writeback(executed, parameter_overrides, task_run_parameters)
    if not nested.values:
        return _ResolvedWriteback(
            True if top_level is None else top_level,
            nested.parameter_overrides,
            nested.task_run_parameters,
        )

    effective = _reconcile_nested_writeback(top_level, nested.values)
    sources = ", ".join(f"{source}={value}" for source, value in nested.values.items())
    _warn_deprecated(
        f"A nested update_calibration_parameters ({sources}) is deprecated for single-task "
        "runs and will be removed; set the top-level update_calibration_parameters instead",
        logger,
    )
    return _ResolvedWriteback(effective, nested.parameter_overrides, nested.task_run_parameters)


def _single_task_defaults(task_name: str, writeback: _ResolvedWriteback) -> TaskParametersDict:
    """Return the per-task defaults of one single-task run.

    The run's resolved ``update_calibration_parameters`` applies to the requested
    task; nested values are already stripped by ``_resolve_single_task_writeback``.
    """
    control = normalize_task_parameters(
        {task_name: {UPDATE_CALIBRATION_PARAMETERS: writeback.update_calibration_parameters}}
    )
    requested = [
        task_parameters_from_run_parameters(writeback.task_run_parameters),
        # Request overrides ({"input": ..., "run": ...}) apply to the requested task.
        normalize_task_parameters({task_name: writeback.parameter_overrides or {}}),
    ]
    return merge_task_parameters(*requested, control)


def _publication_policy(
    backend_name: str | None, update_calibration_parameters: bool
) -> GitHubPolicy:
    """The deployment's GitHub policy, with push disabled when nothing is written back.

    Only write-back controls publication; the legacy ``update_params`` flag has no effect.
    """
    deployment = GitHubPolicy.from_deployment(backend_name or get_default_backend())
    return deployment.model_copy(
        update={
            "push": deployment.push.model_copy(
                update={"enabled": update_calibration_parameters and deployment.push.enabled}
            )
        }
    )


def _snapshot_source(
    task_name: str,
    *,
    source_execution_id: str | None,
    source_task_id: str | None,
    reconfigure: bool,
    has_run_parameters: bool,
) -> SnapshotSource:
    snapshot_exempt_tasks = {"Configure"} if reconfigure else set()
    if source_execution_id is None and has_run_parameters:
        # Catalog runs can keep a source result for provenance without restoring its parameters.
        snapshot_exempt_tasks.add(task_name)
    return SnapshotSource(
        execution_id=source_execution_id,
        task_id=source_task_id,
        exempt_tasks=frozenset(snapshot_exempt_tasks),
    )


@flow(
    name="single-task-executor",
    on_cancellation=[on_flow_cancellation],
    on_failure=[on_flow_failure],
    on_crashed=[on_flow_crashed],
)
def single_task_executor(
    username: str,
    chip_id: str,
    qid: str,
    task_name: str,
    source_execution_id: str | None = None,
    project_id: str | None = None,
    flow_name: str | None = None,
    tags: list[str] | None = None,
    source_task_id: str | None = None,
    parameter_overrides: dict[str, dict[str, Any]] | None = None,
    update_params: bool = True,
    update_calibration_parameters: bool | None = None,
    reconfigure: bool = False,
    backend_name: str | None = None,
    default_run_parameters: dict[str, Any] | None = None,
    task_run_parameters: dict[str, dict[str, Any]] | None = None,
    persist_output_parameters: bool | None = None,
) -> dict[str, Any]:
    """Execute a single calibration task.

    This system flow runs one task for one qubit, using snapshot parameters
    from a previous execution. It is designed to be triggered from the
    task detail page's "Re-execute" button.

    Args:
        username: User name
        chip_id: Chip ID
        qid: Qubit ID to calibrate
        task_name: Name of the task to execute (e.g., 'CheckRabi')
        source_execution_id: Execution ID to load snapshot parameters from
        project_id: Project ID (auto-injected)
        flow_name: Flow name for display (auto-injected)
        tags: Tags for categorization
        source_task_id: Task result ID that triggered this re-execution
        parameter_overrides: Overrides for the requested task, shaped as
            ``{"input": {...}, "run": {...}}``. They become that task's entry in
            ``task_parameters`` and are applied on top of the source snapshot.
        update_params: Accepted for API and deployment compatibility and ignored. A
            result that fails validation or its R² check never updates backend
            parameters; ``update_calibration_parameters`` controls write-back.
        update_calibration_parameters: Whether validated outputs of the requested
            task and the optional Configure call replace the current calibration
            values. Task history, figures and raw data are saved either way.
            False also disables GitHub push. Defaults to True when omitted.
        default_run_parameters: Shared fallback run parameters for compatibility.
        task_run_parameters: Explicit run parameters keyed by task name.
        persist_output_parameters: Deprecated alias of
            ``update_calibration_parameters`` kept for runs queued by older API
            servers. It warns, conflicts with a different canonical value raise
            ``ValueError``, and it will be removed.

    Raises:
        ValueError: The write-back controls conflict. Raised before the
            calibration session or hardware is touched.

    Returns:
        Task execution result dictionary
    """
    writeback = _resolve_single_task_writeback(
        task_name,
        update_calibration_parameters=update_calibration_parameters,
        persist_output_parameters=persist_output_parameters,
        parameter_overrides=parameter_overrides,
        task_run_parameters=task_run_parameters,
        reconfigure=reconfigure,
    )
    logger = get_run_logger()
    logger.info(
        "Single-task executor: task=%s, qid=%s, source=%s, chip=%s",
        task_name,
        qid,
        source_execution_id,
        chip_id,
    )

    # Resolve everything derived from the request before the context lookup touches the
    # database, so a malformed request is rejected first.
    github = _publication_policy(backend_name, writeback.update_calibration_parameters)
    snapshot = _snapshot_source(
        task_name,
        source_execution_id=source_execution_id,
        source_task_id=source_task_id,
        reconfigure=reconfigure,
        has_run_parameters=(
            default_run_parameters is not None or writeback.task_run_parameters is not None
        ),
    )
    task_defaults = _single_task_defaults(task_name, writeback)
    context = resolve_calib_context(username, chip_id, project_id=project_id, backend=backend_name)
    settings = RuntimeSettings(
        username=context.username,
        chip_id=context.chip_id,
        project_id=context.project_id,
        backend_name=context.backend_name,
        flow_name=flow_name or f"re-execute:{task_name}",
        tags=tags,
        default_run_parameters=default_run_parameters or {},
        task_defaults=task_defaults,
        snapshot=snapshot,
        github=github,
    )

    try:
        result = run_single_task(
            settings,
            qid=qid,
            task_name=task_name,
            reconfigure=reconfigure,
            update_calibration_parameters=writeback.update_calibration_parameters,
        )
    except BaseException as e:
        logger.exception("Single-task executor ended without completing: %s", type(e).__name__)
        raise
    logger.info("Single-task executor completed: %s / %s", task_name, qid)
    return result
