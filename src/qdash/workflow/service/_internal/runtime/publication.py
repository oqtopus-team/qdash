"""Publish a finished calibration Execution: chip history, note export, params sync and GitHub push.

An owner runtime publishes its Execution once it completes. Parallel strategies run
isolated child sessions whose in-memory calib_data never reaches the owner, so the
owner first rebuilds calib_data from completed task results. That says which parameters this
execution published; their values come from the calibration database, which may hold newer
ones by now. The owner syncs them into the backend params YAML files and pushes only the files
this execution touched, holding the backend's leases for both steps.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from qdash.plugin_sdk import ParameterModel
from qdash.repository.backend_apply_lease import (
    BackendApplyLeaseLostError,
    BackendApplyLeaseStore,
    HeldBackendResources,
    LeaseHolder,
    MongoBackendApplyLeaseStore,
    chip_claims,
    hold_backend_resources,
)
from qdash.repository.calibration_state import (
    CalibrationStateStore,
    MongoCalibrationStateStore,
)
from qdash.workflow.backends.adapters import backend_params_updater
from qdash.workflow.service._internal.runtime.params_sync import ParamsSync
from qdash.workflow.service.github import ConfigFileType, GitHubIntegration, GitHubPushConfig

PublishedOutputKeys = set[tuple[str, str]]
"""``(task_id, published parameter name)`` of outputs a completed task wrote to the database."""

# How long a publication waits for another transaction on the backend's parameters.
_RESOURCE_WAIT_SECONDS: Final = 120.0

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseBackend
    from qdash.workflow.engine.execution.record import ExecutionRecord
    from qdash.workflow.service._internal.types import GitHubPushResultsDict


@dataclass(frozen=True)
class PublicationContext:
    """What publication reads from the owner runtime of one Execution.

    ``push_config`` is shared by every step run on the runtime and must not
    be mutated here.
    """

    record: ExecutionRecord
    backend: BaseBackend | None
    chip_id: str
    project_id: str
    execution_id: str | None
    push_config: GitHubPushConfig
    github_integration: GitHubIntegration | None
    calibration_state: CalibrationStateStore = field(default_factory=MongoCalibrationStateStore)
    leases: BackendApplyLeaseStore = field(default_factory=MongoBackendApplyLeaseStore)


def push_to_github_if_configured(
    context: PublicationContext, logger: Any, push_to_github: bool | None
) -> GitHubPushResultsDict | None:
    """Push results to GitHub if configured."""
    should_push = push_to_github if push_to_github is not None else context.push_config.enabled
    if not should_push:
        return None

    try:
        # A push resets the whole checkout, so it excludes every other user of it.
        resources = hold_backend_resources(
            chip_claims(context.chip_id, repository="exclusive"),
            LeaseHolder(
                holder_id=f"publication:{context.execution_id}",
                description=f"the publication of execution {context.execution_id}",
            ),
            wait_seconds=_RESOURCE_WAIT_SECONDS,
            store=context.leases,
        )
    except Exception as e:
        logger.exception("Skipping the GitHub push")
        return {"error": str(e)}
    with resources:
        try:
            synced = sync_backend_params_before_push(context, logger, resources)
        except BackendApplyLeaseLostError as e:
            logger.exception("Stopped the params sync and skipped the GitHub push")
            return {"error": str(e)}
        return _push(context, logger, resources, synced)


def _push(
    context: PublicationContext,
    logger: Any,
    resources: HeldBackendResources,
    synced: SyncedPush,
) -> GitHubPushResultsDict | None:
    """Push the files ``synced`` allows, while ``resources`` are held."""
    record = context.record
    if not GitHubIntegration.check_credentials() or context.github_integration is None:
        logger.warning("GitHub credentials not configured, skipping push")
        return None
    try:
        resources.renew()
        push_results = context.github_integration.push_files(synced.push_config)
        if synced.problem is not None:
            push_results["error"] = synced.problem
        if push_results:
            # ExecutionNote types this field as dict[str, Any], which a TypedDict is not.
            record.note.github_push_results = dict(push_results)
            record.save()
            logger.info("GitHub push completed: %s", push_results)
    except Exception as e:
        logger.exception("Failed to push to GitHub")
        return {"error": str(e)}
    return push_results


@dataclass(frozen=True)
class SyncedPush:
    """What may be pushed after a sync, and why something is withheld, if anything is."""

    push_config: GitHubPushConfig
    problem: str | None = None


def sync_backend_params_before_push(
    context: PublicationContext, logger: Any, resources: HeldBackendResources
) -> SyncedPush:
    """Sync recent calibration results into backend YAML params prior to GitHub push.

    What this execution published decides which parameters are synced, and the calibration
    database decides their values; see :class:`ParamsSync`. A file that may hold an outdated
    value is withheld from the push. When it is unknown which ones may, or ``params_file_names``
    is None and so names no file to leave out, every params file is.

    ``params_file_names`` is narrowed to the files this execution touched on a copy, because
    run steps share ``context.push_config``: narrowing it in place would leave later steps
    with only the files an earlier step touched.

    Raises
    ------
    BackendApplyLeaseLostError
        ``resources`` were taken over during the sync, so nothing may be written or pushed.
    """
    push_config = context.push_config
    published = merge_task_result_calib_data_before_push(context, logger)
    if published is None and context.execution_id not in (None, ""):
        # Without the history it is unknown which parameters the execution published.
        problem = (
            "Withheld every params file from the push: the task results of execution "
            f"{context.execution_id} could not be read"
        )
        logger.warning(problem)
        return SyncedPush(_without_params(push_config), problem)
    if context.backend is None:
        return SyncedPush(push_config)
    updater = backend_params_updater(context.backend, context.chip_id)
    if updater is None:
        return SyncedPush(push_config)

    publishable: dict[str, dict[str, Any]] = {}
    for qid, all_params in context.record.calib_data.qubit.items():
        if "-" in qid:
            continue
        params = _publishable_params(context.execution_id, qid, all_params, published, logger)
        if params:
            publishable[qid] = params
    result = ParamsSync(
        context.calibration_state,
        updater,
        resources,
        project_id=context.project_id,
        chip_id=context.chip_id,
    ).run(publishable)

    problem: str | None = None
    if result.every_file_withheld or result.withheld:
        withheld = "every params file"
        if not result.every_file_withheld and push_config.params_file_names is not None:
            withheld = ", ".join(sorted(result.withheld))
        problem = f"Withheld {withheld} from the push: {'; '.join(result.problems)}"
        logger.warning(problem)
    elif result.problems:
        logger.warning("Not synced to any params file: %s", "; ".join(result.problems))

    configured = push_config.params_file_names
    if result.every_file_withheld or (configured is None and result.withheld):
        return SyncedPush(_without_params(push_config), problem)
    if configured is None:
        return SyncedPush(push_config)
    skipped = sorted(set(configured) - result.files - result.withheld)
    if skipped:
        logger.info("Skipping params files not touched by this calibration: %s", ", ".join(skipped))
    names = [file_name for file_name in configured if file_name in result.files]
    return SyncedPush(push_config.model_copy(update={"params_file_names": names}), problem)


def _without_params(push_config: GitHubPushConfig) -> GitHubPushConfig:
    """``push_config`` for a push of everything but the params files."""
    return push_config.model_copy(
        update={
            "file_types": [
                file_type
                for file_type in push_config.file_types
                if file_type != ConfigFileType.ALL_PARAMS
            ]
        }
    )


def _producer(parameter: object) -> tuple[str, str]:
    """The ``(execution_id, task_id)`` recorded on a calib_data entry, empty when absent."""
    if isinstance(parameter, ParameterModel):
        return parameter.execution_id, parameter.task_id
    if isinstance(parameter, dict):
        return str(parameter.get("execution_id") or ""), str(parameter.get("task_id") or "")
    return "", ""


def _publishable_params(
    execution_id: str | None,
    qid: str,
    params: dict[str, Any],
    published: PublishedOutputKeys | None,
    logger: Any,
) -> dict[str, Any]:
    """Drop calib_data entries of this execution that no completed task wrote to the database.

    A failed, rejected, or staged result must never reach the params YAML files,
    even if it was left in calib_data. An entry produced by one of this
    execution's tasks syncs only when that task's result history shows it as a
    completed, database-updated output. Entries from other executions or without
    producer metadata are kept, and so is every entry without an execution
    (``published`` is None).
    """
    if execution_id is None or execution_id == "" or published is None:
        return params
    kept: dict[str, Any] = {}
    for name, parameter in params.items():
        producer_execution_id, producer_task_id = _producer(parameter)
        if (
            producer_execution_id == execution_id
            and producer_task_id
            and (producer_task_id, name) not in published
        ):
            logger.warning(
                "Not syncing %s for qid=%s: task %s did not publish it to the database",
                name,
                qid,
                producer_task_id,
            )
            continue
        kept[name] = parameter
    return kept


def merge_task_result_calib_data_before_push(
    context: PublicationContext, logger: Any
) -> PublishedOutputKeys | None:
    """Reload completed task outputs into the owner's calib_data before GitHub push.

    Parallel strategies run isolated child sessions. Those sessions persist
    task result history rows, but their in-memory calib_data does not
    flow back to the parent process. Rebuild the parent in-memory calib_data
    from completed task results before deciding which params YAML files changed.

    Returns
    -------
    PublishedOutputKeys | None
        The outputs this execution's completed tasks wrote to the database, or
        None when there is no execution ID or the task results could not be read.
    """
    record = context.record
    execution_id = context.execution_id
    if execution_id is None or execution_id == "":
        return None

    try:
        from qdash.datamodel.task import CalibDataModel, TaskResultOutputParameterModel
        from qdash.plugin_sdk import ParameterModel, TaskTypes
        from qdash.repository.task_result_history import MongoTaskResultHistoryRepository

        docs = MongoTaskResultHistoryRepository().list_by_execution(
            project_id=context.project_id,
            execution_id=execution_id,
            order_by="end_at",
            completed_only=True,
        )

        calib_data = CalibDataModel()
        published_keys: PublishedOutputKeys = set()
        names_by_task: dict[tuple[str, str, str], set[str]] = {}
        name_owner: dict[tuple[str, str, str], tuple[str, str, str]] = {}
        stale_names: set[tuple[str, str, str]] = set()
        for doc in docs:
            if not doc.qid or not doc.output_parameters:
                continue

            published_by_doc: dict[str, ParameterModel] = {}
            for name, value in doc.output_parameters.items():
                try:
                    output_parameter = (
                        value
                        if isinstance(value, TaskResultOutputParameterModel)
                        else TaskResultOutputParameterModel.model_validate(value)
                    )
                    if not output_parameter.database_updated:
                        continue
                    parameter = ParameterModel.model_validate(
                        output_parameter.model_dump(exclude_none=True)
                    )
                except Exception:
                    logger.debug(
                        "Skipping invalid output parameter %s from task_id=%s",
                        name,
                        doc.task_id,
                        exc_info=True,
                    )
                    continue

                # Key by the published calibration parameter names recorded at
                # save time, matching the in-memory calib_data of the task run.
                # Results persisted before per-destination metadata existed only
                # carry the output name.
                if output_parameter.database_updates:
                    published_targets = [
                        (
                            str(update["parameter_name"]),
                            update.get("updated_value", parameter.value),
                        )
                        for update in output_parameter.database_updates
                        if update.get("updated") is True
                    ]
                else:
                    published_targets = [(name, parameter.value)]
                for published_name, published_value in published_targets:
                    published_by_doc[published_name] = parameter.model_copy(
                        update={"parameter_name": published_name, "value": published_value}
                    )

            if not published_by_doc:
                continue
            published_keys.update((doc.task_id, name) for name in published_by_doc)
            task_key = (doc.name, doc.task_type, doc.qid)
            previous_names = names_by_task.get(task_key, set())
            is_coupling = doc.task_type == TaskTypes.COUPLING or "-" in doc.qid
            target_data = calib_data.coupling if is_coupling else calib_data.qubit
            for old_name in previous_names - published_by_doc.keys():
                owner_key = (doc.task_type, doc.qid, old_name)
                if name_owner.get(owner_key) == task_key:
                    target_data.get(doc.qid, {}).pop(old_name, None)
                    stale_names.add(owner_key)
                    del name_owner[owner_key]
            for published_name, published in published_by_doc.items():
                owner_key = (doc.task_type, doc.qid, published_name)
                if is_coupling:
                    calib_data.put_coupling_data(doc.qid, published_name, published)
                else:
                    calib_data.put_qubit_data(doc.qid, published_name, published)
                name_owner[owner_key] = task_key
                stale_names.discard(owner_key)
            names_by_task[task_key] = set(published_by_doc)

        if calib_data.qubit or calib_data.coupling:
            record.merge_calib_data(calib_data)
            logger.info(
                "Merged task result calib_data before GitHub push: %d qubit(s), %d coupling(s)",
                len(calib_data.qubit),
                len(calib_data.coupling),
            )
        current_data = record.calib_data
        for task_type, qid, stale_name in stale_names:
            target_data = (
                current_data.coupling
                if task_type == TaskTypes.COUPLING or "-" in qid
                else current_data.qubit
            )
            target_data.get(qid, {}).pop(stale_name, None)
    except Exception as exc:
        logger.warning("Failed to merge task result calib_data before push: %s", exc)
        return None
    return published_keys


def update_chip_history(*, username: str, chip_id: str, project_id: str, logger: Any) -> None:
    """Record a chip history entry for the calibrated chip; failures are only logged."""
    try:
        from qdash.repository import (
            MongoChipHistoryRepository,
            MongoChipRepository,
        )

        chip = MongoChipRepository().find_by_id(project_id=project_id, chip_id=chip_id)
        if chip is not None:
            MongoChipHistoryRepository().create_history(
                username=username,
                chip_id=chip_id,
                project_id=project_id,
            )
        else:
            logger.warning(
                "Chip '%s' not found in project '%s', skipping history update",
                chip_id,
                project_id,
            )
    except Exception as e:
        logger.warning("Failed to update chip history: %s", e)
