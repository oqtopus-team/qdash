"""Publish a finished calibration Execution: chip history, note export, params sync and GitHub push.

An owner runtime publishes its Execution once it completes. Parallel strategies run
isolated child sessions whose in-memory calib_data never reaches the owner, so the
owner first rebuilds calib_data from completed task results, syncs it into the
backend params YAML files, and pushes only the files this execution touched.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from qdash.plugin_sdk import ParameterModel, VerifiedParamsUpdater
from qdash.workflow.backends.adapters import backend_params_updater
from qdash.workflow.service.github import GitHubIntegration, GitHubPushConfig

PublishedOutputKeys = set[tuple[str, str]]
"""``(task_id, published parameter name)`` of outputs a completed task wrote to the database."""

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseBackend
    from qdash.workflow.execution.record.record import ExecutionRecord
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


def push_to_github_if_configured(
    context: PublicationContext, logger: Any, push_to_github: bool | None
) -> GitHubPushResultsDict | None:
    """Push results to GitHub if configured."""
    record = context.record
    should_push = push_to_github if push_to_github is not None else context.push_config.enabled
    if not should_push:
        return None

    push_config = sync_backend_params_before_push(context, logger)
    if GitHubIntegration.check_credentials() and context.github_integration is not None:
        try:
            push_results = context.github_integration.push_files(push_config)
            if push_results:
                # ExecutionNote types this field as dict[str, Any], which a TypedDict is not.
                record.note.github_push_results = dict(push_results)
                record.save()
                logger.info("GitHub push completed: %s", push_results)
        except Exception as e:
            logger.exception("Failed to push to GitHub")
            return {"error": str(e)}
        return push_results
    logger.warning("GitHub credentials not configured, skipping push")
    return None


def sync_backend_params_before_push(context: PublicationContext, logger: Any) -> GitHubPushConfig:
    """Sync recent calibration results into backend YAML params prior to GitHub push.

    Returns the push configuration for this execution. ``params_file_names`` is
    narrowed to the files this execution touched on a copy, because run
    steps share ``context.push_config``: narrowing it in place would leave
    later steps with only the files an earlier step touched.
    """
    record = context.record
    published = merge_task_result_calib_data_before_push(context, logger)
    if context.backend is None:
        return context.push_config
    updater_instance = backend_params_updater(context.backend, context.chip_id)
    if updater_instance is None:
        return context.push_config

    push_candidate_files: set[str] = set()
    for qid, all_params in record.calib_data.qubit.items():
        if "-" in qid:
            continue
        params = _publishable_params(context.execution_id, qid, all_params, published, logger)
        if not params:
            continue
        if isinstance(updater_instance, VerifiedParamsUpdater):
            # Task-time updates may already have written these files, leaving no change to report.
            push_candidate_files.update(updater_instance.target_files(params))
        try:
            push_candidate_files.update(updater_instance.update(qid, params))
        except Exception as exc:
            logger.warning("Failed to sync params for qid=%s: %s", qid, exc)

    configured_param_files = context.push_config.params_file_names
    if configured_param_files is None:
        return context.push_config
    skipped_files = sorted(set(configured_param_files) - push_candidate_files)
    if skipped_files:
        logger.info(
            "Skipping params files not touched by this calibration: %s",
            ", ".join(skipped_files),
        )
    return context.push_config.model_copy(
        update={
            "params_file_names": [
                file_name
                for file_name in configured_param_files
                if file_name in push_candidate_files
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
    completed, database-updated output. If that history could not be read
    (``published`` is None), such entries are withheld. Entries from other
    executions or without producer metadata are kept.
    """
    if execution_id is None or execution_id == "":
        return params
    kept: dict[str, Any] = {}
    for name, parameter in params.items():
        producer_execution_id, producer_task_id = _producer(parameter)
        if (
            producer_execution_id == execution_id
            and producer_task_id
            and (published is None or (producer_task_id, name) not in published)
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
