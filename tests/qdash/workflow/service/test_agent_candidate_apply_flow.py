"""Tests for worker-side agent candidate backend application."""

from typing import Any
from unittest.mock import MagicMock

import pytest

from qdash.dbmodel.calibration.agent_session import AgentCandidateCommitDocument
from qdash.plugin_sdk import VerifiedParamsUpdater
from qdash.repository.backend_apply_lease import (
    BACKEND_APPLY_LEASE_TTL,
    LeaseHolder,
    MongoBackendApplyLeaseStore,
    ResourceClaim,
    agent_apply_holder,
)
from qdash.workflow.backends.adapters import backend_params_updater
from qdash.workflow.service._internal.flows import agent_candidate_apply_flow
from qdash_qubex.backend.params_updater import QubexParamsUpdater
from qdash_qubex_emulator.backend import QubexEmulatorBackend


def _store_qubit(data: dict[str, object]) -> None:
    from qdash.datamodel.system_info import SystemInfoModel
    from qdash.dbmodel.hardware.qubit import QubitDocument

    QubitDocument(
        project_id="project-1",
        username="tester",
        qid="Q00",
        chip_id="chip-1",
        data=data,
        system_info=SystemInfoModel(),
    ).insert()


@pytest.mark.parametrize("missing", [False, True])
def test_agent_candidate_apply_uses_audited_snapshot_and_verifies(
    init_db, monkeypatch, tmp_path, missing
) -> None:
    """The worker reads the committed value, updates mapped files, and records verification."""
    _store_qubit({"drive_amplitude": {"value": 0.12}})
    commit = AgentCandidateCommitDocument(
        commit_id="commit-1",
        session_id="session-1",
        action_id="action-1",
        project_id="project-1",
        idempotency_key="commit-key",
        request_hash="hash",
        execution_id="execution-1",
        task_id="task-1",
        task_name="CheckRabi",
        chip_id="chip-1",
        qid="Q00",
        parameter_name="drive_amplitude",
        value=0.12,
        status="committed",
        after_snapshot={"value": 0.12},
        committed_by="tester",
        state_version_before=1,
        state_version_after=2,
        backend_status="queued",
        backend_dispatch_token="token-1",
    )
    commit.insert()

    params_dir = tmp_path / "params"
    params_dir.mkdir()
    params_file = params_dir / "drive_amplitude.yaml"
    if not missing:
        params_file.write_text("data:\n  Q00: 0.1\n")
    backend = QubexEmulatorBackend(
        {
            "task_type": "qubit",
            "qids": ["Q00"],
            "chip_id": "chip-1",
            "project_id": "project-1",
            "params_dir": str(params_dir),
        }
    )
    monkeypatch.setattr(agent_candidate_apply_flow, "get_default_backend", lambda: "qubex_emulator")
    monkeypatch.setattr(agent_candidate_apply_flow, "create_backend", lambda **kwargs: backend)
    monkeypatch.setattr(
        "qdash_qubex.config.params_updater._workflow_settings",
        lambda: {
            "params_updater": {
                "parameter_file_map": {
                    "drive_amplitude": "drive_amplitude.yaml",
                }
            }
        },
    )
    monkeypatch.setattr(agent_candidate_apply_flow, "get_run_logger", MagicMock)

    result = agent_candidate_apply_flow.agent_candidate_apply(
        project_id="project-1",
        session_id="session-1",
        commit_id="commit-1",
        push_to_github=False,
    )

    saved = AgentCandidateCommitDocument.find_one({"commit_id": "commit-1"}).run()
    assert saved is not None
    assert result["verified"] is True
    assert saved.backend_status == "applied"
    assert saved.backend_verified is True
    assert saved.backend_target_files == ["drive_amplitude.yaml"]
    assert "Q00: 0.12" in params_file.read_text()


