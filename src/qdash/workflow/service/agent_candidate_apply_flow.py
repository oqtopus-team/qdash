"""System flow for applying a gated agent candidate on a workflow worker.

The flow runs one apply attempt as a fixed sequence of phases:

1. claim the attempt by moving the commit from ``dispatching``/``queued`` to ``applying``;
2. hold the chip's apply lease and check that a session-granted value is still stored;
3. write and verify the backend parameter YAML files;
4. optionally push the written files to GitHub;
5. settle the commit as ``applied``, or roll the files back and settle it as ``failed``.

Every write to the commit is fenced by the attempt's dispatch token, so a superseded run
writes nothing.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, TypedDict, cast
from uuid import UUID

from prefect import flow, get_run_logger

from qdash.common.config.backend import get_default_backend
from qdash.common.config.params_updater import ParamsApplyRecord, resolve_param_yaml_file_names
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
from qdash.workflow.service._internal.runtime import read_flow_run_id_from_context

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.common.config.params_updater import ParamsUpdater
    from qdash.workflow.service.github import GitHubIntegration


_UNSETTLED_BACKEND_STATUSES = ("dispatching", "queued", "applying")


class AgentCandidateApplyResult(TypedDict):
    """The ``agent_candidate_apply`` flow's return value."""

    commit_id: str
    backend: str
    target_files: list[str]
    changed_files: list[str]
    verified: bool
    git_commit: str | None


class _FlowRunLike(Protocol):
    """The part of a Prefect ``FlowRun`` the terminal hooks read."""

    @property
    def id(self) -> object: ...

    @property
    def parameters(self) -> Mapping[str, Any] | None: ...


@dataclass(frozen=True)
class _ApplyAttempt:
    """A claimed apply attempt; ``fence`` matches only this attempt's commit record."""

    commit: AgentCandidateCommitDocument
    token: str | None

    @property
    def commit_id(self) -> str:
        return self.commit.commit_id

    @property
    def project_id(self) -> str:
        return self.commit.project_id

    def fence(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "commit_id": self.commit_id,
            "backend_dispatch_token": self.token,
        }

    def update_applying(self, fields: Mapping[str, Any]) -> int:
        """Set ``fields`` on the commit while this attempt still holds it ``applying``."""
        result = AgentCandidateCommitDocument.get_motor_collection().update_one(
            {**self.fence(), "backend_status": "applying"}, {"$set": dict(fields)}
        )
        return int(result.modified_count)


@dataclass
class _ApplyProgress:
    """What the apply has acquired or written so far, for the failure path to undo."""

    lease_chip: str | None = None
    updater: ParamsUpdater | None = None
    # Filled as each YAML write lands, so a failure part way still undoes what was written.
    params_record: ParamsApplyRecord = field(default_factory=ParamsApplyRecord)


@dataclass(frozen=True)
class _BackendWrite:
    """The verified backend file write of one apply."""

    backend_name: str
    base_git_commit: str | None
    target_files: list[str]
    changed_files: list[str]

    def record_fields(self) -> dict[str, Any]:
        return {
            "backend_name": self.backend_name,
            "backend_base_git_commit": self.base_git_commit,
            "backend_target_files": self.target_files,
            "backend_changed_files": self.changed_files,
            "backend_verified": True,
        }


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


def _is_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _commit_chip_id(
    project_id: str, session_id: str | None, commit: AgentCandidateCommitDocument
) -> str:
    """The commit's chip, falling back to its session's chip for commits that lack one."""
    if commit.chip_id or session_id is None or session_id == "":
        return commit.chip_id
    session = cast(
        "AgentSessionDocument | None",
        AgentSessionDocument.find_one({"project_id": project_id, "session_id": session_id}).run(),
    )
    return session.chip_id if session is not None else ""


def _claim_apply_attempt(
    project_id: str, session_id: str, commit_id: str, dispatch_token: str | None
) -> _ApplyAttempt:
    """Load the committed candidate and move its dispatched attempt to ``applying``.

    A run of an older deployment, sent no token, takes the attempt it finds reserved.
    """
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

    token = dispatch_token or commit.backend_dispatch_token
    attempt = _ApplyAttempt(commit=commit, token=token)
    applying: dict[str, Any] = {"backend_status": "applying", "backend_error": ""}
    flow_run_id = read_flow_run_id_from_context()
    if flow_run_id is not None and _is_uuid(flow_run_id):
        # A dispatch that timed out never recorded the run; reconciliation follows it by this.
        applying["backend_operation_id"] = flow_run_id
    transition = AgentCandidateCommitDocument.get_motor_collection().update_one(
        {**attempt.fence(), "backend_status": {"$in": ["dispatching", "queued"]}},
        {"$set": applying},
    )
    if transition.modified_count != 1:
        raise RuntimeError(
            f"Agent candidate '{commit_id}' is no longer queued for backend application"
        )
    return attempt


