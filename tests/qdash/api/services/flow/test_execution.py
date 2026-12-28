"""Tests for the execution coordinator."""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from qdash.api.lib.backend_manifest import get_backend_manifest
from qdash.api.lib.errors import AppError
from qdash.api.services.flow.execution import (
    EXECUTION_IN_PROGRESS_DETAIL,
    ExecutionCoordinator,
    FlowDispatchError,
    _resource_scope,
)
from qdash.common.config.path_resolver import execution_calib_data_dir
from qdash.common.execution_resources import ExecutionResourceScope
from qdash.common.mux_mapping import MuxMapping, MuxMappingError
from qdash.config import Settings
from qdash.datamodel.execution import ExecutionStatusModel
from qdash.repository import MongoExecutionLockRepository


def _lock(*, granted: bool = True, conflict: bool = False) -> MagicMock:
    return MagicMock(
        try_lock=MagicMock(return_value=granted),
        unlock=MagicMock(),
        has_conflict=MagicMock(return_value=conflict),
    )


def _coordinator(*, lock=None, executions=None, prefect=None, id_factory=None, reconcile=None):
    return ExecutionCoordinator(
        lock_repository=lock,
        execution_repository=executions,
        prefect=prefect or AsyncMock(),
        id_factory=id_factory or MagicMock(return_value="20240101-001"),
        reconcile_locks=reconcile,
    )


def _settings(client_url: str, prefect_public_url: str = "") -> Settings:
    return Settings.model_construct(
        client_url=client_url,
        ui_port=5714,
        prefect_port=4200,
        qdash_prefect_public_url=prefect_public_url,
    )


def _saved_row(executions: MagicMock):
    return executions.save.call_args.args[0]


class TestExecutionCoordinatorAvailability:
    """availability() reports whether the hardware a run needs is free, without claiming it."""

    def test_available_when_no_conflict(self):
        coordinator = _coordinator(lock=_lock())

        assert coordinator.availability(
            project_id="proj-1",
            chip_id="chip-1",
            parameters={},
            workflow=False,
        ) == (True, None)

    def test_reports_the_scoped_conflict(self):
        coordinator = _coordinator(lock=_lock(conflict=True))
        available, reason = coordinator.availability(
            project_id="proj-1",
            chip_id="chip-1",
            parameters={},
            workflow=False,
        )

        assert available is False
        assert reason == (
            "Another calibration is using hardware required by this run. "
            "Wait for it to finish or select different targets."
        )

    def test_reports_the_whole_chip_conflict_for_a_workflow(self):
        coordinator = _coordinator(lock=_lock(conflict=True))
        available, reason = coordinator.availability(
            project_id="proj-1",
            chip_id="chip-1",
            parameters={},
            workflow=True,
        )

        assert available is False
        assert reason == (
            "This workflow requires the entire chip for its steps. "
            "Another calibration is using this chip; wait for it to finish."
        )

    def test_missing_lock_repository_answers_503(self):
        with pytest.raises(AppError) as exc_info:
            _coordinator(lock=None).availability(
                project_id="proj-1",
                chip_id="chip-1",
                parameters={},
                workflow=False,
            )

        assert exc_info.value.status_code == 503