def test_versioned_apply_fails_before_file_write_without_github_credentials(
    init_db, monkeypatch, tmp_path
) -> None:
    """Versioned production apply performs credential preflight before mutation."""
    _store_qubit({"drive_amplitude": {"value": 0.12}})
    AgentCandidateCommitDocument(
        commit_id="commit-2",
        session_id="session-1",
        action_id="action-1",
        project_id="project-1",
        idempotency_key="commit-key-2",
        request_hash="hash",
        execution_id="execution-1",
        task_id="task-1",
        task_name="CheckRabi",
        chip_id="chip-1",
        qid="Q00",
        parameter_name="drive_amplitude",
        value=0.12,
        status="committed",
        after_snapshot={"value": 0.12},
        committed_by="tester",
        state_version_before=1,
        state_version_after=2,
        backend_status="queued",
        backend_dispatch_token="token-1",
    ).insert()
    params_dir = tmp_path / "params"
    params_dir.mkdir()
    params_file = params_dir / "drive_amplitude.yaml"
    original = "data:\n  Q00: 0.1\n"
    params_file.write_text(original)
    backend = QubexEmulatorBackend(
        {
            "task_type": "qubit",
            "qids": ["Q00"],
            "chip_id": "chip-1",
            "project_id": "project-1",
            "params_dir": str(params_dir),
        }
    )
    monkeypatch.setattr(agent_candidate_apply_flow, "get_default_backend", lambda: "qubex_emulator")
    monkeypatch.setattr(agent_candidate_apply_flow, "create_backend", lambda **kwargs: backend)
    monkeypatch.setattr(agent_candidate_apply_flow, "get_run_logger", MagicMock)
    monkeypatch.setattr(
        "qdash.workflow.service.github.GitHubIntegration.check_credentials",
        lambda: False,
    )

    with pytest.raises(RuntimeError, match="GitHub credentials are required"):
        agent_candidate_apply_flow.agent_candidate_apply(
            project_id="project-1",
            session_id="session-1",
            commit_id="commit-2",
            push_to_github=True,
        )

    saved = AgentCandidateCommitDocument.find_one({"commit_id": "commit-2"}).run()
    assert saved is not None
    assert saved.backend_status == "failed"
    assert saved.backend_verified is False
    assert params_file.read_text() == original


def _insert_commit(commit_id: str, backend_status: str) -> None:
    AgentCandidateCommitDocument(
        commit_id=commit_id,
        session_id="session-1",
        action_id="action-1",
        project_id="project-1",
        idempotency_key=f"{commit_id}-key",
        request_hash="hash",
        execution_id="execution-1",
        task_id="task-1",
        task_name="CheckRabi",
        chip_id="chip-1",
        qid="Q00",
        parameter_name="drive_amplitude",
        value=0.12,
        status="committed",
        after_snapshot={"value": 0.12},
        committed_by="tester",
        state_version_before=1,
        state_version_after=2,
        backend_status=backend_status,
        backend_dispatch_token="token-1",
    ).insert()


def test_agent_candidate_apply_aborts_when_transition_guard_is_lost(init_db, monkeypatch) -> None:
    _insert_commit("commit-stale", "applied")
    create_backend = MagicMock()
    monkeypatch.setattr(agent_candidate_apply_flow, "create_backend", create_backend)
    monkeypatch.setattr(agent_candidate_apply_flow, "get_run_logger", MagicMock)

    with pytest.raises(RuntimeError, match="no longer queued"):
        agent_candidate_apply_flow.agent_candidate_apply(
            project_id="project-1",
            session_id="session-1",
            commit_id="commit-stale",
            push_to_github=False,
        )

    create_backend.assert_not_called()
    saved = AgentCandidateCommitDocument.find_one({"commit_id": "commit-stale"}).run()
    assert saved is not None
    assert saved.backend_status == "applied"


def test_agent_candidate_apply_restores_yaml_when_verification_fails(
    init_db, monkeypatch, tmp_path
) -> None:
    _store_qubit({"drive_amplitude": {"value": 0.12}})
    _insert_commit("commit-rollback", "queued")
    params_dir = tmp_path / "params"
    params_dir.mkdir()
    params_file = params_dir / "drive_amplitude.yaml"
    original = "data:\n  Q00: 0.1\n"
    params_file.write_text(original)
    backend = QubexEmulatorBackend(
        {
            "task_type": "qubit",
            "qids": ["Q00"],
            "chip_id": "chip-1",
            "project_id": "project-1",
            "params_dir": str(params_dir),
        }
    )
    monkeypatch.setattr(
        "qdash_qubex.config.params_updater._workflow_settings",
        lambda: {
            "params_updater": {"parameter_file_map": {"drive_amplitude": "drive_amplitude.yaml"}}
        },
    )
    updater = backend_params_updater(backend, "chip-1")
    assert isinstance(updater, VerifiedParamsUpdater)
    wrapped_updater = MagicMock(spec=updater, wraps=updater)
    wrapped_updater.verify.return_value = set()
    monkeypatch.setattr(agent_candidate_apply_flow, "get_default_backend", lambda: "qubex_emulator")
    monkeypatch.setattr(agent_candidate_apply_flow, "create_backend", lambda **kwargs: backend)
    monkeypatch.setattr(
        agent_candidate_apply_flow,
        "backend_params_updater",
        lambda _backend, _chip_id: wrapped_updater,
    )
    monkeypatch.setattr(agent_candidate_apply_flow, "get_run_logger", MagicMock)

    with pytest.raises(RuntimeError, match="did not cover all target files"):
        agent_candidate_apply_flow.agent_candidate_apply(
            project_id="project-1",
            session_id="session-1",
            commit_id="commit-rollback",
            push_to_github=False,
        )

    saved = AgentCandidateCommitDocument.find_one({"commit_id": "commit-rollback"}).run()
    assert saved is not None
    assert saved.backend_status == "failed"
    assert saved.backend_verified is False
    assert params_file.read_text() == original
    wrapped_updater.rollback.assert_called_once()
    wrapped_updater.restore.assert_not_called()


