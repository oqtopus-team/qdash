"""Tests for admin API endpoints."""

import pytest

import qdash.common.plugins as plugins_module
from qdash.common.config.metrics import clear_metrics_config_cache, load_metrics_config
from qdash.common.config.topology import clear_topology_cache, list_topologies
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.user import SystemRole
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, BackendManifest, BackendSpec, PluginSpec

pytestmark = pytest.mark.usefixtures("reset_topology_config_caches")


class TestAdminUsersEndpoints:
    """Tests for admin user management endpoints."""

    @pytest.fixture
    def admin_user(self, init_db):
        """Create admin user."""
        user = UserDocument(
            username="admin",
            display_name="Admin User",
            hashed_password="hashed",
            access_token="admin-token",
            disabled=False,
            system_role=SystemRole.ADMIN,
            default_project_id="proj-admin",
            system_info=SystemInfoModel(),
        )
        user.insert()
        return user

    @pytest.fixture
    def regular_user(self, init_db):
        """Create regular user."""
        user = UserDocument(
            username="regularuser",
            display_name="Regular User",
            organization="Example Lab",
            avatar_key="planet",
            hashed_password="hashed",
            access_token="regular-token",
            disabled=False,
            system_role=SystemRole.USER,
            default_project_id=None,
            system_info=SystemInfoModel(),
        )
        user.insert()
        return user

    @pytest.fixture
    def admin_headers(self):
        """Admin authentication headers."""
        return {"Authorization": "Bearer admin-token"}

    @pytest.fixture
    def user_headers(self):
        """Regular user authentication headers."""
        return {"Authorization": "Bearer regular-token"}

    def test_list_all_users_as_admin(self, test_client, admin_user, regular_user, admin_headers):
        """Admin can list all users."""
        response = test_client.get("/admin/users", headers=admin_headers)
        assert response.status_code == 200
        data = response.json()
        assert "users" in data
        assert "total" in data
        assert data["total"] >= 2
        regular = next(user for user in data["users"] if user["username"] == "regularuser")
        assert regular["organization"] == "Example Lab"
        assert regular["avatar_key"] == "planet"

    def test_list_all_users_requires_admin(
        self, test_client, admin_user, regular_user, user_headers
    ):
        """Regular users cannot list all users."""
        response = test_client.get("/admin/users", headers=user_headers)
        assert response.status_code == 403

    def test_list_all_users_requires_auth(self, test_client, admin_user):
        """Unauthenticated requests are rejected."""
        response = test_client.get("/admin/users")
        assert response.status_code == 401

    def test_admin_generates_temporary_password_for_user(
        self, test_client, admin_user, regular_user, admin_headers
    ):
        """Admin reset returns a one-time password and requires changing it."""
        response = test_client.post(
            "/auth/reset-password",
            headers=admin_headers,
            json={"username": regular_user.username},
        )

        assert response.status_code == 200
        temporary_password = response.json()["initial_password"]
        assert len(temporary_password) == 18

        login_response = test_client.post(
            "/auth/login",
            data={"username": regular_user.username, "password": temporary_password},
        )
        assert login_response.status_code == 200
        assert login_response.json()["must_change_password"] is True

    def test_password_reset_requires_admin(
        self, test_client, admin_user, regular_user, user_headers
    ):
        """Regular users cannot generate passwords for other users."""
        response = test_client.post(
            "/auth/reset-password",
            headers=user_headers,
            json={"username": admin_user.username},
        )

        assert response.status_code == 403

    def test_reload_config_caches_as_admin(self, test_client, admin_user, admin_headers):
        """Admin can reload cached configuration."""
        response = test_client.post("/admin/config/reload", headers=admin_headers)
        assert response.status_code == 200
        data = response.json()
        assert "cleared" in data
        assert "app/workflow.yaml" in data["cleared"]
        assert "domain/metrics.yaml" in data["cleared"]

    def test_reload_config_caches_says_plugins_yaml_needs_a_restart(
        self, test_client, admin_user, admin_headers
    ):
        """The plugin configuration is loaded once per process, so a reload cannot apply it."""
        response = test_client.post("/admin/config/reload", headers=admin_headers)

        assert response.status_code == 200
        data = response.json()
        assert "app/plugins.yaml" not in data["cleared"]
        assert data["restart_required"] == ["app/plugins.yaml"]
        assert "restart" in data["message"]
        assert "app/plugins.yaml" in data["message"]

    def test_reload_config_caches_rereads_plugin_topologies(
        self, test_client, admin_user, admin_headers, monkeypatch, tmp_path
    ):
        """A topology a plugin adds after the first read is served once caches reload."""
        lab_dir = tmp_path / "lab_topologies"
        lab_dir.mkdir()
        manifest = BackendManifest(name="reload_lab", topologies_dir_resolver=lambda: lab_dir)
        backend = BackendSpec(name="reload_lab", adapter="pkg:Backend", manifest=manifest)
        plugin = PluginSpec(
            id="reload-lab",
            name="Reload lab",
            version="0.1.0",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            backends=(backend,),
        )
        monkeypatch.setattr(plugins_module, "iter_backend_specs", lambda: ((plugin, backend),))
        try:
            clear_topology_cache()
            assert "reload-lab-2q" not in {item["id"] for item in list_topologies()}
            (lab_dir / "reload-lab-2q.yaml").write_text(
                "id: reload-lab-2q\nname: Reload lab\ngrid_size: 2\nnum_qubits: 2\n"
                "muxes: {}\nqubits: {0: {row: 0, col: 0}, 1: {row: 0, col: 1}}\n"
                "couplings: [[0, 1]]\n",
                encoding="utf-8",
            )
            assert "reload-lab-2q" not in {item["id"] for item in list_topologies()}

            response = test_client.post("/admin/config/reload", headers=admin_headers)

            assert response.status_code == 200
            assert "domain/topologies" in response.json()["cleared"]
            detail = test_client.get("/topology/reload-lab-2q", headers=admin_headers)
            assert detail.status_code == 200, detail.text
        finally:
            clear_topology_cache()

    def test_reload_config_caches_rereads_plugin_metrics(
        self, test_client, admin_user, admin_headers, monkeypatch, tmp_path
    ):
        """A metric a plugin adds after the first read is served once caches reload."""
        metrics_file = tmp_path / "reload_lab" / "metrics.yaml"
        metrics_file.parent.mkdir()
        manifest = BackendManifest(name="reload_lab", metrics_path_resolver=lambda: metrics_file)
        backend = BackendSpec(name="reload_lab", adapter="pkg:Backend", manifest=manifest)
        plugin = PluginSpec(
            id="reload-lab",
            name="Reload lab",
            version="0.1.0",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            backends=(backend,),
        )
        monkeypatch.setattr(plugins_module, "iter_backend_specs", lambda: ((plugin, backend),))
        try:
            clear_metrics_config_cache()
            assert "reload_drive_power" not in load_metrics_config().qubit_metrics
            metrics_file.write_text(
                "qubit_metrics:\n  reload_drive_power:\n    title: Drive power\n"
                "    unit: dBm\n    scale: 1\n    evaluation: {mode: none}\n",
                encoding="utf-8",
            )
            assert "reload_drive_power" not in load_metrics_config().qubit_metrics

            response = test_client.post("/admin/config/reload", headers=admin_headers)

            assert response.status_code == 200
            assert "domain/metrics.yaml" in response.json()["cleared"]
            config = test_client.get("/metrics/config", headers=admin_headers)
            assert config.status_code == 200, config.text
            assert config.json()["qubit_metrics"]["reload_drive_power"]["unit"] == "dBm"
        finally:
            clear_metrics_config_cache()

    def test_reload_config_caches_requires_admin(
        self, test_client, admin_user, regular_user, user_headers
    ):
        """Regular users cannot reload cached configuration."""
        response = test_client.post("/admin/config/reload", headers=user_headers)
        assert response.status_code == 403

    def test_reload_config_caches_requires_auth(self, test_client, admin_user):
        """Unauthenticated requests are rejected."""
        response = test_client.post("/admin/config/reload")
        assert response.status_code == 401

    def test_get_user_details(self, test_client, admin_user, regular_user, admin_headers):
        """Admin can get user details."""
        response = test_client.get("/admin/users/regularuser", headers=admin_headers)
        assert response.status_code == 200
        data = response.json()
        assert data["username"] == "regularuser"
        assert data["display_name"] == "Regular User"
        assert data["organization"] == "Example Lab"
        assert data["avatar_key"] == "planet"
        assert data["system_role"] == "user"

    def test_update_current_user_profile(self, test_client, admin_user, regular_user, user_headers):
        """Users can update their own display profile."""
        response = test_client.patch(
            "/auth/me",
            headers=user_headers,
            json={"display_name": "Visible Name", "avatar_key": "crystal"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["username"] == "regularuser"
        assert data["display_name"] == "Visible Name"
        assert data["avatar_key"] == "crystal"

        updated = UserDocument.find_one({"username": "regularuser"}).run()
        assert updated is not None
        assert updated.display_name == "Visible Name"
        assert updated.avatar_key == "crystal"

    def test_get_user_details_not_found(self, test_client, admin_user, admin_headers):
        """Returns 404 for non-existent user."""
        response = test_client.get("/admin/users/nonexistent", headers=admin_headers)
        assert response.status_code == 404

    def test_update_user_settings(self, test_client, admin_user, regular_user, admin_headers):
        """Admin can update user settings."""
        response = test_client.put(
            "/admin/users/regularuser",
            headers=admin_headers,
            json={"display_name": "Updated Name", "organization": "Updated Org"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["display_name"] == "Updated Name"
        assert data["organization"] == "Updated Org"

    def test_update_user_disable(self, test_client, admin_user, regular_user, admin_headers):
        """Admin can disable a user."""
        response = test_client.put(
            "/admin/users/regularuser",
            headers=admin_headers,
            json={"disabled": True},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["disabled"] is True

    def test_cannot_demote_last_admin(self, test_client, admin_user, admin_headers):
        """Cannot demote the last admin."""
        response = test_client.put(
            "/admin/users/admin",
            headers=admin_headers,
            json={"system_role": "user"},
        )
        assert response.status_code == 400
        assert "last admin" in response.json()["detail"].lower()

    def test_delete_user(self, test_client, admin_user, regular_user, admin_headers):
        """Admin can delete a user."""
        response = test_client.delete("/admin/users/regularuser", headers=admin_headers)
        assert response.status_code == 200

        # Verify user is deleted
        deleted_user = UserDocument.find_one({"username": "regularuser"}).run()
        assert deleted_user is None

    def test_delete_user_cascades_owned_projects_and_memberships(
        self, test_client, admin_user, regular_user, admin_headers
    ):
        """Deleting a user cleans up their projects and project memberships."""
        project = ProjectDocument(
            project_id="regular-project",
            name="Regular Project",
            owner_user_id=regular_user.user_id,
            owner_username=regular_user.username,
        )
        project.insert()
        ProjectMembershipDocument(
            project_id=project.project_id,
            user_id=regular_user.user_id,
            username=regular_user.username,
            role=ProjectRole.OWNER,
            status="active",
            invited_by_user_id=admin_user.user_id,
            invited_by=admin_user.username,
            system_info=SystemInfoModel(),
        ).insert()

        response = test_client.delete("/admin/users/regularuser", headers=admin_headers)
        assert response.status_code == 200

        assert UserDocument.find_one({"username": "regularuser"}).run() is None
        assert ProjectDocument.find_one({"project_id": project.project_id}).run() is None
        assert ProjectMembershipDocument.find_one({"project_id": project.project_id}).run() is None

    @pytest.mark.parametrize("meanwhile", ["deleted", "transferred_and_running"])
    def test_delete_user_skips_a_project_that_left_them_while_locked(
        self, test_client, admin_user, regular_user, admin_headers, monkeypatch, meanwhile
    ):
        """A project deleted or handed over after the listing does not refuse the deletion.

        Both leave the project's execution lock held: a deletion keeps it, and the new owner's
        run claims it. The user's deletion still succeeds and leaves that project alone.
        """
        from qdash.api.services.project_service import ProjectService
        from qdash.repository import MongoExecutionLockRepository
        from qdash.repository.project import MongoProjectRepository

        project = ProjectDocument(
            project_id="regular-project",
            name="Regular Project",
            owner_user_id=regular_user.user_id,
            owner_username=regular_user.username,
        )
        project.insert()
        heir = UserDocument(
            username="heir",
            hashed_password="hashed",
            access_token="heir-token",
            system_info=SystemInfoModel(),
        )
        heir.insert()
        for member, role in ((regular_user, ProjectRole.OWNER), (heir, ProjectRole.EDITOR)):
            ProjectMembershipDocument(
                project_id=project.project_id,
                user_id=member.user_id,
                username=member.username,
                role=role,
                status="active",
            ).insert()
        locks = MongoExecutionLockRepository()
        real_find = MongoProjectRepository.find

        def changed_after_listing(repo, query):
            owned = real_find(repo, query)
            if meanwhile == "deleted":
                ProjectService().delete_project(project.project_id)
            else:
                ProjectService().transfer_ownership(
                    project.project_id, "heir", admin_username="admin"
                )
                assert locks.try_lock(project.project_id, execution_id="exec-heir")
            return owned

        monkeypatch.setattr(MongoProjectRepository, "find", changed_after_listing)

        response = test_client.delete("/admin/users/regularuser", headers=admin_headers)

        assert response.status_code == 200
        assert UserDocument.find_one({"username": "regularuser"}).run() is None
        stored = ProjectDocument.find_one({"project_id": project.project_id}).run()
        if meanwhile == "deleted":
            assert stored is None
        else:
            assert stored is not None
            assert stored.owner_username == "heir"
            assert locks.list_owner_execution_ids(project.project_id) == ["exec-heir"]

    def test_delete_user_is_refused_while_their_project_runs(
        self, test_client, admin_user, regular_user, admin_headers
    ):
        """A project the user still owns with a running execution refuses the deletion."""
        from qdash.repository import MongoExecutionLockRepository

        ProjectDocument(
            project_id="regular-project",
            name="Regular Project",
            owner_user_id=regular_user.user_id,
            owner_username=regular_user.username,
        ).insert()
        assert MongoExecutionLockRepository().try_lock("regular-project", execution_id="exec-1")

        response = test_client.delete("/admin/users/regularuser", headers=admin_headers)

        assert response.status_code == 409
        assert UserDocument.find_one({"username": "regularuser"}).run() is not None
        assert ProjectDocument.find_one({"project_id": "regular-project"}).run() is not None

    def test_cannot_delete_self(self, test_client, admin_user, admin_headers):
        """Admin cannot delete themselves."""
        response = test_client.delete("/admin/users/admin", headers=admin_headers)
        assert response.status_code == 400
        assert "own account" in response.json()["detail"].lower()

    def test_cannot_delete_last_admin(self, test_client, admin_user, admin_headers):
        """Cannot delete the last admin."""
        response = test_client.delete("/admin/users/admin", headers=admin_headers)
        assert response.status_code == 400

    def test_bulk_import_users_returns_generated_passwords(
        self, test_client, admin_user, admin_headers
    ):
        """Admin can bulk import users and download generated passwords from response."""
        csv_content = (
            "username,display_name,organization,system_role\n"
            "bulkviewer,Bulk Viewer,Viewer Lab,user\n"
            "bulkadmin,Bulk Admin,Admin Lab,admin\n"
        )
        response = test_client.post(
            "/admin/users/bulk-import",
            headers=admin_headers,
            files={"file": ("users.csv", csv_content, "text/csv")},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["created"] == 2
        assert data["skipped"] == 0
        assert data["failed"] == 0
        assert data["total"] == 2

        first = data["results"][0]
        assert first["username"] == "bulkviewer"
        assert first["organization"] == "Viewer Lab"
        assert first["status"] == "created"
        assert first["initial_password"]
        assert "project_id" not in first

        login_response = test_client.post(
            "/auth/login",
            data={"username": "bulkviewer", "password": first["initial_password"]},
        )
        assert login_response.status_code == 200
        assert login_response.json()["must_change_password"] is True

        created_admin = UserDocument.find_one({"username": "bulkadmin"}).run()
        assert created_admin is not None
        assert created_admin.system_role == SystemRole.ADMIN
        assert created_admin.organization == "Admin Lab"

    def test_bulk_import_users_skips_existing_user_without_password(
        self, test_client, admin_user, regular_user, admin_headers
    ):
        """Existing users are skipped and do not return password information."""
        csv_content = "username,display_name\nregularuser,Regular Duplicate\n"
        response = test_client.post(
            "/admin/users/bulk-import",
            headers=admin_headers,
            files={"file": ("users.csv", csv_content, "text/csv")},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["created"] == 0
        assert data["skipped"] == 1
        assert data["results"][0]["status"] == "skipped"
        assert data["results"][0]["initial_password"] is None

    def test_bulk_import_users_rejects_invalid_username(
        self, test_client, admin_user, admin_headers
    ):
        """Bulk import rejects usernames outside the canonical format."""
        csv_content = "username,display_name\ntaka fumi,Invalid Username\n"
        response = test_client.post(
            "/admin/users/bulk-import",
            headers=admin_headers,
            files={"file": ("users.csv", csv_content, "text/csv")},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["created"] == 0
        assert data["failed"] == 1
        assert data["results"][0]["status"] == "failed"
        assert "lowercase letters" in data["results"][0]["message"]

    def test_bulk_import_users_rejects_project_columns(
        self, test_client, admin_user, admin_headers
    ):
        """Bulk import only creates accounts; project membership is managed separately."""
        csv_content = "username,display_name,project_id\nprojectuser,Project User,proj-001\n"
        response = test_client.post(
            "/admin/users/bulk-import",
            headers=admin_headers,
            files={"file": ("users.csv", csv_content, "text/csv")},
        )

        assert response.status_code == 400
        data = response.json()
        assert "Unsupported columns" in data["detail"]


class TestAdminProjectsEndpoints:
    """Tests for admin project management endpoints."""

    @pytest.fixture
    def admin_user(self, init_db):
        """Create admin user."""
        user = UserDocument(
            username="admin",
            display_name="Admin User",
            hashed_password="hashed",
            access_token="admin-token",
            disabled=False,
            system_role=SystemRole.ADMIN,
            default_project_id="proj-admin",
            system_info=SystemInfoModel(),
        )
        user.insert()
        return user

    @pytest.fixture
    def project_owner(self, init_db):
        """Create project owner user."""
        user = UserDocument(
            username="projectowner",
            display_name="Project Owner",
            hashed_password="hashed",
            access_token="owner-token",
            disabled=False,
            system_role=SystemRole.USER,
            default_project_id="proj-owner",
            system_info=SystemInfoModel(),
        )
        user.insert()
        return user

    @pytest.fixture
    def test_project(self, init_db, project_owner):
        """Create test project."""
        project = ProjectDocument(
            project_id="proj-owner",
            name="Owner's Project",
            owner_user_id=project_owner.user_id,
            owner_username="projectowner",
            description="Test project",
            system_info=SystemInfoModel(),
        )
        project.insert()
        return project

    @pytest.fixture
    def admin_headers(self):
        """Admin authentication headers."""
        return {"Authorization": "Bearer admin-token"}

    @pytest.fixture
    def user_headers(self):
        """Regular user authentication headers."""
        return {"Authorization": "Bearer owner-token"}

    def test_list_all_projects(self, test_client, admin_user, test_project, admin_headers):
        """Admin can list all projects."""
        response = test_client.get("/admin/projects", headers=admin_headers)
        assert response.status_code == 200
        data = response.json()
        assert "projects" in data
        assert "total" in data
        assert data["total"] >= 1

    def test_list_projects_counts_only_active_members(
        self, test_client, admin_user, project_owner, test_project, admin_headers
    ):
        """Project member counts exclude revoked memberships."""
        for username, status in [
            ("activemember", "active"),
            ("revokedmember1", "revoked"),
            ("revokedmember2", "revoked"),
        ]:
            ProjectMembershipDocument(
                project_id=test_project.project_id,
                user_id=f"user-{username}",
                username=username,
                role=ProjectRole.VIEWER,
                status=status,
                invited_by_user_id=project_owner.user_id,
                invited_by="projectowner",
                system_info=SystemInfoModel(),
            ).insert()

        response = test_client.get("/admin/projects", headers=admin_headers)

        assert response.status_code == 200
        project = next(
            p for p in response.json()["projects"] if p["project_id"] == test_project.project_id
        )
        assert project["member_count"] == 1

    def test_list_projects_requires_admin(
        self, test_client, admin_user, project_owner, test_project, user_headers
    ):
        """Regular users cannot list all projects."""
        response = test_client.get("/admin/projects", headers=user_headers)
        assert response.status_code == 403

    def test_delete_project(
        self, test_client, admin_user, project_owner, test_project, admin_headers
    ):
        """Admin can delete a project."""
        response = test_client.delete(
            f"/admin/projects/{test_project.project_id}", headers=admin_headers
        )
        assert response.status_code == 200

        # Verify project is deleted
        deleted = ProjectDocument.find_one({"project_id": test_project.project_id}).run()
        assert deleted is None

    @pytest.mark.parametrize("busy", ["lock", "running"])
    def test_cannot_delete_project_with_running_execution(
        self, test_client, admin_user, project_owner, test_project, admin_headers, busy
    ):
        """Admin deletion is refused while the project's execution lock or a run is active."""
        from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
        from qdash.repository import MongoExecutionLockRepository

        project_id = test_project.project_id
        if busy == "lock":
            MongoExecutionLockRepository().lock(project_id, "exec-1")
        else:
            ExecutionHistoryDocument(
                project_id=project_id,
                username="projectowner",
                name="flow",
                execution_id="exec-1",
                calib_data_path="/tmp/calib",
                note={},
                status="running",
                tags=[],
                chip_id="chip-1",
                message="",
                system_info=SystemInfoModel(),
            ).insert()

        response = test_client.delete(f"/admin/projects/{project_id}", headers=admin_headers)

        assert response.status_code == 409
        assert ProjectDocument.find_one({"project_id": project_id}).run() is not None

    def test_cannot_delete_own_project(self, test_client, admin_user, admin_headers, init_db):
        """Admin cannot delete their own project."""
        # Create admin's project
        admin_project = ProjectDocument(
            project_id="proj-admin",
            name="Admin's Project",
            owner_user_id=admin_user.user_id,
            owner_username="admin",
            description="Admin project",
            system_info=SystemInfoModel(),
        )
        admin_project.insert()

        response = test_client.delete("/admin/projects/proj-admin", headers=admin_headers)
        assert response.status_code == 400
        assert "own project" in response.json()["detail"].lower()


class TestAdminMembersEndpoints:
    """Tests for admin member management endpoints."""

    @pytest.fixture
    def admin_user(self, init_db):
        """Create admin user."""
        user = UserDocument(
            username="admin",
            display_name="Admin User",
            hashed_password="hashed",
            access_token="admin-token",
            disabled=False,
            system_role=SystemRole.ADMIN,
            default_project_id="proj-admin",
            system_info=SystemInfoModel(),
        )
        user.insert()
        return user

    @pytest.fixture
    def project_owner(self, init_db):
        """Create project owner user."""
        user = UserDocument(
            username="projectowner",
            display_name="Project Owner",
            hashed_password="hashed",
            access_token="owner-token",
            disabled=False,
            system_role=SystemRole.USER,
            default_project_id="proj-owner",
            system_info=SystemInfoModel(),
        )
        user.insert()
        return user

    @pytest.fixture
    def member_user(self, init_db):
        """Create member user."""
        user = UserDocument(
            username="memberuser",
            display_name="Member User",
            organization="Member Org",
            hashed_password="hashed",
            access_token="member-token",
            disabled=False,
            system_role=SystemRole.USER,
            system_info=SystemInfoModel(),
        )
        user.insert()
        return user

    @pytest.fixture
    def test_project(self, init_db, project_owner):
        """Create test project."""
        project = ProjectDocument(
            project_id="proj-owner",
            name="Owner's Project",
            owner_user_id=project_owner.user_id,
            owner_username="projectowner",
            description="Test project",
            system_info=SystemInfoModel(),
        )
        project.insert()
        return project

    @pytest.fixture
    def test_membership(self, init_db, test_project, member_user):
        """Create test membership."""
        membership = ProjectMembershipDocument(
            project_id="proj-owner",
            user_id=member_user.user_id,
            username="memberuser",
            role=ProjectRole.VIEWER,
            status="active",
            invited_by_user_id=test_project.owner_user_id,
            invited_by="projectowner",
            system_info=SystemInfoModel(),
        )
        membership.insert()
        return membership

    @pytest.fixture
    def admin_headers(self):
        """Admin authentication headers."""
        return {"Authorization": "Bearer admin-token"}

    def test_list_project_members(
        self, test_client, admin_user, test_project, test_membership, admin_headers
    ):
        """Admin can list project members."""
        response = test_client.get(
            f"/admin/projects/{test_project.project_id}/members", headers=admin_headers
        )
        assert response.status_code == 200
        data = response.json()
        assert "members" in data
        assert len(data["members"]) >= 1
        assert data["members"][0]["organization"] == "Member Org"

    def test_add_project_member(
        self, test_client, admin_user, project_owner, test_project, member_user, admin_headers
    ):
        """Admin can add a member to a project."""
        response = test_client.post(
            f"/admin/projects/{test_project.project_id}/members",
            headers=admin_headers,
            json={"username": "memberuser"},
        )
        assert response.status_code == 201
        data = response.json()
        assert data["username"] == "memberuser"
        assert data["organization"] == "Member Org"
        assert data["role"] == "viewer"

        # Cleanup
        ProjectMembershipDocument.find_one(
            {"project_id": test_project.project_id, "username": "memberuser"}
        ).delete()

    def test_remove_project_member(
        self, test_client, admin_user, test_project, test_membership, member_user, admin_headers
    ):
        """Admin can remove a member from a project."""
        response = test_client.delete(
            f"/admin/projects/{test_project.project_id}/members/memberuser", headers=admin_headers
        )
        assert response.status_code == 200

        # Verify membership is revoked
        membership = ProjectMembershipDocument.find_one(
            {"project_id": test_project.project_id, "username": "memberuser"}
        ).run()
        assert membership is not None
        assert membership.status == "revoked"

    def test_cannot_remove_project_owner(
        self, test_client, admin_user, project_owner, test_project, admin_headers, init_db
    ):
        """Cannot remove the project owner."""
        # Create owner membership
        owner_membership = ProjectMembershipDocument(
            project_id="proj-owner",
            user_id=project_owner.user_id,
            username="projectowner",
            role=ProjectRole.OWNER,
            status="active",
            invited_by="system",
            system_info=SystemInfoModel(),
        )
        owner_membership.insert()

        response = test_client.delete(
            f"/admin/projects/{test_project.project_id}/members/projectowner", headers=admin_headers
        )
        assert response.status_code == 400
        assert "owner" in response.json()["detail"].lower()


class TestAdminCreateProjectForUser:
    """Tests for creating project for user endpoint."""

    @pytest.fixture
    def admin_user(self, init_db):
        """Create admin user."""
        user = UserDocument(
            username="admin",
            display_name="Admin User",
            hashed_password="hashed",
            access_token="admin-token",
            disabled=False,
            system_role=SystemRole.ADMIN,
            default_project_id="proj-admin",
            system_info=SystemInfoModel(),
        )
        user.insert()
        return user

    @pytest.fixture
    def user_without_project(self, init_db):
        """Create user without project."""
        user = UserDocument(
            username="noprojectuser",
            display_name="No Project User",
            hashed_password="hashed",
            access_token="noproject-token",
            disabled=False,
            system_role=SystemRole.USER,
            default_project_id=None,
            system_info=SystemInfoModel(),
        )
        user.insert()
        return user

    @pytest.fixture
    def admin_headers(self):
        """Admin authentication headers."""
        return {"Authorization": "Bearer admin-token"}

    def test_create_project_for_user(
        self, test_client, admin_user, user_without_project, admin_headers
    ):
        """Admin can create project for user."""
        response = test_client.post("/admin/users/noprojectuser/project", headers=admin_headers)
        assert response.status_code == 201
        data = response.json()
        assert data["default_project_id"] is not None

    def test_create_project_user_not_found(self, test_client, admin_user, admin_headers):
        """Returns 404 for non-existent user."""
        response = test_client.post("/admin/users/nonexistent/project", headers=admin_headers)
        assert response.status_code == 404


class TestAdminRegisterUser:
    """Tests for admin-managed user registration."""

    @pytest.fixture
    def admin_user(self, init_db):
        """Create admin user."""
        user = UserDocument(
            username="admin",
            display_name="Admin User",
            hashed_password="hashed",
            access_token="admin-token",
            disabled=False,
            system_role=SystemRole.ADMIN,
            default_project_id="proj-admin",
            system_info=SystemInfoModel(),
        )
        user.insert()
        return user

    @pytest.fixture
    def admin_headers(self):
        """Admin authentication headers."""
        return {"Authorization": "Bearer admin-token"}

    def test_register_user_generates_temporary_password(
        self, test_client, admin_user, admin_headers
    ):
        """Admin can create a user without choosing a password."""
        response = test_client.post(
            "/auth/register",
            headers=admin_headers,
            json={
                "username": "generateduser",
                "display_name": "Generated User",
                "organization": "Generated Org",
                "create_default_project": True,
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["username"] == "generateduser"
        assert data["organization"] == "Generated Org"
        assert data["must_change_password"] is True
        assert data["initial_password"]
        assert data["access_token"]
        assert data["default_project_id"]

        login_response = test_client.post(
            "/auth/login",
            data={"username": "generateduser", "password": data["initial_password"]},
        )
        assert login_response.status_code == 200
        assert login_response.json()["must_change_password"] is True

    def test_register_user_without_default_project(self, test_client, admin_user, admin_headers):
        """Admin can create an account without provisioning a default project."""
        response = test_client.post(
            "/auth/register",
            headers=admin_headers,
            json={"username": "accountonly"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["username"] == "accountonly"
        assert data["default_project_id"] is None
        assert data["initial_password"]

    def test_register_user_rejects_invalid_username(self, test_client, admin_user, admin_headers):
        """Admin user registration rejects usernames with spaces."""
        response = test_client.post(
            "/auth/register",
            headers=admin_headers,
            json={"username": "taka fumi"},
        )

        assert response.status_code == 422

    def test_change_password_clears_must_change_password(
        self, test_client, admin_user, admin_headers
    ):
        """Changing password clears the first-login password-change flag."""
        register_response = test_client.post(
            "/auth/register",
            headers=admin_headers,
            json={"username": "changeme"},
        )
        assert register_response.status_code == 200
        initial_password = register_response.json()["initial_password"]
        token = register_response.json()["access_token"]

        change_response = test_client.post(
            "/auth/change-password",
            headers={"Authorization": f"Bearer {token}"},
            json={"current_password": initial_password, "new_password": "changed-password"},
        )
        assert change_response.status_code == 200

        user = UserDocument.find_one({"username": "changeme"}).run()
        assert user is not None
        assert user.must_change_password is False