def _hold_lease(project_id: str, session_id: str, commit: AgentCandidateCommitDocument) -> str:
    """The chip whose apply lease this apply holds; raises when another apply holds it."""
    chip_id = _commit_chip_id(project_id, session_id, commit)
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


def _github_preflight(
    commit: AgentCandidateCommitDocument, project_id: str
) -> tuple[GitHubIntegration, str]:
    """Check credentials and pull the latest backend config before any file is written."""
    from qdash.workflow.service.github import GitHubIntegration

    if not GitHubIntegration.check_credentials():
        raise RuntimeError("GitHub credentials are required for versioned backend apply")
    integration = GitHubIntegration(
        commit.committed_by,
        commit.chip_id,
        commit.execution_id,
        project_id=project_id,
    )
    base_git_commit = integration.pull_config()
    if base_git_commit is None or base_git_commit == "":
        raise RuntimeError("Could not pull the latest backend config before apply")
    return integration, base_git_commit


def _create_params_updater(
    commit: AgentCandidateCommitDocument, project_id: str, backend_name: str
) -> ParamsUpdater:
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
    updater = backend.create_params_updater(commit.chip_id)
    if updater is None:
        raise RuntimeError(f"Backend '{backend_name}' has no parameter updater")
    return updater


def _write_backend_files(
    commit: AgentCandidateCommitDocument,
    after_snapshot: dict[str, Any],
    updater: ParamsUpdater,
    params_record: ParamsApplyRecord,
) -> tuple[list[str], list[str]]:
    """Write the committed value to its mapped YAML files and verify every target file.

    Returns:
        The sorted target files and the sorted files the write changed.
    """
    parameters = {commit.parameter_name: after_snapshot}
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
    return sorted(target_files), sorted(changed_files)


def _push_to_github(
    integration: GitHubIntegration, commit: AgentCandidateCommitDocument, target_files: list[str]
) -> str:
    """Push the written params files and return the resulting commit or version."""
    from qdash.workflow.service.github import ConfigFileType, GitHubPushConfig

    git_result = integration.push_files(
        GitHubPushConfig(
            enabled=True,
            file_types=[ConfigFileType.ALL_PARAMS],
            params_file_names=target_files,
            commit_message=(
                f"Apply agent candidate {commit.commit_id} ({commit.qid}.{commit.parameter_name})"
            ),
        )
    )
    return _extract_git_result(git_result)


def _write_and_publish(
    attempt: _ApplyAttempt,
    progress: _ApplyProgress,
    *,
    session_id: str,
    push_to_github: bool,
) -> tuple[_BackendWrite, str | None]:
    """Run the lease, write, verify and push phases of a claimed attempt.

    Every failure here, including the explicit raises, must reach the caller's rollback.
    """
    commit = attempt.commit
    if commit.after_snapshot is None:
        raise ValueError("Candidate commit has no authoritative after snapshot")
    # Hold the chip's apply lease for the whole write, then check, under it, that a
    # session-granted value is still the stored one before and after writing the files.
    progress.lease_chip = _hold_lease(attempt.project_id, session_id, commit)
    _require_stored(commit, progress.lease_chip, "before the write")

    backend_name = get_default_backend()
    integration: GitHubIntegration | None = None
    base_git_commit: str | None = None
    if push_to_github:
        integration, base_git_commit = _github_preflight(commit, attempt.project_id)

    progress.updater = _create_params_updater(commit, attempt.project_id, backend_name)
    target_files, changed_files = _write_backend_files(
        commit, commit.after_snapshot, progress.updater, progress.params_record
    )
    _require_stored(commit, progress.lease_chip, "after the write")
    write = _BackendWrite(
        backend_name=backend_name,
        base_git_commit=base_git_commit,
        target_files=target_files,
        changed_files=changed_files,
    )
    attempt.update_applying(write.record_fields())

    git_commit = (
        _push_to_github(integration, commit, target_files) if integration is not None else None
    )
    return write, git_commit


def _settle_applied(attempt: _ApplyAttempt, write: _BackendWrite, git_commit: str | None) -> None:
    from qdash.common.utils.datetime import now

    applied = attempt.update_applying(
        {
            "backend_status": "applied",
            **write.record_fields(),
            "backend_git_commit": git_commit,
            "backend_error": "",
            "backend_applied_at": now(),
        }
    )
    if applied != 1:
        # Reconciliation already failed this attempt, so undo the write rather than
        # leave files the record says were never applied.
        raise RuntimeError(f"Agent candidate '{attempt.commit_id}' was settled by another process")


