"""Tests for backend router endpoints."""

from types import SimpleNamespace

import pytest

from qdash.common.config.plugins import BackendDefinition, PluginsConfig
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.hardware.backend import BackendDocument
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.plugin_sdk import BackendManifest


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
def deployment_backends(monkeypatch):
    """Configure ``lab`` in plugins.yaml and provide ``qubex`` from a plugin; ``qubex`` is default."""
    from qdash.api.services import backend_service as backend_service_module

    config = PluginsConfig(
        default_backend="qubex",
        backends={"lab": BackendDefinition(description="Lab hardware", work_pool="lab-pool")},
    )
    monkeypatch.setattr(backend_service_module, "load_plugins_config", lambda: config)
    monkeypatch.setattr(backend_service_module, "get_available_backends", lambda: ["lab", "qubex"])
    monkeypatch.setattr(backend_service_module, "get_default_backend", lambda: "qubex")
    monkeypatch.setattr(
        backend_service_module,
        "iter_backend_specs",
        lambda: ((None, SimpleNamespace(name="qubex")),),
    )
    monkeypatch.setattr(
        backend_service_module,
        "get_backend_work_pool",
        lambda name=None: "lab-pool" if name == "lab" else "user-flows-pool",
    )
    monkeypatch.setattr(
        backend_service_module,
        "get_backend_manifest",
        lambda name: BackendManifest(name=name, label="Qubex" if name == "qubex" else ""),
    )


class TestBackendRouter:
    """Tests for backend-related API endpoints."""

    def test_list_backends_without_records_lists_the_deployment_backends(
        self, test_client, test_project, auth_headers, deployment_backends
    ):
        """An empty database still lists the configured and plugin backends."""
        response = test_client.get("/backends", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        assert data["default_backend"] == "qubex"
        assert data["backends"] == [
            {
                "name": "lab",
                "username": "",
                "display_name": "lab",
                "description": "Lab hardware",
                "source": "configured",
                "work_pool": "lab-pool",
                "is_default": False,
            },
            {
                "name": "qubex",
                "username": "",
                "display_name": "Qubex",
                "description": "",
                "source": "plugin",
                "work_pool": "user-flows-pool",
                "is_default": True,
            },
        ]

    def test_list_backends_merges_project_records(
        self, test_client, test_project, auth_headers, deployment_backends
    ):
        """A project record of a deployment backend adds its creator instead of a duplicate."""
        backend = BackendDocument(
            name="qubex",
            username="test_user",
            project_id="test_project",
            system_info=SystemInfoModel(),
        )
        backend.insert()

        response = test_client.get("/backends", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert [b["name"] for b in data["backends"]] == ["lab", "qubex"]
        assert data["backends"][1]["username"] == "test_user"
        assert data["backends"][1]["source"] == "plugin"

    def test_list_backends_filters_by_project(
        self, test_client, test_project, auth_headers, deployment_backends
    ):
        """Database-only backends come from the current project only."""
        backend1 = BackendDocument(
            name="backend_project1",
            username="test_user",
            project_id="test_project",
            system_info=SystemInfoModel(),
        )
        backend1.insert()

        backend2 = BackendDocument(
            name="backend_project2",
            username="test_user",
            project_id="other_project",
            system_info=SystemInfoModel(),
        )
        backend2.insert()

        response = test_client.get("/backends", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        database_only = [b for b in data["backends"] if b["source"] == "database"]
        assert database_only == [
            {
                "name": "backend_project1",
                "username": "test_user",
                "display_name": "backend_project1",
                "description": "",
                "source": "database",
                "work_pool": "user-flows-pool",
                "is_default": False,
            }
        ]

    def test_list_backends_lists_the_installed_plugin_backends(
        self, test_client, test_project, auth_headers
    ):
        """The workspace's Qubex plugins are listed without any database record."""
        response = test_client.get("/backends", headers=auth_headers)

        assert response.status_code == 200
        by_name = {b["name"]: b for b in response.json()["backends"]}
        assert by_name["qubex"]["source"] in {"plugin", "configured"}
        assert by_name["qubex_emulator"]["username"] == ""

    def test_list_backends_requires_authentication(self, test_client, test_project):
        """Test that listing backends without auth returns 401."""
        response = test_client.get("/backends")

        assert response.status_code == 401

    def test_list_backends_invalid_token(self, test_client, test_project):
        """Test that listing backends with invalid token returns 401."""
        headers = {
            "Authorization": "Bearer invalid_token",
            "X-Project-Id": "test_project",
        }
        response = test_client.get("/backends", headers=headers)

        assert response.status_code == 401