class TestExecutionCoordinatorEnsureAvailable:
    """ensure_available() refuses a run an existing claim would refuse, claiming nothing."""

    def test_passes_when_the_hardware_is_free(self):
        lock = _lock()

        _coordinator(lock=lock).ensure_available(
            project_id="proj-1", chip_id="chip-1", parameters={"qid": "0"}, workflow=False
        )

        lock.has_conflict.assert_called_once()
        lock.try_lock.assert_not_called()

    def test_refuses_a_conflict_with_the_claims_409(self):
        lock = _lock(conflict=True)

        with pytest.raises(AppError) as exc_info:
            _coordinator(lock=lock).ensure_available(
                project_id="proj-1", chip_id="chip-1", parameters={}, workflow=True
            )

        assert exc_info.value.status_code == 409
        assert exc_info.value.detail == EXECUTION_IN_PROGRESS_DETAIL
        lock.try_lock.assert_not_called()

    def test_checks_the_scope_the_claim_would_take(self):
        lock = _lock()
        scope = ExecutionResourceScope("chip-1", ("mux:0",), exclusive=False)
        mapping = MuxMapping.legacy()
        with (
            patch(
                "qdash.api.services.flow.execution.resolve_chip_mux_mapping",
                return_value=mapping,
            ) as resolve_mapping,
            patch(
                "qdash.api.services.flow.execution.resolve_execution_resource_scope",
                return_value=scope,
            ) as resolve_scope,
        ):
            _coordinator(lock=lock).ensure_available(
                project_id="proj-1", chip_id="chip-1", parameters={"qid": "0"}, workflow=False
            )

        resolve_mapping.assert_called_once_with("proj-1", "chip-1")
        resolve_scope.assert_called_once_with(
            "chip-1",
            {"qid": "0"},
            wiring_path=get_backend_manifest().wiring_path("chip-1"),
            mux_mapping=mapping,
        )
        lock.has_conflict.assert_called_once_with("proj-1", scope)

    def test_reads_the_wiring_of_the_backend_the_run_names(self, monkeypatch, tmp_path):
        lock = _lock()
        monkeypatch.setenv("DEFAULT_BACKEND", "qubex")
        monkeypatch.setenv("CONFIG_PATH", str(tmp_path))
        parameters = {"qid": "0", "backend_name": "my_backend"}
        with (
            patch(
                "qdash.api.services.flow.execution.resolve_chip_mux_mapping",
                return_value=MuxMapping.legacy(),
            ),
            patch(
                "qdash.api.services.flow.execution.resolve_execution_resource_scope",
                return_value=ExecutionResourceScope("chip-1", (), exclusive=True),
            ) as resolve_scope,
        ):
            _coordinator(lock=lock).ensure_available(
                project_id="proj-1", chip_id="chip-1", parameters=parameters, workflow=False
            )

        # A database-only backend has no wiring file, unlike the qubex default.
        assert get_backend_manifest("qubex").wiring_path("chip-1") is not None
        assert resolve_scope.call_args.kwargs["wiring_path"] is None

    def test_a_workflow_checks_the_whole_chip(self):
        lock = _lock()

        _coordinator(lock=lock).ensure_available(
            project_id="proj-1", chip_id="chip-1", parameters={"qid": "0"}, workflow=True
        )

        lock.has_conflict.assert_called_once_with(
            "proj-1", ExecutionResourceScope("chip-1", (), exclusive=True)
        )

    def test_skips_where_the_claim_skips(self):
        # Without a lock repository or a chip the claim takes no lock either.
        _coordinator(lock=None).ensure_available(
            project_id="proj-1", chip_id="chip-1", parameters={}, workflow=True
        )
        lock = _lock(conflict=True)
        _coordinator(lock=lock).ensure_available(
            project_id="proj-1", chip_id="", parameters={}, workflow=True
        )
        lock.has_conflict.assert_not_called()

    def test_a_lock_store_failure_is_raised_not_ignored(self):
        lock = _lock()
        lock.has_conflict.side_effect = RuntimeError("mongo down")

        with pytest.raises(RuntimeError, match="mongo down"):
            _coordinator(lock=lock).ensure_available(
                project_id="proj-1", chip_id="chip-1", parameters={}, workflow=True
            )

    def test_disjoint_targets_pass_and_overlapping_ones_are_refused(self, init_db):
        locks = MongoExecutionLockRepository()
        assert locks.try_lock(
            project_id="proj-1",
            execution_id="running",
            chip_id="chip-1",
            resources=("mux:0", "channel:Q00"),
            exclusive=False,
        )
        coordinator = _coordinator(lock=locks)

        def check(resources: tuple[str, ...]) -> None:
            with patch(
                "qdash.api.services.flow.execution.resolve_execution_resource_scope",
                return_value=ExecutionResourceScope("chip-1", resources, exclusive=False),
            ):
                coordinator.ensure_available(
                    project_id="proj-1", chip_id="chip-1", parameters={}, workflow=False
                )

        check(("mux:1", "channel:Q04"))
        with pytest.raises(AppError) as exc_info:
            check(("mux:0", "channel:Q01"))
        assert exc_info.value.status_code == 409
        # Unknown hardware is the whole chip, and the whole chip overlaps every claim.
        with pytest.raises(AppError):
            coordinator.ensure_available(
                project_id="proj-1", chip_id="chip-1", parameters={}, workflow=True
            )
        # Checking claimed nothing: only the running execution holds the lock.
        assert locks.try_lock(
            project_id="proj-1",
            execution_id="next",
            chip_id="chip-1",
            resources=("mux:1",),
            exclusive=False,
        )


