"""System flow for applying a gated agent candidate on a workflow worker."""

from __future__ import annotations

from typing import Any, cast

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


def _extract_git_result(result: dict[str, Any]) -> str:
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


@flow(name="agent-candidate-apply")
def agent_candidate_apply(
    project_id: str,
    session_id: str,
    commit_id: str,
    push_to_github: bool = False,
) -> dict[str, Any]:
    """Apply one already-gated candidate to worker-side backend parameter files."""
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

    transition = AgentCandidateCommitDocument.get_motor_collection().update_one(
        {
            "project_id": project_id,
            "commit_id": commit_id,
            "backend_status": {"$in": ["dispatching", "queued"]},
        },
        {"$set": {"backend_status": "applying", "backend_error": ""}},
    )

    if transition.modified_count != 1:
        raise RuntimeError(
            f"Agent candidate '{commit_id}' is no longer queued for backend application"
        )

    updater = None
    # Filled as each YAML write lands, so a failure part way still undoes what was written.
    params_record = ParamsApplyRecord()
    lease_chip: str | None = None
    try:
        if commit.after_snapshot is None:
            raise ValueError("Candidate commit has no authoritative after snapshot")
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
                raise RuntimeError("GitHub credentials are required for versioned backend apply")
            github_integration = GitHubIntegration(
                commit.committed_by,
                commit.chip_id,
                commit.execution_id,
                project_id=project_id,
            )
            base_git_commit = github_integration.pull_config()
            if base_git_commit is None or base_git_commit == "":
                raise RuntimeError("Could not pull the latest backend config before apply")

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
            raise RuntimeError(f"Backend '{backend_name}' has no parameter updater")

        parameters = {commit.parameter_name: commit.after_snapshot}
        target_files = resolve_param_yaml_file_names(parameters)
        if not target_files:
            raise ValueError(
                f"Parameter '{commit.parameter_name}' has no configured params YAML mapping"
            )
        changed_files = updater.apply(commit.qid, parameters, params_record)
        verified_files = updater.verify(commit.qid, parameters)
        if verified_files != target_files:
            raise RuntimeError(
                "Backend verification did not cover all target files: "
                f"target={sorted(target_files)}, verified={sorted(verified_files)}"
            )
        _require_stored(commit, lease_chip, "after the write")

        AgentCandidateCommitDocument.get_motor_collection().update_one(
            {"project_id": project_id, "commit_id": commit_id},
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
                raise RuntimeError("GitHub integration preflight was not initialized")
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

        AgentCandidateCommitDocument.get_motor_collection().update_one(
            {"project_id": project_id, "commit_id": commit_id},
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
        release_backend_apply_lock(lease_chip, commit_id, commit.backend_dispatch_token)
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
    except Exception as exc:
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

        AgentCandidateCommitDocument.get_motor_collection().update_one(
            {"project_id": project_id, "commit_id": commit_id},
            {
                "$set": {
                    "backend_status": "failed",
                    "backend_verified": False,
                    "backend_error": f"{exc}{rollback_error}",
                    "backend_applied_at": now(),
                }
            },
        )
        if lease_chip is not None:
            release_backend_apply_lock(lease_chip, commit_id, commit.backend_dispatch_token)
        logger.error("Agent candidate backend apply failed: %s", exc)
        raise