# ---------------------------------------------------------------- session-granted applies

SNAPSHOT = {"value": 0.12, "task_id": "task-1"}


def _granted_apply_setup(monkeypatch, tmp_path, *, stored: dict[str, object] | None = None):
    """A queued session-granted apply whose value the qubit stores, and its params file."""
    _store_qubit({"drive_amplitude": dict(stored if stored is not None else SNAPSHOT)})
    AgentCandidateCommitDocument(
        commit_id="commit-granted",
        session_id="session-1",
        action_id="action-1",
        project_id="project-1",
        idempotency_key="granted-key",
        request_hash="hash",
        execution_id="execution-1",
        task_id="task-1",
        task_name="CheckRabi",
        chip_id="chip-1",
        qid="Q00",
        parameter_name="drive_amplitude",
        value=0.12,
        status="committed",
        after_snapshot=dict(SNAPSHOT),
        committed_by="tester",
        state_version_before=1,
        state_version_after=2,
        backend_status="queued",
        backend_dispatch_token="token-granted",
        backend_authority="session_policy",
    ).insert()
    params_dir = tmp_path / "params"
    params_dir.mkdir()
    params_file = params_dir / "drive_amplitude.yaml"
    params_file.write_text("data:\n  Q00: 0.1\n")
    backend = QubexEmulatorBackend(
        {
            "task_type": "qubit",
            "qids": ["Q00"],
            "chip_id": "chip-1",
            "project_id": "project-1",
            "params_dir": str(params_dir),
        }
    )
    monkeypatch.setattr(
        "qdash_qubex.config.params_updater._workflow_settings",
        lambda: {
            "params_updater": {"parameter_file_map": {"drive_amplitude": "drive_amplitude.yaml"}}
        },
    )
    monkeypatch.setattr(agent_candidate_apply_flow, "get_default_backend", lambda: "qubex_emulator")
    monkeypatch.setattr(agent_candidate_apply_flow, "create_backend", lambda **kwargs: backend)
    monkeypatch.setattr(agent_candidate_apply_flow, "get_run_logger", MagicMock)
    return backend, params_file


def _run_granted(
    *, push_to_github: bool = False
) -> agent_candidate_apply_flow.AgentCandidateApplyResult:
    return agent_candidate_apply_flow.agent_candidate_apply(
        project_id="project-1",
        session_id="session-1",
        commit_id="commit-granted",
        push_to_github=push_to_github,
    )


def _lock_count() -> int:
    from qdash.dbmodel.calibration.agent_session import AgentBackendApplyLockDocument

    return AgentBackendApplyLockDocument.find({}).count()


def _saved_granted() -> AgentCandidateCommitDocument:
    saved = AgentCandidateCommitDocument.find_one({"commit_id": "commit-granted"}).run()
    assert saved is not None
    return saved


def test_a_granted_apply_writes_the_stored_value_and_releases_the_lease(
    init_db, monkeypatch, tmp_path
) -> None:
    _, params_file = _granted_apply_setup(monkeypatch, tmp_path)
    assert _run_granted()["verified"] is True
    assert _saved_granted().backend_status == "applied"
    assert "Q00: 0.12" in params_file.read_text()
    assert _lock_count() == 0