class TestResourceScope:
    def test_an_unusable_chip_topology_claims_the_whole_chip(self):
        with (
            patch(
                "qdash.api.services.flow.execution.resolve_chip_mux_mapping",
                side_effect=MuxMappingError("Topology 'gone' not found"),
            ),
            patch(
                "qdash.api.services.flow.execution.resolve_execution_resource_scope"
            ) as resolve_scope,
        ):
            scope = _resource_scope("proj-1", " chip-1 ", {"qid": "0"}, workflow=False)

        assert scope == ExecutionResourceScope("chip-1", (), exclusive=True)
        resolve_scope.assert_not_called()

    def test_a_blank_chip_skips_the_chip_lookup(self):
        with patch("qdash.api.services.flow.execution.resolve_chip_mux_mapping") as resolve_mapping:
            scope = _resource_scope("proj-1", " ", {"qid": "0"}, workflow=False)

        resolve_mapping.assert_not_called()
        assert scope == ExecutionResourceScope("", (), exclusive=True)


class TestExecutionCoordinatorClaim:
    """_claim() claims the project execution lock for a run about to be dispatched."""

    def test_skips_without_a_lock_repository(self):
        result = _coordinator(lock=None)._claim(
            project_id="proj-1",
            username="user-1",
            chip_id="chip-1",
            parameters={},
            workflow=False,
        )

        assert result is None

    def test_skips_without_a_chip(self):
        lock = _lock()
        result = _coordinator(lock=lock)._claim(
            project_id="proj-1",
            username="user-1",
            chip_id="",
            parameters={},
            workflow=False,
        )

        assert result is None
        lock.try_lock.assert_not_called()

    def test_conflict_raises_409(self):
        with pytest.raises(AppError) as exc_info:
            _coordinator(lock=_lock(granted=False))._claim(
                project_id="proj-1",
                username="user-1",
                chip_id="chip-1",
                parameters={},
                workflow=False,
            )

        assert exc_info.value.status_code == 409
        assert "overlapping hardware resources" in str(exc_info.value.detail)

    def test_claims_the_whole_chip_for_a_workflow(self):
        lock = _lock()

        result = _coordinator(lock=lock)._claim(
            project_id="proj-1",
            username="user-1",
            chip_id="chip-1",
            parameters={},
            workflow=True,
        )

        assert result == "20240101-001"
        lock.try_lock.assert_called_once_with(
            project_id="proj-1",
            execution_id="20240101-001",
            chip_id="chip-1",
            resources=(),
            exclusive=True,
        )

    def test_claims_the_whole_chip_for_unresolved_targets(self):
        lock = _lock()

        _coordinator(lock=lock)._claim(
            project_id="proj-1",
            username="user-1",
            chip_id="chip-1",
            parameters={},
            workflow=False,
        )

        _, kwargs = lock.try_lock.call_args
        assert kwargs["exclusive"] is True
        assert kwargs["resources"] == ()


