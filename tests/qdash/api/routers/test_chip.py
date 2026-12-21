"""Tests for chip router endpoints."""

import logging
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import yaml
from pymongo.errors import DuplicateKeyError

from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.user import SystemRole
from qdash.dbmodel.chip import ChipDocument
from qdash.dbmodel.chip_note import ChipNoteDocument
from qdash.dbmodel.cooldown import CooldownDocument
from qdash.dbmodel.coupling import CouplingDocument
from qdash.dbmodel.project import ProjectDocument
from qdash.dbmodel.project_membership import ProjectMembershipDocument
from qdash.dbmodel.qubit import QubitDocument
from qdash.dbmodel.user import UserDocument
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


@pytest.fixture(autouse=True)
def config_tree(tmp_path):
    """Point chip creation at a temporary Qubex configuration tree."""
    from qdash.api.dependencies import get_chip_config_setup
    from qdash.api.main import app
    from qdash.api.services.chip import ChipConfigSetup

    root = tmp_path / "qubex-config"
    wiring = root / "64Qv3" / "config" / "wiring.yaml"
    wiring.parent.mkdir(parents=True)
    wiring.write_text(yaml.safe_dump({"64Qv3": [{"mux": 0, "ctrl": ["S1R-7"]}]}))
    app.dependency_overrides[get_chip_config_setup] = lambda: ChipConfigSetup(config_base=root)
    yield root
    app.dependency_overrides.pop(get_chip_config_setup, None)


@pytest.fixture
def auth_headers():
    """Get authentication headers with project context."""
    return {
        "Authorization": "Bearer test_token",
        "X-Project-Id": "test_project",
    }