@pytest.mark.parametrize("push_to_github", [False, True])
def test_an_updater_that_cannot_verify_or_roll_back_is_refused_before_any_write(
    init_db, monkeypatch, tmp_path, push_to_github
) -> None:
    from qdash.workflow.service.github import GitHubIntegration

    _, params_file = _granted_apply_setup(monkeypatch, tmp_path)
    # The preflight would succeed, and its pull would overwrite the local files.
    pull = MagicMock(side_effect=lambda: params_file.write_text("pulled") and "abc12345")
    push = MagicMock()
    monkeypatch.setattr("qdash.workflow.service.github.get_run_logger", MagicMock)
    monkeypatch.setattr(GitHubIntegration, "check_credentials", lambda: True)
    monkeypatch.setattr(GitHubIntegration, "pull_config", pull)
    monkeypatch.setattr(GitHubIntegration, "push_files", push)
    minimal = MagicMock(spec=["update"])
    monkeypatch.setattr(
        agent_candidate_apply_flow, "backend_params_updater", lambda _backend, _chip_id: minimal
    )

    with pytest.raises(RuntimeError, match="'qubex_emulator' cannot verify and roll back"):
        _run_granted(push_to_github=push_to_github)

    pull.assert_not_called()
    push.assert_not_called()
    minimal.update.assert_not_called()
    saved = _saved_granted()
    assert saved.backend_status == "failed"
    assert saved.backend_verified is False
    assert params_file.read_text() == "data:\n  Q00: 0.1\n"
    assert _lock_count() == 0


def test_a_granted_apply_of_a_value_no_longer_stored_writes_nothing(
    init_db, monkeypatch, tmp_path
) -> None:
    _, params_file = _granted_apply_setup(
        monkeypatch, tmp_path, stored={"value": 0.2, "task_id": "manual"}
    )
    with pytest.raises(RuntimeError, match="before the write"):
        _run_granted()
    saved = _saved_granted()
    assert saved.backend_status == "failed"
    assert params_file.read_text() == "data:\n  Q00: 0.1\n"
    assert _lock_count() == 0


def test_a_reviewed_apply_of_a_value_replaced_since_writes_nothing(
    init_db, monkeypatch, tmp_path
) -> None:
    """A person's approval covers the committed value, not overwriting a newer one."""
    _, params_file = _granted_apply_setup(
        monkeypatch, tmp_path, stored={"value": 0.2, "task_id": "manual"}
    )
    AgentCandidateCommitDocument.get_collection().update_one(
        {"commit_id": "commit-granted"}, {"$set": {"backend_authority": "reviewed"}}
    )
    with pytest.raises(RuntimeError, match="before the write"):
        _run_granted()
    assert _saved_granted().backend_status == "failed"
    assert params_file.read_text() == "data:\n  Q00: 0.1\n"


def _chip_is_free() -> bool:
    lease = MongoBackendApplyLeaseStore().try_acquire(
        ResourceClaim("chip:chip-1"), LeaseHolder("probe", "a probe"), BACKEND_APPLY_LEASE_TTL
    )
    return lease is not None


def test_an_apply_waits_for_the_backend_parameters_and_then_fails(
    init_db, monkeypatch, tmp_path
) -> None:
    _, params_file = _granted_apply_setup(monkeypatch, tmp_path)
    monkeypatch.setattr(agent_candidate_apply_flow, "_RESOURCE_WAIT_SECONDS", 0.0)
    MongoBackendApplyLeaseStore().try_acquire(
        ResourceClaim("chip:chip-1"),
        LeaseHolder("m", "the manual edit m-1"),
        BACKEND_APPLY_LEASE_TTL,
    )

    with pytest.raises(RuntimeError, match="used by the manual edit m-1"):
        _run_granted()

    assert _saved_granted().backend_status == "failed"
    assert params_file.read_text() == "data:\n  Q00: 0.1\n"
    assert _lock_count() == 0
    assert not _chip_is_free()


def test_an_apply_whose_lease_was_taken_over_never_reverts_the_new_holders_value(
    init_db, monkeypatch, tmp_path
) -> None:
    """The replacement accepts the very value the old apply wrote, so they look the same."""
    backend, params_file = _granted_apply_setup(monkeypatch, tmp_path)

    def expire_and_accept_the_same_value() -> None:
        MongoBackendApplyLeaseStore().release_holder("agent-apply:commit-granted:token-granted")
        assert _chip_is_free()
        _ordinary_yaml_write(backend, "Q00", 0.12)

    _interleave_after_apply(monkeypatch, backend, expire_and_accept_the_same_value)
    with pytest.raises(RuntimeError, match="taken over"):
        _run_granted()

    saved = _saved_granted()
    assert saved.backend_status == "failed"
    assert "left as they are, not rolled back" in saved.backend_error
    assert params_file.read_text() == "data:\n  Q00: 0.12\n"
    # The failed apply leaves the new holder's lease alone.
    assert not _chip_is_free()