class TestExecutionCoordinatorConflictReconciliation:
    """A conflict reconciles stale claims once and checks again before refusing the run."""

    def test_a_free_launch_never_reconciles(self):
        reconcile = MagicMock()
        coordinator = _coordinator(lock=_lock(), reconcile=reconcile)

        coordinator.ensure_available(
            project_id="proj-1", chip_id="chip-1", parameters={}, workflow=True
        )
        coordinator._claim(
            project_id="proj-1",
            username="alice",
            chip_id="chip-1",
            parameters={},
            workflow=True,
        )

        reconcile.assert_not_called()

    def test_ensure_available_passes_once_a_stale_claim_is_released(self):
        lock = _lock()
        lock.has_conflict.side_effect = [True, False]
        reconcile = MagicMock()

        _coordinator(lock=lock, reconcile=reconcile).ensure_available(
            project_id="proj-1", chip_id="chip-1", parameters={}, workflow=True
        )

        reconcile.assert_called_once_with("proj-1")
        assert lock.has_conflict.call_count == 2

    def test_ensure_available_refuses_a_claim_still_held_after_reconciling(self):
        lock = _lock(conflict=True)
        reconcile = MagicMock()

        with pytest.raises(AppError) as exc_info:
            _coordinator(lock=lock, reconcile=reconcile).ensure_available(
                project_id="proj-1", chip_id="chip-1", parameters={}, workflow=True
            )

        assert exc_info.value.status_code == 409
        reconcile.assert_called_once_with("proj-1")
        assert lock.has_conflict.call_count == 2

    def test_claim_retries_once_a_stale_claim_is_released(self):
        lock = _lock()
        lock.try_lock.side_effect = [False, True]
        reconcile = MagicMock()

        execution_id = _coordinator(lock=lock, reconcile=reconcile)._claim(
            project_id="proj-1",
            username="alice",
            chip_id="chip-1",
            parameters={},
            workflow=True,
        )

        assert execution_id == "20240101-001"
        reconcile.assert_called_once_with("proj-1")
        assert lock.try_lock.call_count == 2

    def test_claim_refuses_a_claim_still_held_after_reconciling(self):
        lock = _lock(granted=False)
        reconcile = MagicMock()

        with pytest.raises(AppError) as exc_info:
            _coordinator(lock=lock, reconcile=reconcile)._claim(
                project_id="proj-1",
                username="alice",
                chip_id="chip-1",
                parameters={},
                workflow=True,
            )

        assert exc_info.value.status_code == 409
        assert exc_info.value.detail == EXECUTION_IN_PROGRESS_DETAIL
        reconcile.assert_called_once_with("proj-1")
        assert lock.try_lock.call_count == 2

    def test_a_reconciliation_failure_still_answers_the_conflict(self, caplog):
        lock = _lock(conflict=True, granted=False)
        reconcile = MagicMock(side_effect=RuntimeError("prefect down"))
        coordinator = _coordinator(lock=lock, reconcile=reconcile)

        with caplog.at_level(logging.WARNING, logger="uvicorn.app"):
            with pytest.raises(AppError) as checked:
                coordinator.ensure_available(
                    project_id="proj-1", chip_id="chip-1", parameters={}, workflow=True
                )
            with pytest.raises(AppError) as claimed:
                coordinator._claim(
                    project_id="proj-1",
                    username="alice",
                    chip_id="chip-1",
                    parameters={},
                    workflow=True,
                )

        assert checked.value.status_code == 409
        assert claimed.value.status_code == 409
        assert "Reconciling execution locks for project proj-1 failed" in caplog.text

    def test_a_stale_claim_of_an_ended_run_no_longer_refuses_a_launch(self, init_db):
        locks = MongoExecutionLockRepository()
        assert locks.try_lock(project_id="proj-1", execution_id="crashed", chip_id="chip-1")

        def reconcile(project_id: str) -> None:
            locks.unlock(project_id, "crashed")

        coordinator = _coordinator(lock=locks, reconcile=reconcile)
        coordinator.ensure_available(
            project_id="proj-1", chip_id="chip-1", parameters={}, workflow=True
        )
        assert (
            coordinator._claim(
                project_id="proj-1",
                username="alice",
                chip_id="chip-1",
                parameters={},
                workflow=True,
            )
            == "20240101-001"
        )
        assert locks.list_owner_execution_ids("proj-1") == ["20240101-001"]


