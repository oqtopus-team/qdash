"""Tests for flow router endpoints."""

import logging
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from typing_extensions import override

from qdash.api.adapters.prefect.deployment import PrefectDeploymentClient
from qdash.api.services.orchestration import DeploymentRegistrationError, SchedulePauseError
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution.flow import FlowDocument
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.repository.flow import MongoFlowRepository
from tests.qdash.api._operation_errors import ERRORS_LOGGER, assert_operation_failure


@pytest.fixture
def test_project(init_db):
    """Create a test project with owner membership."""
    user = UserDocument(
        username="test_user",
        hashed_password="hashed",
        access_token="test_token",
        default_project_id="test_project",
        system_info=SystemInfoModel(),
    )
    user.insert()

    project = ProjectDocument(
        project_id="test_project",
        name="Test Project",
        owner_user_id=user.user_id,
        owner_username="test_user",
    )
    project.insert()

    membership = ProjectMembershipDocument(
        project_id="test_project",
        user_id=user.user_id,
        username="test_user",
        role=ProjectRole.OWNER,
        status="active",
        invited_by_user_id=user.user_id,
        invited_by="test_user",
    )
    membership.insert()

    return project


@pytest.fixture
def auth_headers():
    """Get authentication headers with project context."""
    return {
        "Authorization": "Bearer test_token",
        "X-Project-Id": "test_project",
    }


@pytest.fixture
def editor_auth_headers(test_project):
    """Create an editor user and return authentication headers."""
    user = UserDocument(
        username="editor_user",
        hashed_password="hashed",
        access_token="editor_token",
        default_project_id="test_project",
        system_info=SystemInfoModel(),
    )
    user.insert()

    membership = ProjectMembershipDocument(
        project_id="test_project",
        user_id=user.user_id,
        username="editor_user",
        role=ProjectRole.EDITOR,
        status="active",
        invited_by="test_user",
    )
    membership.insert()

    return {
        "Authorization": "Bearer editor_token",
        "X-Project-Id": "test_project",
    }


@pytest.fixture
def sample_flow(test_project):
    """Create a sample flow in the database."""
    flow = FlowDocument(
        project_id="test_project",
        name="test_flow",
        username="test_user",
        chip_id="test_chip",
        description="A test flow",
        flow_function_name="run_test_flow",
        default_parameters={"username": "test_user", "chip_id": "test_chip", "qids": ["0", "1"]},
        file_path="/app/flows/test_user/test_flow.py",
        deployment_id="test-deployment-id",
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
        tags=["test"],
        folder="daily/t1",
    )
    flow.insert()
    return flow