@pytest.mark.parametrize(("push", "mode"), [(False, "shared"), (True, "exclusive")])
def test_an_apply_uses_the_whole_checkout_only_to_push(
    init_db, monkeypatch, tmp_path, push, mode
) -> None:
    """Sessions of other chips keep starting while an apply writes one chip's files."""
    _granted_apply_setup(monkeypatch, tmp_path)
    claims: list[tuple[ResourceClaim, ...]] = []

    def refuse(requested, _holder, **_kwargs):
        claims.append(tuple(requested))
        raise RuntimeError("stop here")

    monkeypatch.setattr(agent_candidate_apply_flow, "hold_backend_resources", refuse)
    with pytest.raises(RuntimeError, match="stop here"):
        _run_granted(push_to_github=push)

    assert claims == [(ResourceClaim("chip:chip-1"), ResourceClaim("config-repository", mode))]


def test_a_finished_apply_frees_the_backend_parameters(init_db, monkeypatch, tmp_path) -> None:
    _granted_apply_setup(monkeypatch, tmp_path)
    _run_granted()
    assert _chip_is_free()


def test_a_terminal_hook_frees_the_backend_parameters_of_a_killed_apply(init_db) -> None:
    _insert_commit("commit-stuck", "applying")
    holder = agent_apply_holder("commit-stuck", "token-1")
    MongoBackendApplyLeaseStore().try_acquire(
        ResourceClaim("chip:chip-1"), holder, BACKEND_APPLY_LEASE_TTL
    )

    agent_candidate_apply_flow._on_apply_crashed(
        None, _flow_run("commit-stuck", dispatch_token="token-1"), None
    )

    assert _chip_is_free()


def _interleave_after_apply(monkeypatch, backend, write_between) -> None:
    """Run ``write_between`` right after the apply's YAML write lands."""
    updater = backend_params_updater(backend, "chip-1")
    assert isinstance(updater, VerifiedParamsUpdater)
    original_apply = updater.apply

    def apply_then_someone_writes(qid, parameters, record):
        changed = original_apply(qid, parameters, record)
        write_between()
        return changed

    monkeypatch.setattr(updater, "apply", apply_then_someone_writes)
    monkeypatch.setattr(
        agent_candidate_apply_flow, "backend_params_updater", lambda _backend, _chip_id: updater
    )


def _ordinary_yaml_write(backend, qid: str, value: float) -> None:
    """An ordinary workflow task's params write, through its own updater instance."""
    # Construct directly: the apply under test patches its backend_params_updater.
    updater = QubexParamsUpdater(backend, "chip-1")
    assert updater is not None
    updater.update(qid, {"drive_amplitude": {"value": value}})


def _save_stored_value(value: float) -> None:
    from qdash.repository.calibration_state import (
        CalibrationTarget,
        CalibrationWriteOptions,
        MongoCalibrationStateStore,
    )

    MongoCalibrationStateStore().apply_parameters(
        CalibrationTarget("project-1", "chip-1", "Q00", "qubit"),
        {"drive_amplitude": {"value": value}},
        CalibrationWriteOptions(username="bob", source="workflow"),
    )


def test_a_qubit_write_during_a_granted_apply_restores_the_files(
    init_db, monkeypatch, tmp_path
) -> None:
    backend, params_file = _granted_apply_setup(monkeypatch, tmp_path)
    # Another writer saves the parameter while the files are being written.
    _interleave_after_apply(monkeypatch, backend, lambda: _save_stored_value(0.3))
    with pytest.raises(RuntimeError, match="after the write"):
        _run_granted()
    assert _saved_granted().backend_status == "failed"
    assert params_file.read_text() == "data:\n  Q00: 0.1\n"
    assert _lock_count() == 0


def test_rollback_keeps_an_unrelated_workflow_write_to_the_same_file(
    init_db, monkeypatch, tmp_path
) -> None:
    from ruamel.yaml import YAML

    backend, params_file = _granted_apply_setup(monkeypatch, tmp_path)

    def unrelated_writer_then_freshness_failure() -> None:
        _ordinary_yaml_write(backend, "Q01", 0.25)
        _save_stored_value(0.3)

    _interleave_after_apply(monkeypatch, backend, unrelated_writer_then_freshness_failure)
    with pytest.raises(RuntimeError, match="after the write"):
        _run_granted()
    saved = _saved_granted()
    assert saved.backend_status == "failed"
    assert "left later changes in place" not in saved.backend_error
    assert dict(YAML().load(params_file.read_text())["data"]) == {"Q00": 0.1, "Q01": 0.25}
    assert _lock_count() == 0