class TestExecutionCoordinatorRelease:
    """_release() releases a lock claimed for a run that never reached the flow process."""

    def test_ignores_a_missing_execution_id(self):
        lock = _lock()

        _coordinator(lock=lock)._release("proj-1", None)

        lock.unlock.assert_not_called()

    def test_ignores_a_missing_lock_repository(self):
        unlock = MagicMock()

        with patch.object(MongoExecutionLockRepository, "unlock", unlock):
            _coordinator(lock=None)._release("proj-1", "20240101-001")

        unlock.assert_not_called()

    def test_unlocks_the_claimed_execution(self):
        lock = _lock()

        _coordinator(lock=lock)._release("proj-1", "20240101-001")

        lock.unlock.assert_called_once_with(project_id="proj-1", execution_id="20240101-001")

    def test_logs_a_failed_unlock(self, caplog):
        lock = MagicMock(unlock=MagicMock(side_effect=RuntimeError("db error")))

        with caplog.at_level(logging.WARNING):
            _coordinator(lock=lock)._release("proj-1", "20240101-001")

        assert "Failed to release the execution lock" in caplog.text


class TestExecutionCoordinatorScheduledExecution:
    """_create_scheduled_execution() pre-creates a row before the flow starts."""

    def test_skips_without_a_chip_id(self, caplog):
        with caplog.at_level(logging.WARNING):
            result = _coordinator()._create_scheduled_execution(
                project_id="proj-1",
                username="user-1",
                chip_id=None,
                name="my_flow",
                flow_run_id="run-1",
            )

        assert result is None
        assert "Skipping scheduled execution pre-creation" in caplog.text

    def test_records_a_scheduled_row(self):
        executions = MagicMock()

        result = _coordinator(executions=executions)._create_scheduled_execution(
            project_id="proj-1",
            username="user-1",
            chip_id="chip-1",
            name="my_flow",
            flow_run_id="run-1",
            execution_id="20240101-001",
            tags=["daily"],
        )

        row = _saved_row(executions)
        assert result == "20240101-001"
        assert row.execution_id == "20240101-001"
        assert row.project_id == "proj-1"
        assert row.username == "user-1"
        assert row.name == "my_flow"
        assert row.chip_id == "chip-1"
        assert row.tags == ["daily"]
        assert row.note == {"flow_run_id": "run-1"}
        assert row.status == ExecutionStatusModel.SCHEDULED
        assert row.calib_data_path == str(execution_calib_data_dir("user-1", "20240101-001"))

    def test_reuses_the_claimed_execution_id(self):
        executions = MagicMock()
        id_factory = MagicMock(return_value="fresh-id")

        _coordinator(executions=executions, id_factory=id_factory)._create_scheduled_execution(
            project_id="proj-1",
            username="user-1",
            chip_id="chip-1",
            name="my_flow",
            flow_run_id="run-1",
            execution_id="20240101-001",
        )

        id_factory.assert_not_called()
        assert _saved_row(executions).execution_id == "20240101-001"

    def test_mints_an_id_when_none_is_claimed(self):
        executions = MagicMock()
        id_factory = MagicMock(return_value="fresh-id")

        result = _coordinator(
            executions=executions, id_factory=id_factory
        )._create_scheduled_execution(
            project_id="proj-1",
            username="user-1",
            chip_id="chip-1",
            name="my_flow",
            flow_run_id="run-1",
        )

        assert result == "fresh-id"
        id_factory.assert_called_once_with("user-1", "chip-1", project_id="proj-1")
        assert _saved_row(executions).execution_id == "fresh-id"

    def test_returns_none_when_the_fallback_repository_fails(self, caplog):
        with patch("qdash.api.services.flow.execution.MongoExecutionRepository") as repository:
            repository.return_value.save.side_effect = RuntimeError("db unavailable")
            with caplog.at_level(logging.WARNING):
                result = _coordinator(executions=None)._create_scheduled_execution(
                    project_id="proj-1",
                    username="user-1",
                    chip_id="chip-1",
                    name="my_flow",
                    flow_run_id="run-1",
                )

        assert result is None
        assert "Failed to pre-create scheduled execution" in caplog.text


