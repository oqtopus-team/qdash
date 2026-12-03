"""System flow for applying a gated agent candidate on a workflow worker."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from prefect import flow, get_run_logger

from qdash.common.config.backend import get_default_backend
from qdash.common.config.params_updater import ParamsApplyRecord
from qdash.dbmodel.agent_parameter_state import (
    StoredParameter,
    acquire_backend_apply_lock,
    holds_backend_apply_lock,
    parameter_matches,
    read_parameter,
    release_backend_apply_lock,
)
from qdash.dbmodel.agent_session import AgentCandidateCommitDocument, AgentSessionDocument
from qdash.dbmodel.initialize import initialize
from qdash.workflow.engine.backend import create_backend
from qdash.workflow.engine.params_updater import (
    get_params_updater,
    resolve_param_yaml_file_names,
)
from qdash.workflow.service._internal.runtime import read_flow_run_id_from_context

if TYPE_CHECKING:
    from collections.abc import Mapping


def _extract_git_result(result: Mapping[str, Any]) -> str:
    params_result = result.get("all_params")
    if isinstance(params_result, dict):
        error = params_result.get("error")
        if error:
            raise RuntimeError(f"GitHub params push failed: {error}")
        commit = params_result.get("commit")
        if isinstance(commit, str):
            return commit
        status = params_result.get("status")
        if isinstance(status, str):
            return status
    if isinstance(params_result, str):
        if params_result.startswith("Error:"):
            raise RuntimeError(params_result)
        return params_result
    raise RuntimeError("GitHub params push returned no version result")


def _hold_lease(project_id: str, session_id: str, commit: AgentCandidateCommitDocument) -> str:
    """The chip whose apply lease this apply holds; raises when another apply holds it."""
    chip_id = commit.chip_id
    if not chip_id:
        session = cast(
            "AgentSessionDocument | None",
            AgentSessionDocument.find_one(
                {"project_id": project_id, "session_id": session_id}
            ).run(),
        )
        chip_id = session.chip_id if session is not None else ""
    token = commit.backend_dispatch_token
    if not chip_id or token is None or token == "":
        raise RuntimeError("The apply has no chip or dispatch reservation to hold a lease with")
    if holds_backend_apply_lock(chip_id, commit.commit_id, token):
        return chip_id
    holder = acquire_backend_apply_lock(
        project_id=project_id,
        chip_id=chip_id,
        session_id=session_id,
        commit_id=commit.commit_id,
        token=token,
    )
    if holder is not None:
        raise RuntimeError(
            f"The backend apply of commit {holder} on chip {chip_id} has not settled; "
            "nothing was written"
        )
    return chip_id


def _require_stored(commit: AgentCandidateCommitDocument, chip_id: str, when: str) -> None:
    """Refuse a session-granted apply whose value is no longer the stored one."""
    if commit.backend_authority != "session_policy" or commit.after_snapshot is None:
        return
    stored = read_parameter(commit.project_id, chip_id, commit.qid, commit.parameter_name)
    if not parameter_matches(stored, StoredParameter(present=True, value=commit.after_snapshot)):
        raise RuntimeError(
            f"The stored {commit.parameter_name} of {commit.qid} is no longer the value commit "
            f"{commit.commit_id} wrote ({when}); the backend files were not left changed"
        )


_UNSETTLED_BACKEND_STATUSES = ("dispatching", "queued", "applying")


def _is_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _finalize_agent_candidate_apply_hook(hook_name: str, flow_run: Any, message: str) -> None:
    """Fail an apply its flow run left unsettled and release the chip's apply lease.

    The flow's own ``except`` cannot run when the process is killed, so a crashed or
    cancelled run would otherwise leave the commit ``applying`` and the chip's lease held
    forever. Only an apply still unsettled is failed, and only the attempt this run was
    dispatched for: its ``dispatch_token``, or, for a deployment registered before the
    token parameter existed, the operation ID recorded when the run was dispatched. A
    newer retry with another token is never touched, and neither is a run of the same
    attempt that recorded itself as the operation (a duplicate run whose own transition
    failed): the lease is released only when this run failed the apply or owns it.
    """
    _logger = logging.getLogger(__name__)
    try:
        params = flow_run.parameters or {}
        project_id = params.get("project_id")
        session_id = params.get("session_id")
        commit_id = params.get("commit_id")
        dispatch_token = params.get("dispatch_token") or None
        if not project_id or not commit_id:
            _logger.warning("%s: flow run %s names no commit", hook_name, flow_run.id)
            return

        from qdash.common.utils.datetime import now

        initialize()
        flow_run_id = str(flow_run.id)
        attempt: dict[str, Any] = (
            {"backend_dispatch_token": dispatch_token}
            if dispatch_token is not None
            else {"backend_operation_id": flow_run_id}
        )
        commit = cast(
            "AgentCandidateCommitDocument | None",
            AgentCandidateCommitDocument.find_one(
                {"project_id": project_id, "commit_id": commit_id, **attempt}
            ).run(),
        )
        if commit is None:
            _logger.info("%s: commit %s belongs to another attempt", hook_name, commit_id)
            return
        failed = AgentCandidateCommitDocument.get_motor_collection().update_one(
            {
                "project_id": project_id,
                "commit_id": commit_id,
                "backend_status": {"$in": list(_UNSETTLED_BACKEND_STATUSES)},
                "$or": [{"backend_operation_id": None}, {"backend_operation_id": flow_run_id}],
                **attempt,
            },
            {
                "$set": {
                    "backend_status": "failed",
                    "backend_verified": False,
                    "backend_error": message,
                    "backend_applied_at": now(),
                }
            },
        )
        if failed.modified_count != 1 and commit.backend_operation_id != flow_run_id:
            _logger.info("%s: commit %s is owned by another flow run", hook_name, commit_id)
            return
        chip_id = commit.chip_id
        if not chip_id and session_id:
            session = cast(
                "AgentSessionDocument | None",
                AgentSessionDocument.find_one(
                    {"project_id": project_id, "session_id": session_id}
                ).run(),
            )
            chip_id = session.chip_id if session is not None else ""
        if chip_id:
            # The lease is keyed by this attempt's token, so a newer retry's lease stays.
            release_backend_apply_lock(chip_id, commit_id, commit.backend_dispatch_token)
    except Exception:
        _logger.exception("%s failed", hook_name)


def _on_apply_cancellation(flow: Any, flow_run: Any, state: Any) -> None:
    _finalize_agent_candidate_apply_hook(
        "agent_candidate_apply.on_cancellation",
        flow_run,
        "Backend apply flow run was cancelled before it settled",
    )


def _on_apply_failure(flow: Any, flow_run: Any, state: Any) -> None:
    _finalize_agent_candidate_apply_hook(
        "agent_candidate_apply.on_failure",
        flow_run,
        "Backend apply flow run failed before it settled",
    )


def _on_apply_crashed(flow: Any, flow_run: Any, state: Any) -> None:
    _finalize_agent_candidate_apply_hook(
        "agent_candidate_apply.on_crashed",
        flow_run,
        "Backend apply flow run crashed before it settled",
    )


@flow(
    name="agent-candidate-apply",
    on_cancellation=[_on_apply_cancellation],
    on_failure=[_on_apply_failure],
    on_crashed=[_on_apply_crashed],
)
def agent_candidate_apply(
    project_id: str,
    session_id: str,
    commit_id: str,
    push_to_github: bool = False,
    dispatch_token: str | None = None,
) -> dict[str, Any]:
    """Apply one already-gated candidate to worker-side backend parameter files.

    ``dispatch_token`` names the apply attempt this run was dispatched for; a run of an
    older deployment, sent none, takes the attempt it finds reserved. Every write to the
    commit is fenced by that token, so a run whose attempt was superseded (its dispatch
    timed out and the apply was retried with a new token) writes nothing.
    """
    initialize()
    logger = get_run_logger()
    commit = AgentCandidateCommitDocument.find_one(
        {
            "project_id": project_id,
            "session_id": session_id,
            "commit_id": commit_id,
            "status": "committed",
        }
    ).run()
    if commit is None:
        raise ValueError(f"Committed agent candidate '{commit_id}' not found")

    token = (
        dispatch_token
        if dispatch_token is not None and dispatch_token != ""
        else commit.backend_dispatch_token
    )
    attempt: dict[str, Any] = {
        "project_id": project_id,
        "commit_id": commit_id,
        "backend_dispatch_token": token,
    }
    commits = AgentCandidateCommitDocument.get_motor_collection()
    applying: dict[str, Any] = {"backend_status": "applying", "backend_error": ""}
    flow_run_id = read_flow_run_id_from_context()
    if flow_run_id is not None and _is_uuid(flow_run_id):
        # A dispatch that timed out never recorded the run; reconciliation follows it by this.
        applying["backend_operation_id"] = flow_run_id
    transition = commits.update_one(
        {**attempt, "backend_status": {"$in": ["dispatching", "queued"]}},
        {"$set": applying},
    )

    if transition.modified_count != 1:
        raise RuntimeError(
            f"Agent candidate '{commit_id}' is no longer queued for backend application"
        )

    updater = None
    # Filled as each YAML write lands, so a failure part way still undoes what was written.
    params_record = ParamsApplyRecord()
    lease_chip: str | None = None
    settled = False
    # Every failure below, including the explicit raises, must reach the rollback handler.
    try:
        if commit.after_snapshot is None:
            raise ValueError("Candidate commit has no authoritative after snapshot")  # noqa: TRY301
        # Hold the chip's apply lease for the whole write, then check, under it, that a
        # session-granted value is still the stored one before and after writing the files.
        lease_chip = _hold_lease(project_id, session_id, commit)
        _require_stored(commit, lease_chip, "before the write")
        backend_name = get_default_backend()
        github_integration: Any | None = None
        base_git_commit: str | None = None
        if push_to_github:
            from qdash.workflow.service.github import GitHubIntegration

            if not GitHubIntegration.check_credentials():
                raise RuntimeError("GitHub credentials are required for versioned backend apply")  # noqa: TRY301
            github_integration = GitHubIntegration(
                commit.committed_by,
                commit.chip_id,
                commit.execution_id,
                project_id=project_id,
            )
            base_git_commit = github_integration.pull_config()
            if base_git_commit is None or base_git_commit == "":
                raise RuntimeError("Could not pull the latest backend config before apply")  # noqa: TRY301

        backend = create_backend(
            backend=backend_name,
            config={
                "task_type": "qubit",
                "username": commit.committed_by,
                "qids": [commit.qid],
                "chip_id": commit.chip_id,
                "project_id": project_id,
                "classifier_dir": ".",
            },
        )
        updater = get_params_updater(backend, commit.chip_id)
        if updater is None:
            raise RuntimeError(f"Backend '{backend_name}' has no parameter updater")  # noqa: TRY301

        parameters = {commit.parameter_name: commit.after_snapshot}
        target_files = resolve_param_yaml_file_names(parameters)
        if not target_files:
            raise ValueError(  # noqa: TRY301
                f"Parameter '{commit.parameter_name}' has no configured params YAML mapping"
            )
        changed_files = updater.apply(commit.qid, parameters, params_record)
        verified_files = updater.verify(commit.qid, parameters)
        if verified_files != target_files:
            raise RuntimeError(  # noqa: TRY301
                "Backend verification did not cover all target files: "
                f"target={sorted(target_files)}, verified={sorted(verified_files)}"
            )
        _require_stored(commit, lease_chip, "after the write")

        commits.update_one(
            {**attempt, "backend_status": "applying"},
            {
                "$set": {
                    "backend_name": backend_name,
                    "backend_base_git_commit": base_git_commit,
                    "backend_target_files": sorted(target_files),
                    "backend_changed_files": sorted(changed_files),
                    "backend_verified": True,
                }
            },
        )

        git_commit: str | None = None
        if push_to_github:
            from qdash.workflow.service.github import ConfigFileType, GitHubPushConfig

            if github_integration is None:
                raise RuntimeError("GitHub integration preflight was not initialized")  # noqa: TRY301
            git_result = github_integration.push_files(
                GitHubPushConfig(
                    enabled=True,
                    file_types=[ConfigFileType.ALL_PARAMS],
                    params_file_names=sorted(target_files),
                    commit_message=(
                        "Apply agent candidate "
                        f"{commit.commit_id} ({commit.qid}.{commit.parameter_name})"
                    ),
                )
            )
            git_commit = _extract_git_result(git_result)

        from qdash.common.utils.datetime import now

        applied = commits.update_one(
            {**attempt, "backend_status": "applying"},
            {
                "$set": {
                    "backend_status": "applied",
                    "backend_name": backend_name,
                    "backend_base_git_commit": base_git_commit,
                    "backend_target_files": sorted(target_files),
                    "backend_changed_files": sorted(changed_files),
                    "backend_verified": True,
                    "backend_git_commit": git_commit,
                    "backend_error": "",
                    "backend_applied_at": now(),
                }
            },
        )
        if applied.modified_count != 1:
            # Reconciliation already failed this attempt, so undo the write rather than
            # leave files the record says were never applied.
            raise RuntimeError(f"Agent candidate '{commit_id}' was settled by another process")  # noqa: TRY301
        settled = True
        release_backend_apply_lock(lease_chip, commit_id, token)
        logger.info(
            "Applied agent candidate commit=%s files=%s git=%s",
            commit_id,
            sorted(target_files),
            git_commit,
        )
        return {
            "commit_id": commit_id,
            "backend": backend_name,
            "target_files": sorted(target_files),
            "changed_files": sorted(changed_files),
            "verified": True,
            "git_commit": git_commit,
        }
    except BaseException as exc:
        if settled:
            raise
        # A cancellation or termination signal also undoes the writes and frees the lease.
        from qdash.common.utils.datetime import now

        rollback_error = ""
        if updater is not None and params_record.files:
            # Undo only the keys this apply wrote and that still hold its value; a value
            # another writer saved to the same file in the meantime stays in place.
            try:
                rollback = updater.rollback(params_record)
            except Exception as restore_exc:
                rollback_error = f"; backend rollback failed: {restore_exc}"
                logger.exception("Agent candidate backend rollback failed")
            else:
                if rollback.conflicts:
                    rollback_error = "; backend rollback left later changes in place: " + "; ".join(
                        rollback.conflicts
                    )
                    logger.warning("Agent candidate backend rollback conflicts: %s", rollback_error)

        commits.update_one(
            {**attempt, "backend_status": "applying"},
            {
                "$set": {
                    "backend_status": "failed",
                    "backend_verified": False,
                    "backend_error": f"{str(exc) or type(exc).__name__}{rollback_error}",
                    "backend_applied_at": now(),
                }
            },
        )
        if lease_chip is not None:
            release_backend_apply_lock(lease_chip, commit_id, token)
        logger.exception("Agent candidate backend apply failed")
        raise