class TestChipRouter:
    """Tests for chip-related API endpoints."""

    @pytest.mark.parametrize(
        "chip_id", ["../escape", "my chip", "template", "archive", "schemas", "scripts", "chip\n"]
    )
    @pytest.mark.parametrize("create_config", [True, False])
    @pytest.mark.parametrize("mounted", [True, False])
    def test_rejects_unsafe_chip_ids_before_creation(
        self, test_client, test_project, auth_headers, monkeypatch, chip_id, create_config, mounted
    ):
        from qdash.api.services.chip import ChipConfigSetup

        monkeypatch.setattr(ChipConfigSetup, "available", property(lambda self: mounted))
        response = test_client.post(
            "/chips",
            headers=auth_headers,
            json={"chip_id": chip_id, "size": 64, "config": {"create": create_config}},
        )
        assert response.status_code == 422
        assert ChipDocument.find_one({"chip_id": chip_id}).run() is None

    def test_list_chips_empty(self, test_client, test_project, auth_headers):
        """Test listing chips when no chips exist."""
        response = test_client.get("/chips", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        assert data["chips"] == []
        assert data["total"] == 0

    def test_list_chips_with_data(self, test_client, test_project, auth_headers):
        """Test listing chips when chips exist."""
        chip = ChipDocument(
            chip_id="test_chip_001",
            username="test_user",
            project_id="test_project",
            size=64,
            system_info=SystemInfoModel(),
        )
        chip.insert()

        # Create some qubits for the chip
        for i in range(3):
            qubit = QubitDocument(
                project_id="test_project",
                username="test_user",
                chip_id="test_chip_001",
                qid=str(i),
                status="pending",
                data={},
                system_info={},
            )
            qubit.insert()

        response = test_client.get("/chips", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert len(data["chips"]) == 1
        assert data["chips"][0]["chip_id"] == "test_chip_001"
        assert data["chips"][0]["size"] == 64
        assert data["chips"][0]["activity_status"] == "active"
        assert data["chips"][0]["qubit_count"] == 3

    def test_list_chips_filters_by_project(self, test_client, test_project, auth_headers):
        """Test that listing chips only returns chips for the current project."""
        chip1 = ChipDocument(
            chip_id="chip_project1",
            username="test_user",
            project_id="test_project",
            size=64,
            system_info=SystemInfoModel(),
        )
        chip1.insert()

        chip2 = ChipDocument(
            chip_id="chip_project2",
            username="test_user",
            project_id="other_project",
            size=64,
            system_info=SystemInfoModel(),
        )
        chip2.insert()

        response = test_client.get("/chips", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert len(data["chips"]) == 1
        assert data["chips"][0]["chip_id"] == "chip_project1"

    def test_get_chip_success(self, test_client, test_project, auth_headers):
        """Test fetching a specific chip by ID."""
        chip = ChipDocument(
            chip_id="test_chip_fetch",
            username="test_user",
            project_id="test_project",
            size=144,
            system_info=SystemInfoModel(),
        )
        chip.insert()

        response = test_client.get("/chips/test_chip_fetch", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert data["chip_id"] == "test_chip_fetch"
        assert data["size"] == 144
        assert data["activity_status"] == "active"

    def test_get_chip_not_found(self, test_client, test_project, auth_headers):
        """Test fetching a non-existent chip returns 404."""
        response = test_client.get("/chips/nonexistent_chip", headers=auth_headers)

        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()

    def test_get_chip_wrong_project(self, test_client, test_project, auth_headers):
        """Test that fetching another project's chip returns 404."""
        chip = ChipDocument(
            chip_id="other_project_chip",
            username="test_user",
            project_id="other_project",
            size=64,
            system_info=SystemInfoModel(),
        )
        chip.insert()

        response = test_client.get("/chips/other_project_chip", headers=auth_headers)

        # Project isolation hides another project's chip
        assert response.status_code == 404

    def test_update_chip_activity_status(self, test_client, test_project, auth_headers):
        """Test updating a chip's activity status."""
        chip = ChipDocument(
            chip_id="test_chip_status",
            username="test_user",
            project_id="test_project",
            size=64,
            system_info=SystemInfoModel(),
        )
        chip.insert()

        response = test_client.patch(
            "/chips/test_chip_status",
            headers=auth_headers,
            json={"activity_status": "inactive"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["chip_id"] == "test_chip_status"
        assert data["activity_status"] == "inactive"

    def test_chip_note_is_scoped_by_cooldown(self, test_client, test_project, auth_headers):
        chip = ChipDocument(
            chip_id="test_chip_note_scope",
            username="test_user",
            project_id="test_project",
            size=64,
            system_info=SystemInfoModel(),
        )
        chip.insert()
        CooldownDocument(
            project_id="test_project",
            cooldown_id="cd-a",
            cryo_id="cryo-1",
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
            ended_at=datetime(2026, 1, 15, tzinfo=UTC),
            chip_ids=["test_chip_note_scope"],
        ).insert()
        CooldownDocument(
            project_id="test_project",
            cooldown_id="cd-b",
            cryo_id="cryo-1",
            started_at=datetime(2026, 2, 1, tzinfo=UTC),
            ended_at=None,
            chip_ids=["test_chip_note_scope"],
        ).insert()

        first = test_client.put(
            "/chips/test_chip_note_scope/note",
            headers=auth_headers,
            params={"cooldown_id": "cd-a"},
            json={"content": "first cooldown note"},
        )
        second = test_client.put(
            "/chips/test_chip_note_scope/note",
            headers=auth_headers,
            params={"cooldown_id": "cd-b"},
            json={"content": "second cooldown note"},
        )

        assert first.status_code == 200
        assert second.status_code == 200
        assert first.json()["content"] == "first cooldown note"
        assert second.json()["content"] == "second cooldown note"

        cd_a = test_client.get(
            "/chips/test_chip_note_scope/note",
            headers=auth_headers,
            params={"cooldown_id": "cd-a"},
        )
        cd_b = test_client.get(
            "/chips/test_chip_note_scope/note",
            headers=auth_headers,
            params={"cooldown_id": "cd-b"},
        )

        assert cd_a.status_code == 200
        assert cd_a.json()["content"] == "first cooldown note"
        assert cd_b.status_code == 200
        assert cd_b.json()["content"] == "second cooldown note"
        assert ChipNoteDocument.find({"project_id": "test_project"}).count() == 2

        reloaded_chip = ChipDocument.find_one(
            {"project_id": "test_project", "chip_id": "test_chip_note_scope"}
        ).run()
        assert reloaded_chip is not None
        assert reloaded_chip.note.content == ""

        deleted = test_client.delete(
            "/chips/test_chip_note_scope/note",
            headers=auth_headers,
            params={"cooldown_id": "cd-a"},
        )
        assert deleted.status_code == 200
        cleared = test_client.get(
            "/chips/test_chip_note_scope/note",
            headers=auth_headers,
            params={"cooldown_id": "cd-a"},
        )
        assert cleared.status_code == 200
        assert cleared.json()["content"] == ""
        assert ChipNoteDocument.find({"project_id": "test_project"}).count() == 1

    def test_scoped_chip_note_upsert_updates_existing_scope_row(
        self, test_client, test_project, auth_headers
    ):
        ChipDocument(
            chip_id="test_chip_note_update",
            username="test_user",
            project_id="test_project",
            size=64,
            system_info=SystemInfoModel(),
        ).insert()
        CooldownDocument(
            project_id="test_project",
            cooldown_id="cd-u",
            cryo_id="cryo-1",
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
            ended_at=datetime(2026, 1, 15, tzinfo=UTC),
            chip_ids=["test_chip_note_update"],
        ).insert()

        for content in ("draft", "final"):
            response = test_client.put(
                "/chips/test_chip_note_update/note",
                headers=auth_headers,
                params={"cooldown_id": "cd-u"},
                json={"content": content},
            )
            assert response.status_code == 200

        notes = list(ChipNoteDocument.find({"chip_id": "test_chip_note_update"}).run())
        assert len(notes) == 1
        note = notes[0]
        assert note.note.content == "final"
        assert (note.scope_type, note.scope_key, note.cooldown_id, note.scope_source) == (
            "cooldown",
            "cooldown:cd-u",
            "cd-u",
            "explicit_cooldown",
        )

    def test_update_chip_topology_creates_missing_target_skeletons(
        self, test_client, test_project, auth_headers
    ):
        """Test topology update backfills empty qubit/coupling target rows."""
        chip = ChipDocument(
            chip_id="test_chip_topology",
            username="test_user",
            project_id="test_project",
            size=64,
            system_info=SystemInfoModel(),
        )
        chip.insert()

        response = test_client.patch(
            "/chips/test_chip_topology",
            headers=auth_headers,
            json={"topology_id": "square-lattice-mux-64"},
        )

        assert response.status_code == 200
        assert (
            QubitDocument.find(
                {"project_id": "test_project", "chip_id": "test_chip_topology"}
            ).count()
            == 64
        )
        assert (
            CouplingDocument.find(
                {"project_id": "test_project", "chip_id": "test_chip_topology"}
            ).count()
            > 0
        )

    def test_create_chip_success(self, test_client, test_project, auth_headers):
        """Test creating a new chip."""
        response = test_client.post(
            "/chips",
            headers=auth_headers,
            json={"chip_id": "new_chip", "size": 64},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["chip_id"] == "new_chip"
        assert data["size"] == 64
        assert data["activity_status"] == "active"
        assert data["config"]["status"] == "created"

    def test_create_chip_creates_config_with_chip_id_as_system_id(
        self, test_client, test_project, auth_headers, config_tree
    ):
        """The new chip's directory copies wiring from the named system."""
        response = test_client.post(
            "/chips",
            headers=auth_headers,
            json={"chip_id": "64Qv4", "size": 64, "config": {"source_system_id": "64Qv3"}},
        )

        assert response.status_code == 200
        config = response.json()["config"]
        assert config["status"] == "created"
        assert config["source_system_id"] == "64Qv3"
        wiring = yaml.safe_load((config_tree / "64Qv4/config/wiring.yaml").read_text())
        assert wiring == {"64Qv4": [{"mux": 0, "ctrl": ["S1R-7"]}]}
        system = yaml.safe_load((config_tree / "64Qv4/config/system.yaml").read_text())
        assert system["64Qv4"]["chip_id"] == "64Qv4"

    def test_create_chip_without_config(self, test_client, test_project, auth_headers, config_tree):
        """config.create=false registers the chip only."""
        response = test_client.post(
            "/chips",
            headers=auth_headers,
            json={"chip_id": "db_only", "size": 64, "config": {"create": False}},
        )

        assert response.status_code == 200
        assert response.json()["config"] is None
        assert not (config_tree / "db_only").exists()

    def test_create_chip_unknown_config_source(
        self, test_client, test_project, auth_headers, config_tree
    ):
        """An unknown source system is a 400 and creates nothing."""
        response = test_client.post(
            "/chips",
            headers=auth_headers,
            json={"chip_id": "64Qv4", "size": 64, "config": {"source_system_id": "nope"}},
        )

        assert response.status_code == 400
        assert not (config_tree / "64Qv4").exists()
        assert ChipDocument.find_one({"chip_id": "64Qv4"}).run() is None

    def test_list_chip_config_sources(self, test_client, test_project, auth_headers):
        """Systems with a wiring file are offered as sources."""
        response = test_client.get("/chips/config-sources", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert data["available"] is True
        assert [source["system_id"] for source in data["sources"]] == ["64Qv3"]

    def test_list_chip_config_sources_lists_the_controller_backends(
        self, test_client, test_project, auth_headers, monkeypatch
    ):
        """The UI offers the controller backends the deployment backend's spec lists."""
        monkeypatch.setenv("DEFAULT_BACKEND", "qubex")
        data = test_client.get("/chips/config-sources", headers=auth_headers).json()

        assert data["controller_backends"] == ["quel1", "quel3"]
        assert data["default_controller_backend"] == "quel1"

    def test_create_chip_rejects_an_unknown_controller_backend(
        self, test_client, test_project, auth_headers, config_tree, monkeypatch
    ):
        monkeypatch.setenv("DEFAULT_BACKEND", "qubex")
        response = test_client.post(
            "/chips",
            headers=auth_headers,
            json={"chip_id": "new-chip", "size": 64, "config": {"backend": "quel9"}},
        )

        assert response.status_code == 400
        assert "no controller backend 'quel9'" in response.json()["detail"]
        assert not (config_tree / "new-chip").exists()
        assert ChipDocument.find_one({"chip_id": "new-chip"}).run() is None

    def test_list_chip_config_sources_offers_no_preset_on_hardware_backend(
        self, test_client, test_project, auth_headers, monkeypatch
    ):
        """The emulator preset stays hidden unless the deployment backend is qubex_emulator."""
        monkeypatch.setenv("DEFAULT_BACKEND", "qubex")
        response = test_client.get("/chips/config-sources", headers=auth_headers)

        assert response.status_code == 200
        assert response.json()["presets"] == []
        assert response.json()["deployment_backend"] == "qubex"

    def test_create_chip_on_database_only_backend_writes_no_files(
        self, test_client, test_project, auth_headers, monkeypatch, config_tree
    ):
        """A backend without a configuration tree gets a database-only chip."""
        monkeypatch.setenv("DEFAULT_BACKEND", "my_backend")

        sources = test_client.get("/chips/config-sources", headers=auth_headers)
        response = test_client.post(
            "/chips", headers=auth_headers, json={"chip_id": "lab_chip", "size": 64}
        )

        assert sources.status_code == 200
        assert sources.json()["available"] is False
        assert sources.json()["sources"] == []
        assert response.status_code == 200
        assert response.json()["config"]["status"] == "skipped"
        assert "my_backend" in response.json()["config"]["message"]
        assert not (config_tree / "lab_chip").exists()
        assert ChipDocument.find_one({"chip_id": "lab_chip"}).run() is not None

    def test_list_chip_config_sources_offers_emulator_preset_on_emulator_backend(
        self, test_client, test_project, auth_headers, monkeypatch
    ):
        monkeypatch.setenv("DEFAULT_BACKEND", "qubex_emulator")
        response = test_client.get("/chips/config-sources", headers=auth_headers)

        assert response.status_code == 200
        body = response.json()
        assert body["deployment_backend"] == "qubex_emulator"
        [preset] = body["presets"]
        assert preset["preset_id"] == "qubex_emulator"
        assert preset["topology_id"] == "square-lattice-mux-16"
        assert preset["n_qubits"] == 16
        assert preset["mux_count"] == 4
        assert preset["workflow_template_id"] == "qubex_emulator_calibration"

    def test_create_chip_with_emulator_preset(
        self, test_client, test_project, auth_headers, config_tree, monkeypatch
    ):
        monkeypatch.setenv("DEFAULT_BACKEND", "qubex_emulator")
        response = test_client.post(
            "/chips",
            headers=auth_headers,
            json={
                "chip_id": "emu-16q",
                "size": 16,
                "topology_id": "square-lattice-mux-16",
                "config": {"preset": "qubex_emulator"},
            },
        )

        assert response.status_code == 200, response.text
        data = response.json()
        assert data["topology_id"] == "square-lattice-mux-16"
        assert data["size"] == 16
        assert data["config"]["status"] == "created"
        assert data["config"]["preset"] == "qubex_emulator"
        wiring = yaml.safe_load((config_tree / "emu-16q/config/wiring.yaml").read_text())
        assert [row["mux"] for row in wiring["emu-16q"]] == list(range(4))
        assert (
            QubitDocument.find({"project_id": "test_project", "chip_id": "emu-16q"}).count() == 16
        )

    def test_list_chip_config_sources_for_another_backend(
        self, test_client, test_project, auth_headers, monkeypatch
    ):
        """``?backend=`` inspects that backend's presets instead of the default backend's."""
        monkeypatch.setenv("DEFAULT_BACKEND", "qubex")
        response = test_client.get(
            "/chips/config-sources", headers=auth_headers, params={"backend": "qubex_emulator"}
        )

        assert response.status_code == 200
        body = response.json()
        assert body["deployment_backend"] == "qubex_emulator"
        assert [preset["preset_id"] for preset in body["presets"]] == ["qubex_emulator"]

    def test_list_chip_config_sources_rejects_an_invalid_backend(
        self, test_client, test_project, auth_headers
    ):
        response = test_client.get(
            "/chips/config-sources", headers=auth_headers, params={"backend": "Qubex-1"}
        )

        assert response.status_code == 400
        assert "Invalid backend name" in response.json()["detail"]

    def test_create_chip_with_preset_of_a_named_deployment_backend(
        self, test_client, test_project, auth_headers, config_tree, monkeypatch
    ):
        """``config.deployment_backend`` creates the chip with that backend's preset."""
        monkeypatch.setenv("DEFAULT_BACKEND", "qubex")
        response = test_client.post(
            "/chips",
            headers=auth_headers,
            json={
                "chip_id": "emu-16q",
                "size": 16,
                "topology_id": "square-lattice-mux-16",
                "config": {"preset": "qubex_emulator", "deployment_backend": "qubex_emulator"},
            },
        )

        assert response.status_code == 200, response.text
        assert response.json()["config"]["preset"] == "qubex_emulator"
        assert (config_tree / "emu-16q/config/wiring.yaml").is_file()

    @pytest.mark.parametrize("deployment_backend", ["", "   "])
    def test_create_chip_with_an_empty_deployment_backend_uses_the_default(
        self, test_client, test_project, auth_headers, config_tree, monkeypatch, deployment_backend
    ):
        """An empty or whitespace-only name means the default backend, as on config-sources."""
        monkeypatch.setenv("DEFAULT_BACKEND", "qubex_emulator")
        response = test_client.post(
            "/chips",
            headers=auth_headers,
            json={
                "chip_id": "emu-16q",
                "size": 16,
                "topology_id": "square-lattice-mux-16",
                "config": {"preset": "qubex_emulator", "deployment_backend": deployment_backend},
            },
        )

        assert response.status_code == 200, response.text
        assert response.json()["config"]["preset"] == "qubex_emulator"
        assert (config_tree / "emu-16q/config/wiring.yaml").is_file()

    @pytest.mark.parametrize("backend", ["", "   "])
    def test_list_chip_config_sources_with_an_empty_backend_uses_the_default(
        self, test_client, test_project, auth_headers, monkeypatch, backend
    ):
        monkeypatch.setenv("DEFAULT_BACKEND", "qubex_emulator")
        response = test_client.get(
            "/chips/config-sources", headers=auth_headers, params={"backend": backend}
        )

        assert response.status_code == 200
        assert response.json()["deployment_backend"] == "qubex_emulator"

    def test_create_chip_rejects_an_invalid_deployment_backend(
        self, test_client, test_project, auth_headers, config_tree
    ):
        response = test_client.post(
            "/chips",
            headers=auth_headers,
            json={"chip_id": "new-chip", "size": 64, "config": {"deployment_backend": "Bad-1"}},
        )

        assert response.status_code == 400
        assert "Invalid backend name" in response.json()["detail"]
        assert not (config_tree / "new-chip").exists()
        assert ChipDocument.find_one({"chip_id": "new-chip"}).run() is None

    def test_create_chip_with_emulator_preset_on_hardware_backend_is_rejected(
        self, test_client, test_project, auth_headers, config_tree, monkeypatch
    ):
        monkeypatch.setenv("DEFAULT_BACKEND", "qubex")
        response = test_client.post(
            "/chips",
            headers=auth_headers,
            json={
                "chip_id": "emu-16q",
                "size": 16,
                "topology_id": "square-lattice-mux-16",
                "config": {"preset": "qubex_emulator"},
            },
        )

        assert response.status_code == 400
        assert "deployment backend" in response.json()["detail"]
        assert not (config_tree / "emu-16q").exists()
        assert ChipDocument.find_one({"chip_id": "emu-16q"}).run() is None

    def test_create_chip_with_unknown_preset_is_rejected(
        self, test_client, test_project, auth_headers, config_tree, monkeypatch
    ):
        monkeypatch.setenv("DEFAULT_BACKEND", "qubex_emulator")
        response = test_client.post(
            "/chips",
            headers=auth_headers,
            json={
                "chip_id": "emu-16q",
                "size": 16,
                "topology_id": "square-lattice-mux-16",
                "config": {"preset": "my_sim_preset"},
            },
        )

        assert response.status_code == 400
        assert "Unknown configuration preset 'my_sim_preset'" in response.json()["detail"]
        assert not (config_tree / "emu-16q").exists()
        assert ChipDocument.find_one({"chip_id": "emu-16q"}).run() is None

    @pytest.mark.parametrize(
        ("size", "topology_id"),
        [(16, "square-lattice-mux-16-x"), (64, "square-lattice-mux-64"), (144, None)],
    )
    def test_create_chip_with_emulator_preset_needs_preset_topology(
        self, test_client, test_project, auth_headers, config_tree, monkeypatch, size, topology_id
    ):
        monkeypatch.setenv("DEFAULT_BACKEND", "qubex_emulator")
        payload = {"chip_id": "emu-chip", "size": size, "config": {"preset": "qubex_emulator"}}
        if topology_id:
            payload["topology_id"] = topology_id
        response = test_client.post("/chips", headers=auth_headers, json=payload)

        assert response.status_code == 400
        assert not (config_tree / "emu-chip").exists()
        assert ChipDocument.find_one({"chip_id": "emu-chip"}).run() is None

    def test_create_chip_with_emulator_preset_without_config_tree_is_rejected(
        self, test_client, test_project, auth_headers, monkeypatch, tmp_path
    ):
        """An emulator chip is never created without its configuration."""
        from qdash.api.dependencies import get_chip_config_setup
        from qdash.api.main import app
        from qdash.api.services.chip import ChipConfigSetup

        monkeypatch.setenv("DEFAULT_BACKEND", "qubex_emulator")
        app.dependency_overrides[get_chip_config_setup] = lambda: ChipConfigSetup(
            config_base=tmp_path / "missing"
        )
        try:
            sources = test_client.get("/chips/config-sources", headers=auth_headers).json()
            assert sources["available"] is False
            assert [preset["preset_id"] for preset in sources["presets"]] == ["qubex_emulator"]

            response = test_client.post(
                "/chips",
                headers=auth_headers,
                json={
                    "chip_id": "emu-16q",
                    "size": 16,
                    "topology_id": "square-lattice-mux-16",
                    "config": {"preset": "qubex_emulator"},
                },
            )
        finally:
            app.dependency_overrides.pop(get_chip_config_setup, None)

        assert response.status_code == 400
        assert "No Qubex emulator configuration tree is mounted" in response.json()["detail"]
        assert ChipDocument.find_one({"chip_id": "emu-16q"}).run() is None

    @pytest.mark.parametrize(
        "config",
        [
            {"preset": "qubex_emulator", "source_system_id": "64Qv3"},
            {"preset": "qubex_emulator", "backend": "quel1"},
            {"preset": "qubex_emulator", "create": False},
        ],
    )
    def test_create_chip_rejects_preset_combined_with_other_options(
        self, test_client, test_project, auth_headers, config_tree, monkeypatch, config
    ):
        monkeypatch.setenv("DEFAULT_BACKEND", "qubex_emulator")
        response = test_client.post(
            "/chips",
            headers=auth_headers,
            json={"chip_id": "emu-16q", "size": 16, "config": config},
        )

        assert response.status_code == 422
        assert not (config_tree / "emu-16q").exists()

    def test_create_chip_invalid_size(self, test_client, test_project, auth_headers):
        """Test creating a chip with invalid size returns 400."""
        response = test_client.post(
            "/chips",
            headers=auth_headers,
            json={"chip_id": "invalid_chip", "size": 100},  # Invalid size
        )

        assert response.status_code == 400

    @pytest.mark.parametrize("username", ["test_user", "another_user"])
    def test_create_chip_duplicate(
        self, test_client, test_project, auth_headers, config_tree, username, monkeypatch
    ):
        """Test creating a duplicate chip returns 400."""
        chip = ChipDocument(
            chip_id="existing_chip",
            username=username,
            project_id="test_project",
            size=64,
            system_info=SystemInfoModel(),
        )
        chip.insert()

        def unexpected_create(*args, **kwargs):
            pytest.fail("Duplicate chips must be rejected before filesystem work")

        monkeypatch.setattr(
            "qdash.api.services.chip.config_setup.ChipConfigSetup.create",
            unexpected_create,
        )

        response = test_client.post(
            "/chips",
            headers=auth_headers,
            json={"chip_id": "existing_chip", "size": 64},
        )

        # Reject duplicates regardless of the creator, before touching the tree.
        assert response.status_code == 400
        assert not (config_tree / "existing_chip").exists()

    def test_create_chip_duplicate_save_returns_validation_error(
        self, test_client, test_project, auth_headers, config_tree, monkeypatch
    ):
        def duplicate_save(self, *args, **kwargs):
            raise DuplicateKeyError("concurrent insert")

        monkeypatch.setattr(ChipDocument, "save", duplicate_save)
        response = test_client.post(
            "/chips", headers=auth_headers, json={"chip_id": "racing_chip", "size": 64}
        )
        assert response.status_code == 400
        assert "already exists" in response.json()["detail"]
        # The winning creator may already use the shared configuration.
        assert (config_tree / "racing_chip/config/wiring.yaml").exists()

    def test_create_chip_failure_rolls_back_config(
        self, test_client, test_project, auth_headers, config_tree, monkeypatch, caplog
    ):
        def failed_save(self, *args, **kwargs):
            raise RuntimeError("database unavailable at mongodb://db:27017")

        monkeypatch.setattr(ChipDocument, "save", failed_save)
        with caplog.at_level(logging.ERROR, logger=ERRORS_LOGGER):
            response = test_client.post(
                "/chips", headers=auth_headers, json={"chip_id": "failed_chip", "size": 64}
            )
        assert_operation_failure(
            response,
            caplog,
            code="chip_create_failed",
            message="Failed to create chip",
            cause=RuntimeError,
            hidden=("database unavailable", "mongodb://db:27017"),
        )
        assert not (config_tree / "failed_chip").exists()
        # The boundary handler logs the traceback once; the route does not log it again.
        tracebacks = [
            r for r in caplog.records if isinstance(r.exc_info, tuple) and r.exc_info[1] is not None
        ]
        assert [r.name for r in tracebacks] == [ERRORS_LOGGER]

    def test_list_chips_requires_authentication(self, test_client, test_project):
        """Test that listing chips without auth returns 401."""
        response = test_client.get("/chips")

        assert response.status_code == 401

    def test_list_chips_invalid_token(self, test_client, test_project):
        """Test that listing chips with invalid token returns 401."""
        headers = {
            "Authorization": "Bearer invalid_token",
            "X-Project-Id": "test_project",
        }
        response = test_client.get("/chips", headers=headers)

        assert response.status_code == 401

    def test_admin_cannot_list_chips_for_project_without_membership(self, test_client, init_db):
        """System admins do not bypass project membership for project data APIs."""
        admin = UserDocument(
            username="admin",
            hashed_password="hashed",
            access_token="admin_token",
            default_project_id=None,
            system_role=SystemRole.ADMIN,
            system_info=SystemInfoModel(),
        )
        admin.insert()

        owner = UserDocument(
            username="owner",
            hashed_password="hashed",
            access_token="owner_token",
            default_project_id="owner_project",
            system_info=SystemInfoModel(),
        )
        owner.insert()

        project = ProjectDocument(
            project_id="owner_project",
            name="Owner Project",
            owner_user_id=owner.user_id,
            owner_username="owner",
            system_info=SystemInfoModel(),
        )
        project.insert()

        ProjectMembershipDocument(
            project_id="owner_project",
            user_id=owner.user_id,
            username="owner",
            role=ProjectRole.OWNER,
            status="active",
            invited_by_user_id=owner.user_id,
            invited_by="owner",
        ).insert()

        ChipDocument(
            chip_id="private_chip",
            username="owner",
            project_id="owner_project",
            size=64,
            system_info=SystemInfoModel(),
        ).insert()

        response = test_client.get(
            "/chips",
            headers={
                "Authorization": "Bearer admin_token",
                "X-Project-Id": "owner_project",
            },
        )

        assert response.status_code == 403


class TestReanalyzeFigureFailures:
    """A stored figure that cannot be parsed returns a safe message and a logged error ID."""

    @pytest.mark.parametrize(
        ("path_suffix", "task_name"),
        [
            ("resonator-spectroscopy", "CheckResonatorSpectroscopy"),
            ("qubit-spectroscopy", "CheckQubitSpectroscopy"),
        ],
    )
    def test_figure_parse_failure_returns_code_message_and_logged_error_id(
        self,
        test_client,
        test_project,
        auth_headers,
        tmp_path,
        monkeypatch,
        caplog,
        path_suffix,
        task_name,
    ):
        """An invalid figure answers 500 without the file content or parser message."""
        malformed = tmp_path / f"{task_name}_0_raw_1.json"
        # Parses as JSON, but Plotly's error quotes the invalid trace type.
        malformed.write_text('{"data": [{"type": "secret-figure-content"}]}', encoding="utf-8")
        doc = SimpleNamespace(
            task_id="task-1",
            name=task_name,
            chip_id="chip-1",
            qid="0",
            run_parameters={},
            json_figure_path=[str(malformed)],
            # Recorded before results stored their backend: any installed analyzer applies.
            backend=None,
        )
        monkeypatch.setattr(
            "qdash.api.services.reanalysis.source_loader.load_source_doc",
            lambda **_: doc,
        )

        with caplog.at_level(logging.ERROR, logger=ERRORS_LOGGER):
            response = test_client.post(
                f"/chips/chip-1/qubits/0/reanalyze/{path_suffix}",
                headers=auth_headers,
                json={"source_task_id": "task-1", "include_image": False},
            )

        assert_operation_failure(
            response,
            caplog,
            code="figure_parse_failed",
            message="Failed to parse figure JSON",
            cause=ValueError,
            hidden=("secret-figure-content", str(tmp_path)),
        )


class TestReanalyzeT1:
    """The T1 endpoint re-fits a stored result's NetCDF raw data as a preview."""

    def test_returns_refit_t1_and_comparison(
        self, test_client, test_project, auth_headers, tmp_path, monkeypatch
    ):
        import numpy as np

        from qdash.plugin_sdk import PreFitRawData

        delays = np.logspace(2, np.log10(5e5), 41)
        population = 0.9 * np.exp(-delays / 40_000) + 0.05
        signal = 0.2 + 1j * ((1 - 2 * population) * 0.01)
        nc_path = tmp_path / "CheckT1_0_0.nc"
        PreFitRawData(
            target="Q00",
            data=signal,
            axes={"sweep_range": delays},
            source_type="qubex.experiment.models.experiment_result.T1Data",
        ).save_netcdf(nc_path)
        doc = SimpleNamespace(
            task_id="task-t1",
            name="CheckT1",
            chip_id="chip-1",
            qid="0",
            run_parameters={},
            input_parameters={
                "rabi_amplitude": {"value": 0.01, "unit": "a.u."},
                "rabi_offset": {"value": 0.0, "unit": "a.u."},
                "rabi_angle": {"value": 0.0, "unit": "rad"},
            },
            output_parameters={"t1": {"value": 35.0, "unit": "μs"}},
            json_figure_path=[],
            raw_data_path=[str(nc_path)],
            backend="qubex",
        )
        monkeypatch.setattr(
            "qdash.api.services.reanalysis.source_loader.load_source_doc",
            lambda **_: doc,
        )

        response = test_client.post(
            "/chips/chip-1/qubits/0/reanalyze/t1",
            headers=auth_headers,
            json={"source_task_id": "task-t1", "parameters": {"time_max": 400.0}},
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["committed"] is False
        [t1] = body["output_parameters"]
        assert t1["name"] == "t1"
        assert t1["value"] == pytest.approx(40.0, rel=0.01)
        [delta] = body["parameter_deltas"]
        assert delta["status"] == "compared"
        assert delta["delta"] == pytest.approx(t1["value"] - 35.0)
        assert body["original_output_parameters"][0]["value"] == 35.0

    def test_rejects_an_inline_figure_instead_of_analyzing_the_latest_result(
        self, test_client, test_project, auth_headers, monkeypatch
    ):
        def no_stored_lookup(**_):
            raise AssertionError("an inline figure must not fall back to a stored result")

        monkeypatch.setattr(
            "qdash.api.services.reanalysis.source_loader.load_source_doc", no_stored_lookup
        )

        response = test_client.post(
            "/chips/chip-1/qubits/0/reanalyze/t1",
            headers=auth_headers,
            json={"figure": {"data": []}},
        )

        assert response.status_code == 422
        assert "figure" in response.text

    def test_rejects_an_unordered_time_window(self, test_client, test_project, auth_headers):
        response = test_client.post(
            "/chips/chip-1/qubits/0/reanalyze/t1",
            headers=auth_headers,
            json={"parameters": {"time_min": 10.0, "time_max": 1.0}},
        )

        assert response.status_code == 422