class TestExecutionCoordinatorDeployments:
    """Deployment lookups and deletions are delegated to Prefect."""

    @pytest.mark.asyncio
    async def test_reads_a_deployment_id(self):
        prefect = AsyncMock()
        prefect.read_deployment_id = AsyncMock(return_value="dep-1")

        result = await _coordinator(prefect=prefect).read_deployment_id("system/deployment")

        assert result == "dep-1"
        prefect.read_deployment_id.assert_called_once_with("system/deployment")

    @pytest.mark.asyncio
    async def test_deletes_a_deployment(self):
        prefect = AsyncMock()

        await _coordinator(prefect=prefect).delete_deployment("dep-1")

        prefect.delete_deployment.assert_called_once_with("dep-1")


class TestExecutionCoordinatorDispatchBackground:
    """dispatch_background() dispatches a run with no lock and no execution row."""

    @pytest.mark.asyncio
    async def test_returns_the_flow_run_id(self):
        prefect = AsyncMock()
        prefect.create_flow_run = AsyncMock(return_value="run-1")
        executions = MagicMock()

        result = await _coordinator(prefect=prefect, executions=executions).dispatch_background(
            deployment_id="dep-1",
            parameters={"qid": "0"},
            idempotency_key="key-1",
        )

        assert result == "run-1"
        prefect.create_flow_run.assert_called_once_with(
            deployment_id="dep-1",
            parameters={"qid": "0"},
            idempotency_key="key-1",
        )
        executions.save.assert_not_called()

    @pytest.mark.asyncio
    async def test_wraps_prefect_failures(self):
        prefect = AsyncMock()
        prefect.create_flow_run = AsyncMock(side_effect=RuntimeError("prefect down"))

        with pytest.raises(FlowDispatchError, match="prefect down"):
            await _coordinator(prefect=prefect).dispatch_background(
                deployment_id="dep-1",
                parameters={},
            )