def _owns_rollback(attempt: _ApplyAttempt, logger: Any) -> bool:
    """Whether the commit record still lets this attempt undo its YAML writes.

    A newer retry under another token, or a run that settled this attempt as applied,
    may have written and verified the same files; undoing them would revert a value
    the record says is applied. Reconciliation failing this same attempt leaves the
    rollback to this run.
    """
    current = cast(
        "AgentCandidateCommitDocument | None",
        AgentCandidateCommitDocument.find_one(attempt.fence()).run(),
    )
    if current is None:
        logger.warning(
            "Agent candidate %s was retried under another dispatch; its files stay as written",
            attempt.commit_id,
        )
        return False
    if current.backend_status == "applied":
        logger.warning(
            "Agent candidate %s is already applied; its files stay as written", attempt.commit_id
        )
        return False
    return True


def _rollback_backend_files(attempt: _ApplyAttempt, progress: _ApplyProgress, logger: Any) -> str:
    """Undo this apply's YAML writes; returns a suffix for the failure message."""
    if progress.updater is None or not progress.params_record.files:
        return ""
    if not _owns_rollback(attempt, logger):
        return ""
    # Undo only the keys this apply wrote and that still hold its value; a value
    # another writer saved to the same file in the meantime stays in place.
    try:
        rollback = progress.updater.rollback(progress.params_record)
    except Exception as restore_exc:
        logger.exception("Agent candidate backend rollback failed")
        return f"; backend rollback failed: {restore_exc}"
    if not rollback.conflicts:
        return ""
    rollback_error = "; backend rollback left later changes in place: " + "; ".join(
        rollback.conflicts
    )
    logger.warning("Agent candidate backend rollback conflicts: %s", rollback_error)
    return rollback_error


def _settle_failed(
    attempt: _ApplyAttempt, progress: _ApplyProgress, exc: BaseException, logger: Any
) -> None:
    """Roll back the written files, fail the attempt and release its lease."""
    from qdash.common.utils.datetime import now

    rollback_error = _rollback_backend_files(attempt, progress, logger)
    attempt.update_applying(
        {
            "backend_status": "failed",
            "backend_verified": False,
            "backend_error": f"{str(exc) or type(exc).__name__}{rollback_error}",
            "backend_applied_at": now(),
        }
    )
    if progress.lease_chip is not None:
        release_backend_apply_lock(progress.lease_chip, attempt.commit_id, attempt.token)


def _finalize_agent_candidate_apply_hook(
    hook_name: str, flow_run: _FlowRunLike, message: str
) -> None:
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
        chip_id = _commit_chip_id(project_id, session_id, commit)
        if chip_id:
            # The lease is keyed by this attempt's token, so a newer retry's lease stays.
            release_backend_apply_lock(chip_id, commit_id, commit.backend_dispatch_token)
    except Exception:
        _logger.exception("%s failed", hook_name)


def _on_apply_cancellation(flow: Any, flow_run: _FlowRunLike, state: Any) -> None:
    _finalize_agent_candidate_apply_hook(
        "agent_candidate_apply.on_cancellation",
        flow_run,
        "Backend apply flow run was cancelled before it settled",
    )


def _on_apply_failure(flow: Any, flow_run: _FlowRunLike, state: Any) -> None:
    _finalize_agent_candidate_apply_hook(
        "agent_candidate_apply.on_failure",
        flow_run,
        "Backend apply flow run failed before it settled",
    )


def _on_apply_crashed(flow: Any, flow_run: _FlowRunLike, state: Any) -> None:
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
) -> AgentCandidateApplyResult:
    """Apply one already-gated candidate to worker-side backend parameter files.

    ``dispatch_token`` names the apply attempt this run was dispatched for; a run of an
    older deployment, sent none, takes the attempt it finds reserved. Every write to the
    commit is fenced by that token, so a run whose attempt was superseded (its dispatch
    timed out and the apply was retried with a new token) writes nothing.
    """
    initialize()
    logger = get_run_logger()
    attempt = _claim_apply_attempt(project_id, session_id, commit_id, dispatch_token)

    progress = _ApplyProgress()
    try:
        write, git_commit = _write_and_publish(
            attempt, progress, session_id=session_id, push_to_github=push_to_github
        )
        _settle_applied(attempt, write, git_commit)
    except BaseException as exc:
        # A cancellation or termination signal also undoes the writes and frees the lease.
        _settle_failed(attempt, progress, exc, logger)
        logger.exception("Agent candidate backend apply failed")
        raise

    if progress.lease_chip is not None:
        release_backend_apply_lock(progress.lease_chip, commit_id, attempt.token)
    logger.info(
        "Applied agent candidate commit=%s files=%s git=%s",
        commit_id,
        write.target_files,
        git_commit,
    )
    return {
        "commit_id": commit_id,
        "backend": write.backend_name,
        "target_files": write.target_files,
        "changed_files": write.changed_files,
        "verified": True,
        "git_commit": git_commit,
    }