def test_rollback_leaves_a_later_write_of_the_same_field_and_reports_it(
    init_db, monkeypatch, tmp_path
) -> None:
    from ruamel.yaml import YAML

    backend, params_file = _granted_apply_setup(monkeypatch, tmp_path)

    def same_field_writer() -> None:
        _ordinary_yaml_write(backend, "Q00", 0.3)
        _save_stored_value(0.3)

    _interleave_after_apply(monkeypatch, backend, same_field_writer)
    with pytest.raises(ValueError, match="verification failed"):
        _run_granted()
    saved = _saved_granted()
    assert saved.backend_status == "failed"
    assert "backend rollback left later changes in place" in saved.backend_error
    assert "drive_amplitude.yaml:Q00 changed after the apply" in saved.backend_error
    assert dict(YAML().load(params_file.read_text())["data"]) == {"Q00": 0.3}
    assert _lock_count() == 0


def test_rollback_after_verification_failure_keeps_an_unrelated_write(
    init_db, monkeypatch, tmp_path
) -> None:
    from ruamel.yaml import YAML

    backend, params_file = _granted_apply_setup(monkeypatch, tmp_path)
    params_file.unlink()
    updater = backend_params_updater(backend, "chip-1")
    assert isinstance(updater, VerifiedParamsUpdater)

    def verify_fails_after_unrelated_write(qid, parameters):
        _ordinary_yaml_write(backend, "Q01", 0.25)
        return set()

    monkeypatch.setattr(updater, "verify", verify_fails_after_unrelated_write)
    monkeypatch.setattr(
        agent_candidate_apply_flow, "backend_params_updater", lambda _backend, _chip_id: updater
    )
    with pytest.raises(RuntimeError, match="did not cover all target files"):
        _run_granted()
    # The apply created the file; rollback removes only its key and keeps the other value.
    assert dict(YAML().load(params_file.read_text())["data"]) == {"Q01": 0.25}
    assert _saved_granted().backend_status == "failed"
    assert _lock_count() == 0


def test_rollback_of_a_created_file_with_no_other_writer_removes_it(
    init_db, monkeypatch, tmp_path
) -> None:
    backend, params_file = _granted_apply_setup(monkeypatch, tmp_path)
    params_file.unlink()
    _interleave_after_apply(monkeypatch, backend, lambda: _save_stored_value(0.3))
    with pytest.raises(RuntimeError, match="after the write"):
        _run_granted()
    assert not params_file.exists()
    assert _lock_count() == 0


def test_a_granted_apply_waits_for_another_apply_holding_the_chip(
    init_db, monkeypatch, tmp_path
) -> None:
    from qdash.repository.agent_parameter_state import acquire_backend_apply_lock

    _, params_file = _granted_apply_setup(monkeypatch, tmp_path)
    _insert_commit("commit-other", "applying")
    assert (
        acquire_backend_apply_lock(
            project_id="project-1",
            chip_id="chip-1",
            session_id="session-1",
            commit_id="commit-other",
            token="token-1",
        )
        is None
    )
    with pytest.raises(RuntimeError, match="commit-other on chip chip-1 has not settled"):
        _run_granted()
    assert _saved_granted().backend_status == "failed"
    assert params_file.read_text() == "data:\n  Q00: 0.1\n"
    assert _lock_count() == 1


# ---------------------------------------------------------------- superseded and killed runs


def _hold_lease(commit_id: str, token: str) -> None:
    from qdash.repository.agent_parameter_state import acquire_backend_apply_lock

    assert (
        acquire_backend_apply_lock(
            project_id="project-1",
            chip_id="chip-1",
            session_id="session-1",
            commit_id=commit_id,
            token=token,
        )
        is None
    )


def _saved(commit_id: str) -> AgentCandidateCommitDocument:
    saved = AgentCandidateCommitDocument.find_one({"commit_id": commit_id}).run()
    assert saved is not None
    return saved