class TestExecutionCoordinatorDispatchRun:
    """dispatch_run() claims, dispatches, records and maps a run."""

    @pytest.mark.asyncio
    async def test_records_the_run_and_the_scheduled_row(self):
        prefect = AsyncMock()
        prefect.create_flow_run = AsyncMock(return_value="run-1")
        executions = MagicMock()
        lock = _lock()

        result = await _coordinator(lock=lock, executions=executions, prefect=prefect).dispatch_run(
            project_id="proj-1",
            username="user-1",
            chip_id="chip-1",
            name="my_flow",
            deployment_id="dep-1",
            parameters={},
            tags=["daily"],
            workflow=True,
        )

        assert result.flow_run_id == "run-1"
        assert result.execution_id == "20240101-001"
        assert "runs/flow-run/run-1" in result.flow_run_url
        assert result.qdash_ui_url.endswith("/execution/chip-1/20240101-001")
        assert lock.try_lock.call_args.kwargs["exclusive"] is True
        assert _saved_row(executions).note == {"flow_run_id": "run-1"}

    @pytest.mark.asyncio
    async def test_scopes_the_lock_to_the_requested_targets(self):
        prefect = AsyncMock()
        prefect.create_flow_run = AsyncMock(return_value="run-1")
        lock = _lock()
        scope = ExecutionResourceScope("chip-1", ("mux:0", "channel:Q00"), exclusive=False)

        mapping = MuxMapping.legacy()
        with (
            patch(
                "qdash.api.services.flow.execution.resolve_chip_mux_mapping",
                return_value=mapping,
            ) as resolve_mapping,
            patch(
                "qdash.api.services.flow.execution.resolve_execution_resource_scope",
                return_value=scope,
            ) as resolve_scope,
        ):
            await _coordinator(lock=lock, executions=MagicMock(), prefect=prefect).dispatch_run(
                project_id="proj-1",
                username="user-1",
                chip_id="chip-1",
                name="my_flow",
                deployment_id="dep-1",
                parameters={"qid": "Q00"},
            )

        # The project is needed to resolve the chip topology's MUX mapping.
        resolve_mapping.assert_called_once_with("proj-1", "chip-1")
        resolve_scope.assert_called_once_with(
            "chip-1",
            {"qid": "Q00"},
            wiring_path=get_backend_manifest().wiring_path("chip-1"),
            mux_mapping=mapping,
        )
        lock.try_lock.assert_called_once_with(
            project_id="proj-1",
            execution_id="20240101-001",
            chip_id="chip-1",
            resources=("mux:0", "channel:Q00"),
            exclusive=False,
        )

    @pytest.mark.asyncio
    async def test_releases_the_lock_when_prefect_fails(self):
        prefect = AsyncMock()
        prefect.create_flow_run = AsyncMock(side_effect=RuntimeError("prefect down"))
        lock = _lock()

        with pytest.raises(FlowDispatchError, match="prefect down"):
            await _coordinator(lock=lock, prefect=prefect).dispatch_run(
                project_id="proj-1",
                username="user-1",
                chip_id="chip-1",
                name="my_flow",
                deployment_id="dep-1",
                parameters={},
            )

        lock.unlock.assert_called_once_with(project_id="proj-1", execution_id="20240101-001")

    @pytest.mark.asyncio
    async def test_keeps_the_run_when_the_scheduled_row_fails(self):
        prefect = AsyncMock()
        prefect.create_flow_run = AsyncMock(return_value="run-1")
        executions = MagicMock()
        executions.save.side_effect = RuntimeError("db down")
        lock = _lock()

        result = await _coordinator(lock=lock, executions=executions, prefect=prefect).dispatch_run(
            project_id="proj-1",
            username="user-1",
            chip_id="chip-1",
            name="my_flow",
            deployment_id="dep-1",
            parameters={},
        )

        assert result.flow_run_id == "run-1"
        assert result.execution_id is None
        assert result.qdash_ui_url.endswith("/execution/chip-1")
        lock.unlock.assert_called_once()

    @pytest.mark.asyncio
    async def test_skips_lock_and_row_without_a_chip(self):
        prefect = AsyncMock()
        prefect.create_flow_run = AsyncMock(return_value="run-1")
        executions = MagicMock()
        lock = _lock()

        result = await _coordinator(lock=lock, executions=executions, prefect=prefect).dispatch_run(
            project_id="proj-1",
            username="user-1",
            chip_id="",
            name="my_flow",
            deployment_id="dep-1",
            parameters={},
        )

        assert result.execution_id is None
        assert result.qdash_ui_url.endswith("/execution")
        lock.try_lock.assert_not_called()
        executions.save.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("client_url", "origin"),
        [
            ("https://qdash.example.test:8443", "https://qdash.example.test:8443"),
            ("https://qdash.example.test/", "https://qdash.example.test"),
            ("", "http://localhost:5714"),
        ],
    )
    async def test_builds_links_from_the_qdash_url(self, client_url, origin):
        prefect = AsyncMock()
        prefect.create_flow_run = AsyncMock(return_value="run-1")

        with patch(
            "qdash.api.services.flow.execution.get_settings",
            return_value=_settings(client_url),
        ):
            result = await _coordinator(
                lock=_lock(), executions=MagicMock(), prefect=prefect
            ).dispatch_run(
                project_id="proj-1",
                username="user-1",
                chip_id="chip-1",
                name="my_flow",
                deployment_id="dep-1",
                parameters={},
            )

        # Prefect is served under /prefect of the QDash URL, never on its own port.
        assert result.flow_run_url == f"{origin}/prefect/runs/flow-run/run-1"
        assert result.qdash_ui_url == f"{origin}/execution/chip-1/20240101-001"

    @pytest.mark.asyncio
    async def test_links_flow_runs_to_an_explicit_prefect_public_url(self):
        """qdash server start serves no /prefect; it names its Prefect server instead."""
        prefect = AsyncMock()
        prefect.create_flow_run = AsyncMock(return_value="run-1")

        with patch(
            "qdash.api.services.flow.execution.get_settings",
            return_value=_settings("http://127.0.0.1:5715", "http://127.0.0.1:4200/"),
        ):
            result = await _coordinator(
                lock=_lock(), executions=MagicMock(), prefect=prefect
            ).dispatch_run(
                project_id="proj-1",
                username="user-1",
                chip_id="chip-1",
                name="my_flow",
                deployment_id="dep-1",
                parameters={},
            )

        assert result.flow_run_url == "http://127.0.0.1:4200/runs/flow-run/run-1"
        assert result.qdash_ui_url == "http://127.0.0.1:5715/execution/chip-1/20240101-001"