class TestFlowRouter:
    """Tests for flow-related API endpoints."""

    def test_list_flows_empty(self, test_client, test_project, auth_headers):
        """Test listing flows when no flows exist."""
        response = test_client.get("/flows", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        assert data["flows"] == []

    def test_list_flows_with_data(self, test_client, test_project, auth_headers, sample_flow):
        """Test listing flows when flows exist."""
        response = test_client.get("/flows", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert len(data["flows"]) == 1
        assert data["flows"][0]["name"] == "test_flow"
        assert data["flows"][0]["created_by"] == "test_user"
        assert data["flows"][0]["folder"] == "daily/t1"
        assert data["flows"][0]["file_exists"] is False

    def test_list_flows_marks_stored_sources(self, test_client, test_project, auth_headers):
        """Test listing flows reports whether the flow's source is stored."""
        flow = FlowDocument(
            project_id="test_project",
            name="existing_flow",
            username="test_user",
            chip_id="test_chip",
            description="An existing flow",
            flow_function_name="run_existing_flow",
            file_path="test_project/existing_flow.py",
            code="from prefect import flow\n",
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
            tags=[],
        )
        flow.insert()

        response = test_client.get("/flows", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert data["flows"][0]["name"] == "existing_flow"
        assert data["flows"][0]["file_exists"] is True

    def test_list_flows_filters_by_project(self, test_client, test_project, auth_headers):
        """Test that listing flows only returns flows for the current project."""
        flow1 = FlowDocument(
            project_id="test_project",
            name="flow_project1",
            username="test_user",
            chip_id="chip1",
            flow_function_name="run_flow1",
            file_path="/app/flows/test_user/flow1.py",
        )
        flow1.insert()

        flow2 = FlowDocument(
            project_id="other_project",
            name="flow_project2",
            username="test_user",
            chip_id="chip2",
            flow_function_name="run_flow2",
            file_path="/app/flows/test_user/flow2.py",
        )
        flow2.insert()

        response = test_client.get("/flows", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert len(data["flows"]) == 1
        assert data["flows"][0]["name"] == "flow_project1"

    def test_list_flows_includes_other_project_members_flows(
        self, test_client, test_project, editor_auth_headers, sample_flow
    ):
        """Test that project members can see flows created by other members."""
        response = test_client.get("/flows", headers=editor_auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert len(data["flows"]) == 1
        assert data["flows"][0]["name"] == "test_flow"

    def test_list_flows_requires_authentication(self, test_client, test_project):
        """Test that listing flows without auth returns 401."""
        response = test_client.get("/flows")
        assert response.status_code == 401

    def test_list_flows_invalid_token(self, test_client, test_project):
        """Test that listing flows with invalid token returns 401."""
        headers = {
            "Authorization": "Bearer invalid_token",
            "X-Project-Id": "test_project",
        }
        response = test_client.get("/flows", headers=headers)
        assert response.status_code == 401


class TestFlowMove:
    """Tests for PATCH /flows/{name}/folder."""

    def test_move_flow_updates_only_the_folder(
        self, test_client, test_project, auth_headers, sample_flow
    ):
        response = test_client.patch(
            "/flows/test_flow/folder", headers=auth_headers, json={"folder": "/weekly/"}
        )

        assert response.status_code == 200, response.text
        assert response.json()["folder"] == "weekly"
        stored = FlowDocument.find_one({"project_id": "test_project", "name": "test_flow"}).run()
        assert stored is not None
        assert stored.folder == "weekly"
        assert stored.file_path == sample_flow.file_path
        assert stored.deployment_id == sample_flow.deployment_id

    def test_move_flow_to_the_root(self, test_client, test_project, auth_headers, sample_flow):
        response = test_client.patch(
            "/flows/test_flow/folder", headers=auth_headers, json={"folder": ""}
        )

        assert response.status_code == 200, response.text
        assert response.json()["folder"] == ""

    def test_move_flow_rejects_a_bad_folder(
        self, test_client, test_project, auth_headers, sample_flow
    ):
        response = test_client.patch(
            "/flows/test_flow/folder", headers=auth_headers, json={"folder": "../x"}
        )

        assert response.status_code == 400

    def test_move_flow_not_found(self, test_client, test_project, auth_headers):
        response = test_client.patch(
            "/flows/missing/folder", headers=auth_headers, json={"folder": "a"}
        )

        assert response.status_code == 404


class TestFlowExecution:
    """Tests for flow execution endpoint."""

    def test_execute_flow_passes_project_id_and_flow_name(
        self, test_client, test_project, auth_headers, sample_flow
    ):
        """Test that execute_flow passes project_id and flow_name to Prefect parameters.

        project_id is passed for multi-tenancy support, allowing workflows to
        operate within the correct project context.
        """
        create_flow_run = AsyncMock(return_value="test-flow-run-id")

        with patch(
            "qdash.api.adapters.prefect.gateway.PrefectGateway.create_flow_run",
            new=create_flow_run,
        ):
            response = test_client.post(
                "/flows/test_flow/execute",
                headers=auth_headers,
                json={"parameters": {}},
            )

        assert response.status_code == 200

        # Verify parameters passed to Prefect
        parameters = create_flow_run.call_args.kwargs["parameters"]

        # project_id should be passed for multi-tenancy
        assert "project_id" in parameters
        assert parameters["project_id"] == "test_project"

        # flow_name should be passed for display purposes
        assert "flow_name" in parameters
        assert parameters["flow_name"] == "test_flow"

    def test_execute_flow_merges_default_parameters(
        self, test_client, test_project, auth_headers, sample_flow
    ):
        """Test that execute_flow merges request parameters with default_parameters."""
        create_flow_run = AsyncMock(return_value="test-flow-run-id")

        with patch(
            "qdash.api.adapters.prefect.gateway.PrefectGateway.create_flow_run",
            new=create_flow_run,
        ):
            response = test_client.post(
                "/flows/test_flow/execute",
                headers=auth_headers,
                json={"parameters": {"custom_param": "custom_value"}},
            )

        assert response.status_code == 200

        parameters = create_flow_run.call_args.kwargs["parameters"]

        # Default parameters should be present
        assert parameters.get("username") == "test_user"
        assert parameters.get("chip_id") == "test_chip"
        assert parameters.get("qids") == ["0", "1"]

        # Custom parameter should be merged
        assert parameters.get("custom_param") == "custom_value"

        # flow_name should be added
        assert parameters.get("flow_name") == "test_flow"

    def test_execute_flow_not_found(self, test_client, test_project, auth_headers):
        """Test that executing non-existent flow returns 404."""
        response = test_client.post(
            "/flows/nonexistent_flow/execute",
            headers=auth_headers,
            json={"parameters": {}},
        )
        assert response.status_code == 404

    def test_execute_flow_requires_authentication(self, test_client, test_project, sample_flow):
        """Test that executing flow without auth returns 401."""
        response = test_client.post(
            "/flows/test_flow/execute",
            json={"parameters": {}},
        )
        assert response.status_code == 401

    def test_execute_flow_wrong_project(self, test_client, test_project, auth_headers):
        """Test that executing another project's flow returns 404."""
        flow = FlowDocument(
            project_id="other_project",
            name="other_flow",
            username="test_user",
            chip_id="chip",
            flow_function_name="run_flow",
            file_path="/app/flows/test_user/other_flow.py",
            deployment_id="other-deployment-id",
        )
        flow.insert()

        response = test_client.post(
            "/flows/other_flow/execute",
            headers=auth_headers,
            json={"parameters": {}},
        )

        # Project isolation hides another project's flow
        assert response.status_code == 404

    def test_execute_flow_created_by_other_member_uses_requesting_user(
        self, test_client, test_project, editor_auth_headers, sample_flow
    ):
        """Test that project members can execute shared flows as themselves."""
        create_flow_run = AsyncMock(return_value="test-flow-run-id")

        with patch(
            "qdash.api.adapters.prefect.gateway.PrefectGateway.create_flow_run",
            new=create_flow_run,
        ):
            response = test_client.post(
                "/flows/test_flow/execute",
                headers=editor_auth_headers,
                json={"parameters": {}},
            )

        assert response.status_code == 200

        parameters = create_flow_run.call_args.kwargs["parameters"]
        assert parameters["username"] == "editor_user"
        assert parameters["project_id"] == "test_project"


class TestFlowExecutionRunRecording:
    """A run is recorded before its launch only when its chip is known before it."""

    @pytest.fixture
    def chipless_flow(self, test_project):
        flow = FlowDocument(
            project_id="test_project",
            name="chipless_flow",
            username="test_user",
            chip_id="",
            flow_function_name="run_chipless_flow",
            default_parameters={"qids": ["0"]},
            file_path="/app/flows/test_user/chipless_flow.py",
            deployment_id="chipless-deployment-id",
        )
        flow.insert()
        return flow

    @staticmethod
    def _recorded() -> tuple[int, int]:
        from qdash.dbmodel.calibration.calibration_session import CalibrationSessionDocument
        from qdash.dbmodel.calibration.run import RunDocument

        return (
            CalibrationSessionDocument.find({"project_id": "test_project"}).count(),
            RunDocument.find({"project_id": "test_project"}).count(),
        )

    @pytest.mark.parametrize(
        "options",
        [
            {"idempotency_key": "tool-call-1"},
            {"calibration_session_id": "cs-anything"},
            {"idempotency_key": "tool-call-1", "calibration_session_id": "cs-anything"},
        ],
    )
    def test_chipless_flow_with_session_or_key_is_refused_before_launch(
        self, test_client, auth_headers, chipless_flow, options
    ):
        create_flow_run = AsyncMock(return_value="never")
        with patch(
            "qdash.api.adapters.prefect.gateway.PrefectGateway.create_flow_run",
            new=create_flow_run,
        ):
            response = test_client.post(
                "/flows/chipless_flow/execute",
                headers=auth_headers,
                json={"parameters": {}, **options},
            )

        assert response.status_code == 400
        detail = response.json()["detail"]
        assert "names no chip" in detail
        assert "Nothing was started" in detail
        assert "parameters.chip_id" in detail
        create_flow_run.assert_not_awaited()
        assert self._recorded() == (0, 0)

    def test_chipless_flow_with_chip_parameter_is_recorded(
        self, test_client, auth_headers, chipless_flow
    ):
        create_flow_run = AsyncMock(return_value="flow-run-1")
        with patch(
            "qdash.api.adapters.prefect.gateway.PrefectGateway.create_flow_run",
            new=create_flow_run,
        ):
            response = test_client.post(
                "/flows/chipless_flow/execute",
                headers=auth_headers,
                json={"parameters": {"chip_id": "chip-a"}, "idempotency_key": "tool-call-1"},
            )

        assert response.status_code == 200
        assert response.json()["calibration_run_id"]
        create_flow_run.assert_awaited_once()
        assert self._recorded() == (1, 1)

    def test_chipless_flow_without_options_defers_recording_to_the_worker(
        self, test_client, auth_headers, chipless_flow
    ):
        from qdash.datamodel.calibration_session import CALIBRATION_RUN_CONTEXT_KEY

        create_flow_run = AsyncMock(return_value="flow-run-2")
        with patch(
            "qdash.api.adapters.prefect.gateway.PrefectGateway.create_flow_run",
            new=create_flow_run,
        ):
            response = test_client.post(
                "/flows/chipless_flow/execute", headers=auth_headers, json={"parameters": {}}
            )

        assert response.status_code == 200
        body = response.json()
        assert body["calibration_run_id"] is None
        assert body["calibration_session_id"] is None
        create_flow_run.assert_awaited_once()
        context = create_flow_run.call_args.kwargs.get("context") or {}
        assert CALIBRATION_RUN_CONTEXT_KEY not in context
        assert self._recorded() == (0, 0)

    def test_known_chip_flow_with_key_is_recorded_and_replayed(
        self, test_client, auth_headers, sample_flow
    ):
        create_flow_run = AsyncMock(return_value="flow-run-3")
        with patch(
            "qdash.api.adapters.prefect.gateway.PrefectGateway.create_flow_run",
            new=create_flow_run,
        ):
            first = test_client.post(
                "/flows/test_flow/execute",
                headers=auth_headers,
                json={"parameters": {}, "idempotency_key": "tool-call-2"},
            )
            second = test_client.post(
                "/flows/test_flow/execute",
                headers=auth_headers,
                json={"parameters": {}, "idempotency_key": "tool-call-2"},
            )

        assert first.status_code == second.status_code == 200
        assert first.json()["calibration_run_id"] == second.json()["calibration_run_id"]
        assert second.json()["replayed"] is True
        create_flow_run.assert_awaited_once()

        from qdash.datamodel.calibration_session import CALIBRATION_RUN_CONTEXT_KEY
        from qdash.dbmodel.calibration.run import RunDocument

        # Only the flow run QDash created receives the launch's dispatch token, and no
        # response carries it.
        run = RunDocument.find_one({"run_id": first.json()["calibration_run_id"]}).run()
        assert run is not None
        handed = create_flow_run.call_args.kwargs["context"][CALIBRATION_RUN_CONTEXT_KEY]
        assert handed["run_id"] == run.run_id
        assert handed["dispatch_token"] == run.dispatch_token
        assert run.dispatch_token not in first.text
        assert run.dispatch_token not in second.text


class TestFlowExecutionTriage:
    """A flow launched with an enabled triage records it pending on its run."""

    CREATE = "qdash.api.adapters.prefect.gateway.PrefectGateway.create_flow_run"
    AGENT = "qdash.api.services.calibration_run_launch.load_agent_config"

    @staticmethod
    def _run(run_id: str):
        from qdash.dbmodel.calibration.run import RunDocument

        run = RunDocument.find_one({"run_id": run_id}).run()
        assert run is not None
        return run

    def _execute(self, test_client, headers, body, *, agent_enabled: bool = True):
        from qdash.agent.config import AgentConfig
        from qdash.dbmodel.execution.execution_lock import ExecutionLockDocument

        create_flow_run = AsyncMock(return_value="flow-run-triage")
        with (
            patch(self.CREATE, new=create_flow_run),
            patch(self.AGENT, new=lambda: AgentConfig(enabled=agent_enabled)),
        ):
            response = test_client.post("/flows/test_flow/execute", headers=headers, json=body)
        # Each launch claims the chip; the next one in a test is a new launch.
        ExecutionLockDocument.get_collection().delete_many({})
        return response, create_flow_run

    def test_enabled_triage_is_recorded_pending(self, test_client, auth_headers, sample_flow):
        response, _ = self._execute(
            test_client,
            auth_headers,
            {
                "parameters": {},
                "triage": {"enabled": True, "mode": "auto_recover", "max_retries_per_qubit": 2},
            },
        )

        assert response.status_code == 200, response.text
        triage = self._run(response.json()["calibration_run_id"]).triage
        assert triage is not None
        assert triage.status == "pending"
        assert triage.triggered_by == "test_user"
        assert triage.config.mode == "auto_recover"
        assert triage.config.max_retries_per_qubit == 2
        assert triage.config.max_total_retries == 4

    def test_disabled_agent_refuses_before_launch(self, test_client, auth_headers, sample_flow):
        response, create_flow_run = self._execute(
            test_client,
            auth_headers,
            {"parameters": {}, "triage": {"enabled": True}},
            agent_enabled=False,
        )

        assert response.status_code == 400
        assert "Agent" in response.json()["detail"]
        create_flow_run.assert_not_awaited()
        from qdash.dbmodel.calibration.run import RunDocument

        assert RunDocument.find({"project_id": "test_project"}).count() == 0

    def test_disabled_triage_records_none_and_keeps_the_hash(
        self, test_client, auth_headers, sample_flow
    ):
        plain, _ = self._execute(
            test_client, auth_headers, {"parameters": {}, "idempotency_key": "plain"}
        )
        off, _ = self._execute(
            test_client,
            auth_headers,
            {"parameters": {}, "idempotency_key": "off", "triage": {"enabled": False}},
            agent_enabled=False,
        )

        assert plain.status_code == off.status_code == 200
        plain_run = self._run(plain.json()["calibration_run_id"])
        off_run = self._run(off.json()["calibration_run_id"])
        assert off_run.triage is None
        assert off_run.request_hash == plain_run.request_hash

    def test_a_recorded_launch_replays_after_the_agent_was_disabled(
        self, test_client, auth_headers, sample_flow
    ):
        body = {"parameters": {}, "idempotency_key": "replay", "triage": {"enabled": True}}
        first, _ = self._execute(test_client, auth_headers, body)
        replayed, create_flow_run = self._execute(
            test_client, auth_headers, body, agent_enabled=False
        )
        fresh, _ = self._execute(
            test_client,
            auth_headers,
            {**body, "idempotency_key": "fresh"},
            agent_enabled=False,
        )

        assert first.status_code == 200, first.text
        assert replayed.status_code == 200, replayed.text
        assert replayed.json()["replayed"] is True
        assert replayed.json()["calibration_run_id"] == first.json()["calibration_run_id"]
        create_flow_run.assert_not_awaited()
        # A new launch still needs the Agent.
        assert fresh.status_code == 400

    def test_a_retry_with_another_triage_is_a_different_request(
        self, test_client, auth_headers, sample_flow
    ):
        first, _ = self._execute(
            test_client, auth_headers, {"parameters": {}, "idempotency_key": "same"}
        )
        retried, _ = self._execute(
            test_client,
            auth_headers,
            {"parameters": {}, "idempotency_key": "same", "triage": {"enabled": True}},
        )

        assert first.status_code == 200
        assert retried.status_code == 409
        assert "was used for a different request" in retried.json()["detail"]


class TestFlowExecutionOnBusyHardware:
    """A saved flow whose chip is already claimed is refused before anything is recorded."""

    CREATE = "qdash.api.adapters.prefect.gateway.PrefectGateway.create_flow_run"

    @staticmethod
    def _hold(chip_id: str, resources: tuple[str, ...] = (), exclusive: bool = True) -> None:
        from qdash.repository import MongoExecutionLockRepository

        assert MongoExecutionLockRepository().try_lock(
            project_id="test_project",
            execution_id="running-elsewhere",
            chip_id=chip_id,
            resources=resources,
            exclusive=exclusive,
        )

    @staticmethod
    def _recorded() -> tuple[int, int, int]:
        from qdash.dbmodel.calibration.calibration_session import CalibrationSessionDocument
        from qdash.dbmodel.calibration.run import RunDocument
        from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument

        return (
            CalibrationSessionDocument.find_all().count(),
            RunDocument.find_all().count(),
            ExecutionHistoryDocument.find_all().count(),
        )

    @pytest.mark.parametrize("options", [{}, {"idempotency_key": "tool-call-busy"}])
    def test_a_claimed_chip_refuses_the_flow_before_it_is_recorded(
        self, test_client, auth_headers, sample_flow, options
    ):
        # Another execution holds only one MUX; a saved flow needs the whole chip.
        self._hold("test_chip", ("mux:0",), exclusive=False)
        create_flow_run = AsyncMock(return_value="never")
        with patch(self.CREATE, new=create_flow_run):
            response = test_client.post(
                "/flows/test_flow/execute",
                headers=auth_headers,
                json={"parameters": {}, **options},
            )

        assert response.status_code == 409
        assert "overlapping hardware resources" in response.json()["detail"]
        create_flow_run.assert_not_awaited()
        assert self._recorded() == (0, 0, 0)

    def test_a_claim_on_another_chip_does_not_refuse_the_flow(
        self, test_client, auth_headers, sample_flow
    ):
        self._hold("other_chip")
        create_flow_run = AsyncMock(return_value="flow-run-free")
        with patch(self.CREATE, new=create_flow_run):
            response = test_client.post(
                "/flows/test_flow/execute",
                headers=auth_headers,
                json={"parameters": {}, "idempotency_key": "tool-call-free"},
            )

        assert response.status_code == 200, response.text
        create_flow_run.assert_awaited_once()
        assert self._recorded() == (1, 1, 1)


class TestFlowTemplates:
    """Tests for flow template endpoints."""

    def test_every_shipped_template_declares_a_backend(
        self, test_client, test_project, auth_headers
    ):
        """Each entry in templates.json names the backend it runs on."""
        response = test_client.get("/flows/templates", headers=auth_headers)

        assert response.status_code == 200
        templates = response.json()
        assert templates
        assert {template["backend"] for template in templates} == {"qubex", "qubex_emulator"}

    def test_list_templates_filters_by_backend(self, test_client, test_project, auth_headers):
        """The backend query keeps emulator templates out of a qubex deployment and vice versa."""
        fake = test_client.get(
            "/flows/templates", params={"backend": "qubex_emulator"}, headers=auth_headers
        )
        qubex = test_client.get(
            "/flows/templates", params={"backend": "qubex"}, headers=auth_headers
        )

        assert fake.status_code == 200
        assert [template["id"] for template in fake.json()] == ["qubex_emulator_calibration"]
        assert qubex.status_code == 200
        qubex_ids = [template["id"] for template in qubex.json()]
        assert "simple" in qubex_ids
        assert "qubex_emulator_calibration" not in qubex_ids

    def test_get_template_returns_its_plugin_backend(self, test_client, test_project, auth_headers):
        """A plugin template names the plugin's backend, so the editor can target its pool."""
        emulator = test_client.get(
            "/flows/templates/qubex_emulator_calibration", headers=auth_headers
        )
        qubex = test_client.get("/flows/templates/simple", headers=auth_headers)

        assert emulator.status_code == 200
        assert emulator.json()["backend"] == "qubex_emulator"
        assert qubex.status_code == 200
        assert qubex.json()["backend"] == "qubex"

    def test_get_full_calibration_template_includes_configure_all(
        self, test_client, test_project, auth_headers
    ):
        """Test that the full calibration template starts with ConfigureAll."""
        response = test_client.get("/flows/templates/full_calibration", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == "full_calibration"
        assert "ConfigureAll -> 1Q Check" in data["description"]
        assert "ConfigureAll()," in data["code"]

    def test_get_fast_full_calibration_template_includes_shortened_tasks(
        self, test_client, test_project, auth_headers
    ):
        """Test that the fast full calibration template is registered and loadable."""
        response = test_client.get("/flows/templates/fast_full_calibration", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == "fast_full_calibration"
        assert "Shortened full calibration" in data["description"]
        assert "Filter -> ConfigureAll -> 1Q fine-tune" in data["description"]
        assert 'ConfigureAll(step_id="configure_all_before_fine_tune")' in data["code"]
        fine_tune_tasks_block = data["code"].split("FAST_1Q_FINE_TUNE_TASKS", 1)[1].split("]", 1)[0]
        assert "CheckT1Average" not in fine_tune_tasks_block


class _RecordingDeploymentClient(PrefectDeploymentClient):
    """Deployment client stub that records registrations instead of calling Prefect."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[dict[str, str | None]] = []

    @override
    async def register(
        self,
        *,
        project_id: str,
        flow_name: str,
        code: str,
        flow_function_name: str,
        deployment_name: str,
        old_deployment_id: str | None = None,
        work_pool_name: str | None = None,
    ) -> str:
        """Record the registration."""
        self.calls.append(
            {
                "project_id": project_id,
                "flow_name": flow_name,
                "flow_function_name": flow_function_name,
                "deployment_name": deployment_name,
                "old_deployment_id": old_deployment_id,
                "work_pool_name": work_pool_name,
            }
        )
        return f"deployment-{len(self.calls)}"


@pytest.fixture
def flow_service_on_tmp(tmp_path, monkeypatch):
    """Route /flows saves to a real flow service with a temporary save lock directory."""
    from qdash.api.dependencies import get_flow_repository, get_flow_service
    from qdash.api.main import app
    from qdash.api.services.flow.save_lock import FlowSaveLock
    from qdash.api.services.flow.service import FlowService

    deployment = _RecordingDeploymentClient()
    previous_overrides = app.dependency_overrides.copy()
    app.dependency_overrides[get_flow_service] = lambda: FlowService(
        flow_repository=get_flow_repository(),
        save_lock=FlowSaveLock(tmp_path / "locks"),
        deployment_client=deployment,
    )
    try:
        yield SimpleNamespace(deployment=deployment)
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)


FLOW_SOURCE = "from prefect import flow\n\n\n@flow\ndef first_calibration():\n    pass\n"


class TestFlowCreateOnly:
    """Tests for create-only saves used when a new flow is created."""

    def _request(self, **overrides):
        body = {
            "name": "first_calibration",
            "code": FLOW_SOURCE,
            "chip_id": "chip-1",
            "create_only": True,
        }
        body.update(overrides)
        return body

    def test_second_create_only_save_returns_409_and_keeps_the_flow(
        self, test_client, test_project, auth_headers, flow_service_on_tmp
    ):
        """Repeating a create-only save conflicts and leaves the first flow untouched."""
        first = test_client.post("/flows", json=self._request(), headers=auth_headers)
        assert first.status_code == 200
        stored = MongoFlowRepository().find_by_project_and_name("test_project", "first_calibration")
        assert stored is not None
        assert stored.code == FLOW_SOURCE
        assert stored.file_path == "test_project/first_calibration.py"
        assert flow_service_on_tmp.deployment.calls[0]["project_id"] == "test_project"
        assert flow_service_on_tmp.deployment.calls[0]["flow_name"] == "first_calibration"

        second = test_client.post(
            "/flows",
            json=self._request(code=FLOW_SOURCE + "# overwrite\n", chip_id="chip-2"),
            headers=auth_headers,
        )

        assert second.status_code == 409
        assert second.json() == {
            "detail": "Flow 'first_calibration' already exists. Choose another name."
        }
        after = MongoFlowRepository().find_by_project_and_name("test_project", "first_calibration")
        assert after is not None
        assert after.chip_id == "chip-1"
        assert after.deployment_id == stored.deployment_id
        assert after.code == FLOW_SOURCE
        assert len(flow_service_on_tmp.deployment.calls) == 1

    def test_save_without_create_only_overwrites_as_before(
        self, test_client, test_project, auth_headers, flow_service_on_tmp
    ):
        """The flow editor's save keeps overwriting an existing flow."""
        assert (
            test_client.post("/flows", json=self._request(), headers=auth_headers).status_code
            == 200
        )
        legacy = self._request(code=FLOW_SOURCE + "# edited\n", chip_id="chip-2")
        del legacy["create_only"]

        response = test_client.post("/flows", json=legacy, headers=auth_headers)

        assert response.status_code == 200
        after = MongoFlowRepository().find_by_project_and_name("test_project", "first_calibration")
        assert after is not None
        assert after.chip_id == "chip-2"
        assert after.code.endswith("# edited\n")


UNFORMATTED_FLOW = "from prefect import flow\n@flow\ndef first_calibration( ):\n  pass\n"


class TestFlowFormat:
    """Formatting flow source formats data only; saves store the formatted source."""

    def test_format_returns_the_formatted_source_and_saves_nothing(
        self, test_client, test_project, auth_headers, flow_service_on_tmp
    ):
        response = test_client.post(
            "/flows/format", json={"source": UNFORMATTED_FLOW}, headers=auth_headers
        )

        assert response.status_code == 200
        assert response.json() == {"status": "formatted", "source": FLOW_SOURCE, "diagnostic": None}
        assert (
            MongoFlowRepository().find_by_project_and_name("test_project", "first_calibration")
            is None
        )
        assert flow_service_on_tmp.deployment.calls == []

    def test_format_reports_a_syntax_error_with_the_input(
        self, test_client, test_project, auth_headers
    ):
        source = "from prefect import flow\n\ndef broken(:\n"

        response = test_client.post("/flows/format", json={"source": source}, headers=auth_headers)

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "syntax_error"
        assert body["source"] == source
        assert body["diagnostic"]["line"] == 3

    def test_format_reports_an_unavailable_formatter(
        self, test_client, test_project, auth_headers, monkeypatch
    ):
        from qdash.api.lib import python_format

        def unavailable(_source):
            raise python_format.FormatterUnavailableError("Formatting took longer than 10 s")

        monkeypatch.setattr(
            "qdash.api.services.source_format_service.format_python_source", unavailable
        )

        response = test_client.post(
            "/flows/format", json={"source": "x = 1\n"}, headers=auth_headers
        )

        assert response.status_code == 503
        assert "longer than" in response.json()["detail"]

    def test_format_requires_an_editor(self, test_client, test_project):
        payload = {"source": "x = 1\n"}

        assert test_client.post("/flows/format", json=payload).status_code == 401
        assert (
            test_client.post("/flows/format", json=payload, headers=_viewer_headers()).status_code
            == 403
        )

    def test_save_validates_stores_and_returns_the_formatted_source(
        self, test_client, test_project, auth_headers, flow_service_on_tmp
    ):
        body = {"name": "first_calibration", "code": UNFORMATTED_FLOW, "chip_id": "chip-1"}

        response = test_client.post("/flows", json=body, headers=auth_headers)

        assert response.status_code == 200
        assert response.json()["code"] == FLOW_SOURCE
        stored = MongoFlowRepository().find_by_project_and_name("test_project", "first_calibration")
        assert stored is not None
        assert stored.code == FLOW_SOURCE

    def test_save_still_rejects_a_syntax_error(
        self, test_client, test_project, auth_headers, flow_service_on_tmp
    ):
        body = {"name": "first_calibration", "code": "def broken(:\n", "chip_id": "chip-1"}

        response = test_client.post("/flows", json=body, headers=auth_headers)

        assert response.status_code == 400
        assert "syntax error" in response.json()["detail"]
        assert flow_service_on_tmp.deployment.calls == []


MANUAL_FLOW = """
from qdash.calibration import OneQubit, QubitTargets, TaskCall
from qdash.workflow import CalibrationSession, resolve_calib_context


def run_manual(username, chip_id):
    session = CalibrationSession.from_context(resolve_calib_context(username, chip_id))
    return session.run(
        QubitTargets(["0", "8"]),
        steps=[
            OneQubit(
                execution_mode="manual",
                rounds=[["0", "8"]],
                tasks=[TaskCall(name="CheckRabi")],
            )
        ],
    )
"""


@pytest.fixture
def manual_flow(test_project):
    """A saved flow with manual rounds, its stored source and its chip."""
    from qdash.dbmodel.hardware.chip import ChipDocument

    ChipDocument(
        chip_id="test_chip",
        username="test_user",
        project_id="test_project",
        size=64,
        system_info=SystemInfoModel(),
    ).insert()
    flow = FlowDocument(
        project_id="test_project",
        name="manual_flow",
        username="test_user",
        chip_id="test_chip",
        flow_function_name="run_manual",
        file_path="test_project/manual_flow.py",
        code=MANUAL_FLOW,
        deployment_id="manual-deployment",
    )
    flow.insert()
    return flow


def _viewer_headers() -> dict[str, str]:
    user = UserDocument(
        username="viewer_user",
        hashed_password="hashed",
        access_token="viewer_token",
        default_project_id="test_project",
        system_info=SystemInfoModel(),
    )
    user.insert()
    ProjectMembershipDocument(
        project_id="test_project",
        user_id=user.user_id,
        username="viewer_user",
        role=ProjectRole.VIEWER,
        status="active",
        invited_by_user_id=user.user_id,
        invited_by="test_user",
    ).insert()
    return {"Authorization": "Bearer viewer_token", "X-Project-Id": "test_project"}


class TestFlowExecutionPlan:
    """GET /flows/{name}/execution-plan is a read-only, project-scoped preview."""

    def test_a_viewer_reads_the_plan_without_changing_the_flow(self, test_client, manual_flow):
        before = MongoFlowRepository().find_by_project_and_name("test_project", "manual_flow")
        response = test_client.get("/flows/manual_flow/execution-plan", headers=_viewer_headers())

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["chip_id"] == "test_chip"
        assert body["runs"][0]["steps"][0]["rounds"] == [{"number": 1, "targets": ["0", "8"]}]
        assert body["target_override_allowed"] is False
        after = MongoFlowRepository().find_by_project_and_name("test_project", "manual_flow")
        assert after is not None and before is not None
        assert after.updated_at == before.updated_at

    def test_the_plan_requires_authentication(self, test_client, manual_flow):
        assert test_client.get("/flows/manual_flow/execution-plan").status_code == 401

    def test_other_projects_and_chips_are_not_visible(self, test_client, manual_flow, auth_headers):
        other = test_client.get(
            "/flows/manual_flow/execution-plan",
            headers={**auth_headers, "X-Project-Id": "other_project"},
        )
        assert other.status_code in {403, 404}
        chip = test_client.get(
            "/flows/manual_flow/execution-plan",
            headers=auth_headers,
            params={"chip_id": "unknown_chip"},
        )
        assert chip.status_code == 404


class TestFlowSourceFailures:
    """Unexpected flow storage failures return a safe message and the ID of the logged cause."""

    def _save(self, test_client, auth_headers):
        body = {"name": "first_calibration", "code": FLOW_SOURCE, "chip_id": "chip-1"}
        return test_client.post("/flows", json=body, headers=auth_headers)

    def test_a_flow_without_stored_source_answers_404(
        self, test_client, test_project, auth_headers
    ):
        """A flow whose source was never imported is reported as not found, with guidance."""
        FlowDocument(
            project_id="test_project",
            name="first_calibration",
            username="test_user",
            chip_id="chip-1",
            flow_function_name="first_calibration",
            file_path="/app/qdash/workflow/user_flows/test_project/first_calibration.py",
        ).insert()

        response = test_client.get("/flows/first_calibration", headers=auth_headers)

        assert response.status_code == 404
        assert "has no stored source" in response.json()["detail"]
        assert "/app/qdash" not in response.json()["detail"]

    def test_metadata_write_failure_returns_code_message_and_logged_error_id(
        self, test_client, test_project, auth_headers, flow_service_on_tmp, monkeypatch, caplog
    ):
        """A flow document that cannot be written answers 500 without the database error."""
        from qdash.repository import MongoFlowRepository

        def refuse(*_args, **_kwargs):
            raise RuntimeError("mongo at mongodb://internal:27017 is down")

        monkeypatch.setattr(MongoFlowRepository, "create_flow", refuse)

        with caplog.at_level(logging.ERROR, logger=ERRORS_LOGGER):
            response = self._save(test_client, auth_headers)

        assert_operation_failure(
            response,
            caplog,
            code="flow_metadata_save_failed",
            message="Failed to save the metadata of flow 'first_calibration'",
            cause=RuntimeError,
            hidden=("mongodb://internal", "is down"),
        )
        assert (
            MongoFlowRepository().find_by_project_and_name("test_project", "first_calibration")
            is None
        )

    def test_expected_errors_and_success_keep_their_payloads(
        self, test_client, test_project, auth_headers, flow_service_on_tmp
    ):
        """Not-found and success responses are unchanged by the structured 500s."""
        missing = test_client.get("/flows/unknown_flow", headers=auth_headers)
        assert missing.status_code == 404
        assert missing.json() == {"detail": "Flow 'unknown_flow' not found"}

        saved = self._save(test_client, auth_headers)
        assert saved.status_code == 200
        assert set(saved.json()) == {"name", "file_path", "message", "code"}
        assert saved.json()["message"] == "Flow 'first_calibration' created successfully"

        fetched = test_client.get("/flows/first_calibration", headers=auth_headers)
        assert fetched.status_code == 200
        assert fetched.json()["code"] == FLOW_SOURCE

    def test_registration_failure_returns_code_and_logged_error_id(
        self, test_client, test_project, auth_headers, flow_service_on_tmp, monkeypatch, caplog
    ):
        """A deployment the worker refuses answers 500 without the upstream response."""
        upstream = "500: worker at http://prefect-internal:4200 is down"

        async def refuse(**_kwargs):
            raise DeploymentRegistrationError(upstream)

        monkeypatch.setattr(flow_service_on_tmp.deployment, "register", refuse)

        with caplog.at_level(logging.ERROR, logger=ERRORS_LOGGER):
            response = self._save(test_client, auth_headers)

        assert_operation_failure(
            response,
            caplog,
            code="flow_deployment_register_failed",
            message="Failed to register the deployment of flow 'first_calibration'",
            cause=DeploymentRegistrationError,
            hidden=("prefect-internal", "is down"),
        )
        assert (
            MongoFlowRepository().find_by_project_and_name("test_project", "first_calibration")
            is None
        )

    def test_registration_failure_logs_one_traceback(
        self, test_client, test_project, auth_headers, tmp_path, caplog
    ):
        """The real deployment client leaves logging the refused registration to the handler."""
        import httpx

        from qdash.api.dependencies import get_flow_repository, get_flow_service
        from qdash.api.main import app
        from qdash.api.services.flow.save_lock import FlowSaveLock
        from qdash.api.services.flow.service import FlowService

        request = httpx.Request("POST", "http://prefect-server/api/deployments/")
        refused = httpx.HTTPStatusError(
            "refused",
            request=request,
            response=httpx.Response(
                500, text="worker at http://prefect-internal:4200 is down", request=request
            ),
        )
        prefect = SimpleNamespace(
            read_work_pool=AsyncMock(),
            create_flow_from_name=AsyncMock(return_value=uuid.uuid4()),
            create_deployment=AsyncMock(side_effect=refused),
        )
        client = PrefectDeploymentClient(lambda: _PrefectClientCtx(prefect))
        previous = app.dependency_overrides.copy()
        app.dependency_overrides[get_flow_service] = lambda: FlowService(
            flow_repository=get_flow_repository(),
            save_lock=FlowSaveLock(tmp_path / "locks"),
            deployment_client=client,
        )
        try:
            with caplog.at_level(logging.DEBUG):
                response = self._save(test_client, auth_headers)
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(previous)

        assert response.status_code == 500
        assert response.json()["code"] == "flow_deployment_register_failed"
        assert "prefect-internal" not in response.text
        tracebacks = [record for record in caplog.records if record.exc_info is not None]
        assert len(tracebacks) == 1
        [record] = tracebacks
        assert record.name == ERRORS_LOGGER
        assert getattr(record, "error_id", None) == response.json()["error_id"]
        assert isinstance(record.exc_info, tuple)
        error = record.exc_info[1]
        assert error is not None
        assert isinstance(error.__cause__, DeploymentRegistrationError)

    def test_catalog_expected_errors_keep_their_payloads(
        self, test_client, test_project, auth_headers, flow_service_on_tmp
    ):
        """Refused helper and template requests keep their status and detail."""
        not_python = test_client.get("/flows/helpers/readme.md", headers=auth_headers)
        assert not_python.status_code == 400
        assert not_python.json() == {"detail": "Only Python files are allowed"}

        missing = test_client.get("/flows/helpers/missing_helper.py", headers=auth_headers)
        assert missing.status_code == 404
        assert missing.json() == {"detail": "File not found: missing_helper.py"}

        unknown = test_client.get("/flows/templates/no_such_template", headers=auth_headers)
        assert unknown.status_code == 404


PAUSE_SCHEDULES = "qdash.api.adapters.prefect.gateway.PrefectGateway.pause_deployment_schedules"


class TestFlowArchive:
    """Tests for PATCH /flows/{name}/archive and the archive filter of GET /flows."""

    def _archive(self, test_client, headers, archived: bool = True, name: str = "test_flow"):
        return test_client.patch(
            f"/flows/{name}/archive", headers=headers, json={"archived": archived}
        )

    def test_archive_hides_the_flow_and_pauses_its_schedules(
        self, test_client, test_project, auth_headers, sample_flow
    ):
        with patch(PAUSE_SCHEDULES, new=AsyncMock(return_value=2)) as pause:
            response = self._archive(test_client, auth_headers)

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["is_archived"] is True
        assert body["archived_at"] is not None
        assert body["paused_schedules"] == 2
        pause.assert_awaited_once_with("test-deployment-id")

        assert test_client.get("/flows", headers=auth_headers).json()["flows"] == []
        listed = test_client.get(
            "/flows", headers=auth_headers, params={"include_archived": True}
        ).json()["flows"]
        assert [(flow["name"], flow["is_archived"]) for flow in listed] == [("test_flow", True)]

    def test_restore_returns_the_flow_to_the_default_list(
        self, test_client, test_project, auth_headers, sample_flow
    ):
        with patch(PAUSE_SCHEDULES, new=AsyncMock(return_value=0)):
            self._archive(test_client, auth_headers)
        response = self._archive(test_client, auth_headers, archived=False)

        assert response.status_code == 200, response.text
        assert response.json()["is_archived"] is False
        assert response.json()["archived_at"] is None
        listed = test_client.get("/flows", headers=auth_headers).json()["flows"]
        assert [flow["name"] for flow in listed] == ["test_flow"]
        assert listed[0]["is_archived"] is False

    def test_archive_twice_keeps_the_first_timestamp_and_pauses_again(
        self, test_client, test_project, auth_headers, sample_flow
    ):
        with patch(PAUSE_SCHEDULES, new=AsyncMock(return_value=0)) as pause:
            first = self._archive(test_client, auth_headers).json()
            second = self._archive(test_client, auth_headers)

        assert second.status_code == 200
        assert second.json()["archived_at"] == first["archived_at"]
        assert pause.await_count == 2

    def test_archive_fails_and_keeps_the_flow_active_when_pausing_fails(
        self, test_client, test_project, auth_headers, sample_flow
    ):
        failure = AsyncMock(side_effect=SchedulePauseError("test-deployment-id"))
        with patch(PAUSE_SCHEDULES, new=failure):
            response = self._archive(test_client, auth_headers)

        assert response.status_code == 503
        stored = MongoFlowRepository().find_by_project_and_name("test_project", "test_flow")
        assert stored is not None
        assert stored.is_archived is False
        assert stored.archived_at is None

    def test_archived_flow_is_read_only(self, test_client, test_project, auth_headers, sample_flow):
        with patch(PAUSE_SCHEDULES, new=AsyncMock(return_value=0)):
            self._archive(test_client, auth_headers)

        moved = test_client.patch(
            "/flows/test_flow/folder", headers=auth_headers, json={"folder": "weekly"}
        )
        executed = test_client.post(
            "/flows/test_flow/execute", headers=auth_headers, json={"parameters": {}}
        )
        scheduled = test_client.post(
            "/flows/test_flow/schedule", headers=auth_headers, json={"cron": "0 2 * * *"}
        )

        assert moved.status_code == 400
        assert executed.status_code == 400
        assert scheduled.status_code == 400
        assert "archived" in executed.json()["detail"]

    def test_archive_not_found(self, test_client, test_project, auth_headers):
        assert self._archive(test_client, auth_headers, name="missing").status_code == 404

    def test_archive_requires_an_editor(self, test_client, test_project, sample_flow):
        response = self._archive(test_client, _viewer_headers())

        assert response.status_code == 403
        stored = MongoFlowRepository().find_by_project_and_name("test_project", "test_flow")
        assert stored is not None
        assert stored.is_archived is False

    def test_flows_stored_without_the_field_are_active(
        self, test_client, test_project, auth_headers
    ):
        FlowDocument.get_collection().insert_one(
            {
                "project_id": "test_project",
                "name": "legacy_flow",
                "username": "test_user",
                "chip_id": "chip",
                "flow_function_name": "legacy_flow",
                "file_path": "/app/flows/legacy_flow.py",
            }
        )

        listed = test_client.get("/flows", headers=auth_headers).json()["flows"]

        assert [(flow["name"], flow["is_archived"]) for flow in listed] == [("legacy_flow", False)]


SCHEDULE_GET_CLIENT = "qdash.api.adapters.prefect.schedules.get_client"


class _PrefectClientCtx:
    """Async-context-manager stand-in for the Prefect ``get_client()``."""

    def __init__(self, client: object) -> None:
        self._client = client

    async def __aenter__(self) -> object:
        return self._client

    async def __aexit__(self, *_exc: object) -> bool:
        return False


class TestFlowScheduleErrors:
    """Schedule endpoints answer expected failures with their detail and hide unexpected ones."""

    def test_schedule_unknown_flow_is_not_found(self, test_client, test_project, auth_headers):
        response = test_client.post(
            "/flows/missing/schedule", headers=auth_headers, json={"cron": "0 2 * * *"}
        )

        assert response.status_code == 404
        assert response.json() == {"detail": "Flow 'missing' not found"}

    def test_schedule_without_cron_or_time_is_rejected(
        self, test_client, test_project, auth_headers, sample_flow
    ):
        response = test_client.post("/flows/test_flow/schedule", headers=auth_headers, json={})

        assert response.status_code == 400
        assert response.json() == {"detail": "Either 'cron' or 'scheduled_time' must be provided"}

    def test_schedule_passes_on_a_prefect_conflict(
        self, test_client, test_project, auth_headers, sample_flow
    ):
        sample_flow.deployment_id = str(uuid.uuid4())
        sample_flow.save()
        request = httpx.Request("POST", "http://prefect-server/api/deployments/schedules")
        upstream = httpx.Response(409, json={"detail": "Duplicate schedule"}, request=request)
        conflict = httpx.HTTPStatusError("conflict", request=request, response=upstream)
        client = SimpleNamespace(
            read_deployment=AsyncMock(),
            read_deployment_schedules=AsyncMock(return_value=[]),
            create_deployment_schedules=AsyncMock(side_effect=conflict),
        )

        with patch(SCHEDULE_GET_CLIENT, new=lambda: _PrefectClientCtx(client)):
            response = test_client.post(
                "/flows/test_flow/schedule", headers=auth_headers, json={"cron": "0 2 * * *"}
            )

        assert response.status_code == 409
        assert response.json() == {"detail": "Failed to set cron schedule: Duplicate schedule"}

    def test_list_schedules_of_unknown_flow_is_not_found(
        self, test_client, test_project, auth_headers
    ):
        response = test_client.get("/flows/missing/schedules", headers=auth_headers)

        assert response.status_code == 404
        assert response.json() == {"detail": "Flow 'missing' not found"}

    def test_delete_malformed_schedule_id_is_rejected(
        self, test_client, test_project, auth_headers
    ):
        with patch(SCHEDULE_GET_CLIENT, new=lambda: _PrefectClientCtx(SimpleNamespace())):
            response = test_client.delete("/flows/schedules/not-a-uuid", headers=auth_headers)

        assert response.status_code == 400
        assert response.json() == {"detail": "Invalid schedule_id format"}

    def test_update_unknown_schedule_is_not_found(self, test_client, test_project, auth_headers):
        client = SimpleNamespace(read_deployment_schedules=AsyncMock(return_value=[]))

        with patch(SCHEDULE_GET_CLIENT, new=lambda: _PrefectClientCtx(client)):
            response = test_client.patch(
                f"/flows/schedules/{uuid.uuid4()}", headers=auth_headers, json={"active": False}
            )

        assert response.status_code == 404
        assert response.json() == {"detail": "Schedule not found"}

    def test_update_failure_returns_code_message_and_logged_error_id(
        self, test_client, test_project, auth_headers, caplog
    ):
        deployment_id = uuid.uuid4()
        schedule_id = uuid.uuid4()
        FlowDocument(
            project_id="test_project",
            name="scheduled_flow",
            username="test_user",
            chip_id="test_chip",
            flow_function_name="scheduled_flow",
            file_path="/app/flows/test_user/scheduled_flow.py",
            deployment_id=str(deployment_id),
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        ).insert()
        schedule = SimpleNamespace(
            id=schedule_id,
            schedule=SimpleNamespace(cron="0 2 * * *", timezone="UTC"),
            active=True,
            created=None,
        )
        client = SimpleNamespace(
            read_deployment_schedules=AsyncMock(return_value=[schedule]),
            update_deployment_schedule=AsyncMock(
                side_effect=RuntimeError("prefect unreachable at /srv/secret")
            ),
        )

        with (
            patch(SCHEDULE_GET_CLIENT, new=lambda: _PrefectClientCtx(client)),
            caplog.at_level(logging.ERROR, logger=ERRORS_LOGGER),
        ):
            response = test_client.patch(
                f"/flows/schedules/{schedule_id}", headers=auth_headers, json={"active": False}
            )

        assert_operation_failure(
            response,
            caplog,
            code="schedule_update_failed",
            message="Failed to update schedule",
            cause=RuntimeError,
            hidden=("/srv/secret", "unreachable"),
        )