def test_a_run_of_a_superseded_dispatch_writes_nothing_and_keeps_the_retry_lease(
    init_db, monkeypatch
) -> None:
    """A run whose dispatch timed out and was retried under a new token is refused."""
    _insert_commit("commit-retried", "queued")
    _hold_lease("commit-retried", "token-1")
    create_backend = MagicMock()
    monkeypatch.setattr(agent_candidate_apply_flow, "create_backend", create_backend)
    monkeypatch.setattr(agent_candidate_apply_flow, "get_run_logger", MagicMock)

    with pytest.raises(RuntimeError, match="no longer queued"):
        agent_candidate_apply_flow.agent_candidate_apply(
            project_id="project-1",
            session_id="session-1",
            commit_id="commit-retried",
            push_to_github=False,
            dispatch_token="token-stale",
        )

    create_backend.assert_not_called()
    saved = _saved("commit-retried")
    assert saved.backend_status == "queued"
    assert saved.backend_error == ""
    assert _lock_count() == 1


def test_an_interrupted_apply_restores_the_files_fails_and_releases_the_lease(
    init_db, monkeypatch, tmp_path
) -> None:
    """A cancellation or signal mid-write undoes the write like any other failure."""
    backend, params_file = _granted_apply_setup(monkeypatch, tmp_path)
    updater = backend_params_updater(backend, "chip-1")
    assert isinstance(updater, VerifiedParamsUpdater)
    wrapped_updater = MagicMock(spec=updater, wraps=updater)
    wrapped_updater.verify.side_effect = KeyboardInterrupt
    monkeypatch.setattr(
        agent_candidate_apply_flow,
        "backend_params_updater",
        lambda _backend, _chip_id: wrapped_updater,
    )

    with pytest.raises(KeyboardInterrupt):
        agent_candidate_apply_flow.agent_candidate_apply(
            project_id="project-1",
            session_id="session-1",
            commit_id="commit-granted",
            push_to_github=False,
            dispatch_token="token-granted",
        )

    saved = _saved_granted()
    assert saved.backend_status == "failed"
    assert saved.backend_verified is False
    assert saved.backend_error == "KeyboardInterrupt"
    assert params_file.read_text() == "data:\n  Q00: 0.1\n"
    wrapped_updater.rollback.assert_called_once()
    assert _lock_count() == 0


def _flow_run(commit_id: str, **parameters: object) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(
        id="flow-run-1",
        parameters={
            "project_id": "project-1",
            "session_id": "session-1",
            "commit_id": commit_id,
            **parameters,
        },
    )


@pytest.mark.parametrize(
    "hook",
    [
        agent_candidate_apply_flow._on_apply_crashed,
        agent_candidate_apply_flow._on_apply_cancellation,
        agent_candidate_apply_flow._on_apply_failure,
    ],
)
@pytest.mark.parametrize("backend_status", ["queued", "applying"])
def test_a_terminal_hook_fails_a_stuck_apply_and_releases_its_lease(
    init_db, hook, backend_status
) -> None:
    """A killed run cannot run its own ``except``; the hook settles the apply instead."""
    _insert_commit("commit-stuck", backend_status)
    _hold_lease("commit-stuck", "token-1")

    hook(None, _flow_run("commit-stuck", dispatch_token="token-1"), None)

    saved = _saved("commit-stuck")
    assert saved.backend_status == "failed"
    assert saved.backend_verified is False
    assert "before it settled" in saved.backend_error
    assert saved.backend_applied_at is not None
    assert _lock_count() == 0


def test_a_terminal_hook_never_touches_a_newer_retry(init_db) -> None:
    """The hook of a superseded run leaves the retry's status and lease alone."""
    _insert_commit("commit-retried", "applying")
    _hold_lease("commit-retried", "token-1")

    agent_candidate_apply_flow._on_apply_crashed(
        None, _flow_run("commit-retried", dispatch_token="token-stale"), None
    )

    assert _saved("commit-retried").backend_status == "applying"
    assert _lock_count() == 1


def test_a_terminal_hook_without_a_token_matches_the_recorded_operation(init_db) -> None:
    """A run of an older deployment, sent no token, is matched by its flow run ID."""
    _insert_commit("commit-legacy", "applying")
    _hold_lease("commit-legacy", "token-1")
    AgentCandidateCommitDocument.get_collection().update_one(
        {"commit_id": "commit-legacy"}, {"$set": {"backend_operation_id": "another-flow-run"}}
    )

    agent_candidate_apply_flow._on_apply_crashed(None, _flow_run("commit-legacy"), None)
    assert _saved("commit-legacy").backend_status == "applying"
    assert _lock_count() == 1

    AgentCandidateCommitDocument.get_collection().update_one(
        {"commit_id": "commit-legacy"}, {"$set": {"backend_operation_id": "flow-run-1"}}
    )
    agent_candidate_apply_flow._on_apply_crashed(None, _flow_run("commit-legacy"), None)
    assert _saved("commit-legacy").backend_status == "failed"
    assert _lock_count() == 0