class TestExecutionCoordinatorProjectCheck:
    """With a project repository, a run of a missing project never reaches Prefect."""

    @staticmethod
    def _dispatch(coordinator: ExecutionCoordinator, chip_id: str):
        return coordinator.dispatch_run(
            project_id="proj-1",
            username="user-1",
            chip_id=chip_id,
            name="my_flow",
            deployment_id="dep-1",
            parameters={},
            workflow=True,
        )

    @staticmethod
    def _with_projects(lock: MagicMock, projects: MagicMock, prefect: AsyncMock):
        return ExecutionCoordinator(
            lock_repository=lock,
            execution_repository=MagicMock(),
            prefect=prefect,
            id_factory=MagicMock(return_value="20240101-001"),
            project_repository=projects,
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("chip_id", ["chip-1", ""])
    async def test_refuses_a_deleted_project_and_releases_its_claim(self, chip_id: str):
        lock, prefect = _lock(), AsyncMock()
        projects = MagicMock(find_by_id=MagicMock(return_value=None))

        with pytest.raises(AppError) as exc_info:
            await self._dispatch(self._with_projects(lock, projects, prefect), chip_id)

        assert exc_info.value.status_code == 404
        prefect.create_flow_run.assert_not_awaited()
        if chip_id:
            lock.unlock.assert_called_once_with(project_id="proj-1", execution_id="20240101-001")
        else:
            lock.try_lock.assert_not_called()
            lock.unlock.assert_not_called()

    @pytest.mark.asyncio
    async def test_releases_the_claim_when_the_project_lookup_fails(self):
        lock, prefect = _lock(), AsyncMock()
        projects = MagicMock(find_by_id=MagicMock(side_effect=RuntimeError("db down")))

        with pytest.raises(RuntimeError, match="db down"):
            await self._dispatch(self._with_projects(lock, projects, prefect), "chip-1")

        prefect.create_flow_run.assert_not_awaited()
        lock.unlock.assert_called_once_with(project_id="proj-1", execution_id="20240101-001")

    @pytest.mark.asyncio
    async def test_dispatches_a_run_of_an_existing_project(self):
        lock, prefect = _lock(), AsyncMock()
        prefect.create_flow_run = AsyncMock(return_value="run-1")
        projects = MagicMock(find_by_id=MagicMock(return_value=MagicMock()))

        result = await self._dispatch(self._with_projects(lock, projects, prefect), "chip-1")

        assert result.flow_run_id == "run-1"
        lock.unlock.assert_not_called()