def test_a_terminal_hook_leaves_a_settled_apply_as_it_is(init_db) -> None:
    _insert_commit("commit-applied", "applied")

    agent_candidate_apply_flow._on_apply_failure(
        None, _flow_run("commit-applied", dispatch_token="token-1"), None
    )

    assert _saved("commit-applied").backend_status == "applied"


def test_an_apply_settled_by_reconciliation_mid_write_undoes_its_write(
    init_db, monkeypatch, tmp_path
) -> None:
    """A run the sweep already failed cannot mark itself applied; it restores the files."""
    from uuid import uuid4

    backend, params_file = _granted_apply_setup(monkeypatch, tmp_path)
    flow_run_id = str(uuid4())
    monkeypatch.setattr(
        agent_candidate_apply_flow, "read_flow_run_id_from_context", lambda: flow_run_id
    )
    updater = backend_params_updater(backend, "chip-1")
    assert isinstance(updater, VerifiedParamsUpdater)
    wrapped_updater = MagicMock(spec=updater, wraps=updater)

    def verify_after_reconciliation(*args: Any) -> Any:
        # The flow run is followed by the ID it recorded when it started applying.
        assert _saved_granted().backend_operation_id == flow_run_id
        AgentCandidateCommitDocument.get_collection().update_one(
            {"commit_id": "commit-granted", "backend_status": "applying"},
            {"$set": {"backend_status": "failed", "backend_error": "crashed"}},
        )
        return updater.verify(*args)

    wrapped_updater.verify.side_effect = verify_after_reconciliation
    monkeypatch.setattr(
        agent_candidate_apply_flow,
        "backend_params_updater",
        lambda _backend, _chip_id: wrapped_updater,
    )

    with pytest.raises(RuntimeError, match="settled by another process"):
        _run_granted()

    saved = _saved_granted()
    assert saved.backend_status == "failed"
    assert saved.backend_error == "crashed"
    assert params_file.read_text() == "data:\n  Q00: 0.1\n"
    assert _lock_count() == 0


def test_a_superseded_run_never_rolls_back_the_retry_that_applied(
    init_db, monkeypatch, tmp_path
) -> None:
    """A retry under a new token applied the same value; the stale run leaves its files."""
    retry = "token-2"
    backend, params_file = _granted_apply_setup(monkeypatch, tmp_path)
    updater = backend_params_updater(backend, "chip-1")
    assert isinstance(updater, VerifiedParamsUpdater)
    wrapped_updater = MagicMock(spec=updater, wraps=updater)

    def verify_after_retry_applied(*args: Any) -> Any:
        # Reconciliation failed this attempt; a retry wrote the same value and settled it.
        AgentCandidateCommitDocument.get_collection().update_one(
            {"commit_id": "commit-granted"},
            {"$set": {"backend_dispatch_token": retry, "backend_status": "applied"}},
        )
        return updater.verify(*args)

    wrapped_updater.verify.side_effect = verify_after_retry_applied
    monkeypatch.setattr(
        agent_candidate_apply_flow,
        "backend_params_updater",
        lambda _backend, _chip_id: wrapped_updater,
    )

    with pytest.raises(RuntimeError, match="settled by another process"):
        _run_granted()

    saved = _saved_granted()
    assert saved.backend_status == "applied"
    assert saved.backend_dispatch_token == retry
    assert "Q00: 0.12" in params_file.read_text()
    wrapped_updater.rollback.assert_not_called()


def test_a_duplicate_run_of_the_same_attempt_never_fails_the_run_applying_it(init_db) -> None:
    """Run B shares Run A's token, but Run A recorded itself; B's hook leaves A's apply alone."""
    _insert_commit("commit-dup", "applying")
    _hold_lease("commit-dup", "token-1")
    AgentCandidateCommitDocument.get_collection().update_one(
        {"commit_id": "commit-dup"}, {"$set": {"backend_operation_id": "run-a"}}
    )
    run_b = _flow_run("commit-dup", dispatch_token="token-1")
    run_b.id = "run-b"

    agent_candidate_apply_flow._on_apply_failure(None, run_b, None)

    saved = _saved("commit-dup")
    assert saved.backend_status == "applying"
    assert saved.backend_operation_id == "run-a"
    assert _lock_count() == 1
