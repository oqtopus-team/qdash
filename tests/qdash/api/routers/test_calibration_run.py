"""Tests for the calibration pipeline endpoints."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from qdash.api.services.orchestration import SystemDeploymentUnavailable
from qdash.datamodel.calibration_spec import (
    REMOVED_STEP_TYPES,
    SPEC_V4_CHANGES,
    spec_changes,
)
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.dbmodel.hardware.task import TaskDocument
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument

CHIP = "64Qv3"


def calibrated_qubit_data() -> dict[str, Any]:
    """Calibration data that satisfies the one-qubit check and coherence tasks.

    The pipeline's CheckRabi writes the Rabi set and the pulse tasks write the
    pulse parameters, so only the spectroscopy-level values need to exist.
    """
    return {
        "qubit_frequency": {"value": 7.5, "unit": "GHz"},
        "resonator_frequency": {"value": 10.1, "unit": "GHz"},
        "readout_amplitude": {"value": 0.02, "unit": "a.u."},
    }


@pytest.fixture
def test_project(init_db):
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
    ProjectMembershipDocument(
        project_id="test_project",
        user_id=user.user_id,
        username="test_user",
        role=ProjectRole.OWNER,
        status="active",
        invited_by_user_id=user.user_id,
        invited_by="test_user",
    ).insert()
    return project


@pytest.fixture
def auth_headers():
    return {"Authorization": "Bearer test_token", "X-Project-Id": "test_project"}


@pytest.fixture
def chip(test_project):
    """A 64-qubit chip with qubits 0-7 and the one- and two-qubit task definitions."""
    ChipDocument(
        chip_id=CHIP,
        username="test_user",
        project_id="test_project",
        size=64,
        system_info=SystemInfoModel(),
    ).insert()
    for i in range(8):
        QubitDocument(
            project_id="test_project",
            username="test_user",
            chip_id=CHIP,
            qid=str(i),
            status="pending",
            data=calibrated_qubit_data(),
            system_info={},
        ).insert()
    for name, task_type in [
        ("CheckRabi", "qubit"),
        ("CheckT1", "qubit"),
        ("CheckT2Echo", "qubit"),
        ("CheckCrossResonance", "coupling"),
    ]:
        TaskDocument(
            project_id="test_project",
            username="test_user",
            name=name,
            backend="qubex",
            description=name,
            task_type=task_type,
        ).insert()


def check_1q_tasks() -> list[dict[str, Any]]:
    """The former OneQubitCheck default task list, written out as a v3 spec requires."""
    return [{"name": "CheckRabi"}, {"name": "CreateHPIPulse"}, {"name": "CreatePIPulse"}]


def good_spec() -> dict[str, Any]:
    return {
        "spec_version": 4,
        "name": "coarse-then-coherence",
        "targets": {"qids": ["0", "1"]},
        "steps": [
            {
                "type": "OneQubit",
                "step_id": "one_qubit_check",
                "scheduling_policy": "mux_first",
                "tasks": check_1q_tasks(),
            },
            {"type": "FilterByStatus"},
            {
                "type": "OneQubit",
                "step_id": "coherence",
                "tasks": [
                    {"name": "CheckT1", "call_id": "t1_short", "run": {"shots": 2048}},
                    {"name": "CheckT1", "call_id": "t1_long", "run": {"shots": 4096}},
                    {"name": "CheckT2Echo"},
                ],
            },
        ],
    }


class TestCatalog:
    def test_catalog_lists_step_types_and_tasks_by_type(self, test_client, chip, auth_headers):
        response = test_client.get("/calibration-runs/catalog", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        assert data["backend_name"] == "qubex"
        types = {entry["type"]: entry for entry in data["step_types"]}
        assert not REMOVED_STEP_TYPES & set(types)
        # A filter without ``step`` reads the latest earlier OneQubit or BringUp step.
        assert types["FilterByStatus"]["requires"] == []
        # OneQubit and TwoQubit run exactly the tasks a spec lists and derive no metrics.
        assert types["OneQubit"]["default_tasks"] == []
        assert types["OneQubit"]["step_metrics"] == []
        assert types["OneQubit"]["default_step_id"] == "one_qubit"
        assert types["TwoQubit"]["default_tasks"] == []
        assert types["TwoQubit"]["default_step_id"] == "two_qubit"
        assert types["BringUp"]["default_tasks"][0]["name"] == "CheckResonatorSpectroscopy"
        assert "qubit_frequency" in types["BringUp"]["step_metrics"]
        assert data["spec_version"] == 4
        assert "CheckT1" in data["tasks"]["qubit"]
        assert "CheckCrossResonance" in data["tasks"]["coupling"]
        assert data["one_qubit_execution_modes"] == [
            "auto",
            "manual",
            "parallel_batch",
            "simultaneous_spectroscopy",
        ]
        assert "scheduled" not in data["one_qubit_execution_modes"]
        assert "CalibrationSpec" in data["spec_schema"]["title"]

    def test_catalog_carries_declared_task_documentation(self, test_client, chip, auth_headers):
        response = test_client.get("/calibration-runs/catalog", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        documentation = data["task_documentation"]
        # Only listed tasks appear, keyed by name.
        listed = {name for names in data["tasks"].values() for name in names}
        assert {"CheckChevron", "CheckRabi", "CheckRamsey", "CheckT1"} <= set(documentation)
        assert set(documentation) <= listed
        t1 = documentation["CheckT1"]
        assert t1["description"].startswith("Measures the energy relaxation time T1")
        assert t1["when_to_use"]
        assert any("CheckRabi" in item for item in t1["prerequisites"])
        assert set(t1) == {"description", "when_to_use", "prerequisites", "evaluation_guidance"}
        assert t1["evaluation_guidance"] == ""

    def test_catalog_without_task_metadata_still_lists_tasks(self, test_client, chip, auth_headers):
        from fastapi import HTTPException

        from qdash.api.services.task_file_service import TaskFileService

        with patch.object(
            TaskFileService,
            "list_task_info",
            side_effect=HTTPException(status_code=404, detail="Backend directory not found"),
        ):
            response = test_client.get("/calibration-runs/catalog", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        assert data["task_documentation"] == {}
        assert "CheckT1" in data["tasks"]["qubit"]

    def test_catalog_requires_authentication(self, test_client, chip):
        assert test_client.get("/calibration-runs/catalog").status_code == 401


class TestValidate:
    def test_valid_spec_resolves_steps_and_tasks(self, test_client, chip, auth_headers):
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": good_spec()},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["valid"] is True, data["problems"]
        assert data["problems"] == []
        assert [step["name"] for step in data["steps"]] == [
            "one_qubit_check",
            "filter_by_status",
            "coherence",
        ]
        assert data["steps"][1]["tasks"] == []
        assert data["steps"][2]["tasks"] == ["CheckT1", "CheckT1", "CheckT2Echo"]
        assert [step["step_id"] for step in data["steps"]] == [
            "one_qubit_check",
            None,
            "coherence",
        ]
        # Each call shows its effective settings.
        calls = data["steps"][2]["calls"]
        assert [(call["call_id"], call["on_failure"]) for call in calls] == [
            ("t1_short", "stop"),
            ("t1_long", "stop"),
            ("CheckT2Echo", "stop"),
        ]
        assert calls[0]["settings"]["run"] == {"shots": {"value": 2048}}
        assert calls[1]["settings"]["run"] == {"shots": {"value": 4096}}
        assert data["targets"] == {
            "qids": ["0", "1"],
            "mux_ids": [],
            "exclude_qids": [],
            "pairs": [],
        }
        assert data["task_run_count"] == 6
        assert data["spec_version"] == 4
        assert isinstance(data["plan_digest"], str)
        assert data["warnings"] == []
        # The normalized spec carries the defaults the worker will use.
        assert data["spec"]["steps"][2]["execution_mode"] == "auto"

    def test_pair_targets_resolve_to_their_qubits_and_check_couplings(
        self, test_client, chip, auth_headers
    ):
        from qdash.dbmodel.hardware.coupling import CouplingDocument

        for coupling in ("0-1", "4-5"):
            CouplingDocument(
                project_id="test_project",
                username="test_user",
                qid=coupling,
                chip_id=CHIP,
                data={},
                system_info={},
            ).insert()
        spec = {
            "spec_version": 4,
            "targets": {"pairs": [["0", "1"], ["5", "4"]]},
            "steps": [
                {
                    "type": "TwoQubit",
                    "tasks": [{"name": "CheckCrossResonance"}],
                    "execution_mode": "manual",
                    "rounds": [[["0", "1"]], [["5", "4"]]],
                }
            ],
        }
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["targets"]["pairs"] == [["0", "1"], ["5", "4"]]
        assert data["targets"]["qids"] == ["0", "1", "4", "5"]
        # The direction is the pair's own: 5-4 is not a coupling of the chip.
        assert {
            (problem["path"], problem["message"])
            for problem in data["problems"]
            if problem["path"].startswith("targets")
        } == {("targets.pairs[1]", "5-4 is not a coupling of chip 64Qv3")}

    def test_bring_up_on_pair_targets_is_reported(self, test_client, chip, auth_headers):
        spec = {
            "spec_version": 4,
            "targets": {"pairs": [["0", "1"]]},
            "steps": [{"type": "BringUp", "scheduling_policy": "serial"}],
        }
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        assert response.status_code == 200, response.text
        paths = [problem["path"] for problem in response.json()["problems"]]
        assert "steps[0]" in paths

    def test_version_2_spec_is_rejected_with_what_to_change(self, test_client, chip, auth_headers):
        legacy = {
            "spec_version": 2,
            "name": "legacy",
            "targets": {"qids": ["0", "1"]},
            "steps": [
                {"type": "OneQubitCheck", "configure": True},
                {"type": "FilterByStatus"},
                {"type": "CustomOneQubit", "step_name": "t1", "tasks": [{"name": "CheckT1"}]},
                {"type": "FilterByMetric", "metric": "x90_fidelity", "threshold": 0.9},
                {"type": "TwoQubitCalibration"},
            ],
        }
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": legacy},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["valid"] is False
        assert data["spec_version"] == 2
        assert data["spec"] is None
        assert "migrated_spec" not in data
        paths = [problem["path"] for problem in data["problems"]]
        assert paths == [
            "spec_version",
            "steps[0]",
            "steps[2]",
            "steps[3]",
            "steps[4]",
            "spec_version",
        ]
        messages = [problem["message"] for problem in data["problems"]]
        assert "spec_version 2 is no longer accepted" in messages[0]
        assert "replace type 'OneQubitCheck' with 'OneQubit'" in messages[1]
        assert "list explicit tasks, since 'OneQubit' has no default tasks" in messages[1]
        assert "Configure" in messages[1]
        assert "rename step_name to step_id ('t1')" in messages[2]
        assert "X90InterleavedRandomizedBenchmarking" in messages[3]
        assert "replace type 'TwoQubitCalibration' with 'TwoQubit'" in messages[4]
        assert messages[5] == spec_changes(legacy)

    def test_version_3_spec_is_rejected_with_what_changed_since(
        self, test_client, chip, auth_headers
    ):
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": {**good_spec(), "spec_version": 3}},
        )
        assert response.status_code == 200
        data = response.json()
        assert (data["valid"], data["spec_version"], data["spec"]) == (False, 3, None)
        messages = [problem["message"] for problem in data["problems"]]
        assert "spec_version 3 is no longer accepted" in messages[0]
        assert messages[1:] == [SPEC_V4_CHANGES]
        assert '{"type": "Barrier"}' in messages[1]

    def test_removed_step_type_in_a_current_spec_is_rejected(self, test_client, chip, auth_headers):
        spec = good_spec()
        spec["steps"][2] = {
            "type": "CustomTwoQubit",
            "step_name": "cr",
            "tasks": [{"name": "CheckCrossResonance"}],
        }
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["valid"] is False
        assert data["spec_version"] == 4
        assert [problem["path"] for problem in data["problems"]] == ["steps[2]", "spec_version"]
        assert "replace type 'CustomTwoQubit' with 'TwoQubit'" in data["problems"][0]["message"]
        assert data["problems"][1]["message"] == spec_changes(spec)

    @pytest.mark.parametrize("version", [2, 3])
    @pytest.mark.parametrize(
        "step",
        [
            {"type": []},
            {"type": {}},
            {"type": "FilterByMetric", "metric": [], "threshold": 0.9},
        ],
        ids=["list-type", "dict-type", "list-metric"],
    )
    def test_malformed_step_values_are_problems_not_server_errors(
        self, test_client, chip, auth_headers, step, version
    ):
        spec = {**good_spec(), "spec_version": version}
        spec["steps"] = [*spec["steps"], step]
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["valid"] is False
        assert data["problems"]
        _, create_flow_run = prefect_gateway_mocks()
        with patch(
            "qdash.api.adapters.prefect.gateway.PrefectGateway.create_flow_run",
            new=create_flow_run,
        ):
            response = test_client.post(
                "/calibration-runs/execute",
                headers=auth_headers,
                json={"chip_id": CHIP, "spec": spec},
            )
        assert response.status_code == 422, response.text
        create_flow_run.assert_not_called()

    def test_unversioned_spec_is_rejected_as_version_1(self, test_client, chip, auth_headers):
        spec = good_spec()
        del spec["spec_version"]
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        data = response.json()
        assert data["valid"] is False
        assert data["spec_version"] == 1
        assert [problem["path"] for problem in data["problems"]] == [
            "spec_version",
            "spec_version",
        ]

    def test_configure_is_an_explicit_first_call(self, test_client, chip, auth_headers):
        spec = good_spec()
        spec["steps"][0]["tasks"] = [{"name": "Configure"}, *check_1q_tasks()]
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        data = response.json()
        assert data["valid"] is True, data["problems"]
        assert data["steps"][0]["tasks"] == [
            "Configure",
            "CheckRabi",
            "CreateHPIPulse",
            "CreatePIPulse",
        ]

    def test_removed_configure_flag_is_a_problem_not_500(self, test_client, chip, auth_headers):
        spec = good_spec()
        spec["steps"][0]["configure"] = True
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["valid"] is False
        assert any(problem["path"].startswith("steps[0]") for problem in data["problems"])

    def test_deprecated_task_parameters_still_apply_with_a_warning(
        self, test_client, chip, auth_headers
    ):
        spec = good_spec()
        calls = spec["steps"][2]["tasks"]
        calls[0] = {"name": "CheckT1", "call_id": "t1_short"}
        calls[1]["update_calibration_parameters"] = True
        spec["task_parameters"] = {
            "CheckT1": {"run": {"shots": 2048}, "update_calibration_parameters": False}
        }
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        data = response.json()
        assert data["valid"] is True, data["problems"]
        warnings = {warning["path"]: warning["message"] for warning in data["warnings"]}
        assert list(warnings) == ["task_parameters"]
        assert "deprecated" in warnings["task_parameters"]
        assert "CheckT1" in warnings["task_parameters"]
        # Same effective settings as before the deprecation: the default fills
        # what a call omits, and a call's own values (including False/True) win.
        settings = [call["settings"] for call in data["steps"][2]["calls"]]
        assert settings[0] == {
            "run": {"shots": {"value": 2048}},
            "input": {},
            "update_calibration_parameters": False,
        }
        assert settings[1] == {
            "run": {"shots": {"value": 4096}},
            "input": {},
            "update_calibration_parameters": True,
        }
        # The normalized spec keeps the deprecated field, so the worker applies it.
        assert data["spec"]["task_parameters"]["CheckT1"]["update_calibration_parameters"] is False

    def test_configure_all_call_settings_replace_task_parameters(
        self, test_client, chip, auth_headers
    ):
        TaskDocument(
            project_id="test_project",
            username="test_user",
            name="ConfigureAll",
            backend="qubex",
            description="ConfigureAll",
            task_type="system",
        ).insert()
        spec = good_spec()
        spec["targets"] = {"mux_ids": [0]}
        spec["steps"].insert(
            0,
            {
                "type": "ConfigureAll",
                "call": {"name": "ConfigureAll", "run": {"configuration_mode": "ge-ef-cr"}},
            },
        )
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        data = response.json()
        assert data["valid"] is True, data["problems"]
        assert data["warnings"] == []
        configure_all = data["steps"][0]
        assert configure_all["tasks"] == ["ConfigureAll"]
        assert [call["call_id"] for call in configure_all["calls"]] == ["ConfigureAll"]
        assert configure_all["calls"][0]["settings"]["run"] == {
            "configuration_mode": {"value": "ge-ef-cr"}
        }
        assert data["spec"]["steps"][0]["call"]["name"] == "ConfigureAll"
        # ConfigureAll runs once for its MUXes; the per-target count is unchanged.
        assert data["task_run_count"] == 6

    def test_configure_all_call_problems_point_at_the_call(self, test_client, chip, auth_headers):
        spec = good_spec()
        spec["steps"].insert(0, {"type": "ConfigureAll", "call": {"name": "Configure"}})
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        data = response.json()
        assert data["valid"] is False
        problems = {problem["path"]: problem["message"] for problem in data["problems"]}
        assert "must name ConfigureAll" in problems["steps[0].call"]

    def test_configure_all_call_needs_the_task_on_the_backend(self) -> None:
        from unittest.mock import MagicMock

        from qdash.api.services.calibration_run_service import CalibrationRunService
        from qdash.datamodel.calibration_spec import CalibrationSpec

        repository = MagicMock()
        repository.list_by_project.return_value = []
        service = CalibrationRunService(
            repository,
            default_backend=lambda: "qubex_emulator",
            available_backends=lambda: ["qubex_emulator"],
            backend_tasks=lambda _backend: ["CheckRabi"],
        )
        spec = CalibrationSpec.model_validate(
            {
                "spec_version": 4,
                "targets": {"mux_ids": [0]},
                "steps": [
                    {"type": "ConfigureAll", "call": {"name": "ConfigureAll"}},
                    # A default call is the template's own and is not judged.
                    {"type": "ConfigureAll", "step_id": "configure_all_default"},
                ],
            }
        )
        problems: list[Any] = []
        service._validate_tasks("test_project", "qubex_emulator", spec, problems)
        assert [(problem.path, problem.message) for problem in problems] == [
            ("steps[0].call", "task 'ConfigureAll' is not available on backend 'qubex_emulator'")
        ]

    def test_warnings_do_not_make_a_spec_invalid(self, test_client, chip, auth_headers):
        spec = good_spec()
        spec["targets"] = {"mux_ids": [0]}
        spec["steps"].insert(
            0, {"type": "ConfigureAll", "call": {"name": "ConfigureAll", "run": {"mux_ids": [1]}}}
        )
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        data = response.json()
        assert data["valid"] is True, data["problems"]
        assert [warning["path"] for warning in data["warnings"]] == ["steps[0].call.run.mux_ids"]

    def test_removed_mode_names_are_a_problem(self, test_client, chip, auth_headers):
        spec = good_spec()
        spec["steps"][0] = {
            "type": "OneQubit",
            "tasks": check_1q_tasks(),
            "execution_mode": "scheduled",
        }
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        data = response.json()
        assert data["valid"] is False
        assert any("execution_mode" in p["path"] for p in data["problems"]), data["problems"]

    def test_removed_mode_key_is_a_problem(self, test_client, chip, auth_headers):
        # A saved spec that still uses ``mode`` must not silently run the default.
        spec = good_spec()
        spec["steps"][2]["mode"] = "sequential"
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        data = response.json()
        assert data["valid"] is False
        assert any(p["path"].endswith("mode") for p in data["problems"]), data["problems"]

    def test_problems_carry_paths(self, test_client, chip, auth_headers):
        spec = good_spec()
        spec["targets"] = {"qids": ["0", "99"]}
        spec["steps"][2]["tasks"] = [
            {"name": "CheckT1"},
            {"name": "CheckCrossResonance"},
            {"name": "NoSuchTask"},
        ]
        spec["task_parameters"] = {"CheckDRAGPIPulse": {"run": {"shots": 1}}}
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["valid"] is False
        problems = {problem["path"]: problem["message"] for problem in data["problems"]}
        assert "not on chip" in problems["targets.qids[1]"]
        assert "coupling task" in problems["steps[2].tasks[1]"]
        assert "not available" in problems["steps[2].tasks[2]"]
        assert "does not run" in problems["task_parameters.CheckDRAGPIPulse"]
        # Still resolved so the agent sees what it wrote.
        assert len(data["steps"]) == 3

    def test_shape_errors_are_problems_not_422(self, test_client, chip, auth_headers):
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={
                "chip_id": CHIP,
                "spec": {
                    "spec_version": 4,
                    "targets": {"qids": ["0"]},
                    "steps": [{"type": "FilterByStatus"}],
                },
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["valid"] is False
        assert data["spec"] is None
        assert any(
            "reads the latest earlier OneQubit or BringUp step, but none runs before it"
            in p["message"]
            for p in data["problems"]
        )

    def test_unknown_chip_and_backend(self, test_client, chip, auth_headers):
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": "nope", "spec": good_spec(), "backend_name": "sim"},
        )
        data = response.json()
        paths = {problem["path"] for problem in data["problems"]}
        assert paths == {"chip_id", "backend_name"}

    def test_mux_targets_are_range_checked(self, test_client, chip, auth_headers):
        spec = good_spec()
        spec["targets"] = {"mux_ids": [0, 16], "exclude_qids": ["3", "42"]}
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        data = response.json()
        paths = {problem["path"] for problem in data["problems"]}
        assert paths == {"targets.mux_ids[1]", "targets.exclude_qids[1]"}
        assert data["targets"]["mux_ids"] == [0, 16]

    def test_mux_targets_follow_the_chip_topology(self, test_client, chip, auth_headers):
        # The public 16Q template defines MUX 0-3; MUX 4 does not exist.
        chip_doc = ChipDocument.find_one({"project_id": "test_project", "chip_id": CHIP}).run()
        assert chip_doc is not None
        chip_doc.topology_id = "square-lattice-mux-16"
        chip_doc.save()
        spec = good_spec()
        spec["targets"] = {"mux_ids": [0, 3, 4], "exclude_qids": []}
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        problems = response.json()["problems"]
        assert [problem["path"] for problem in problems] == ["targets.mux_ids[2]"]
        assert "MUX 4 is not defined" in problems[0]["message"]
        assert "0-3" in problems[0]["message"]

    def test_missing_configured_topology_is_a_target_problem(self, test_client, chip, auth_headers):
        chip_doc = ChipDocument.find_one({"project_id": "test_project", "chip_id": CHIP}).run()
        assert chip_doc is not None
        chip_doc.topology_id = "deleted-template"
        chip_doc.save()
        spec = good_spec()
        spec["targets"] = {"mux_ids": [0], "exclude_qids": []}
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        problems = response.json()["problems"]
        assert any(
            problem["path"] == "targets.mux_ids" and "not found" in problem["message"]
            for problem in problems
        )

    def test_qubex_rejects_mux_groups_it_cannot_drive(self, test_client, chip, auth_headers):
        from qdash.common.mux_mapping import MuxMapping

        chip_doc = ChipDocument.find_one({"project_id": "test_project", "chip_id": CHIP}).run()
        assert chip_doc is not None
        chip_doc.topology_id = "custom-layout"
        chip_doc.save()
        swapped = MuxMapping.from_groups({0: [1, 0, 2, 3], 1: [4, 5, 6, 7]})
        with patch(
            "qdash.api.services.calibration_run_service.resolve_topology_mux_mapping",
            return_value=swapped,
        ):
            qubex = test_client.post(
                "/calibration-runs/validate",
                headers=auth_headers,
                json={"chip_id": CHIP, "spec": good_spec()},
            ).json()
            fake = test_client.post(
                "/calibration-runs/validate",
                headers=auth_headers,
                json={"chip_id": CHIP, "spec": good_spec(), "backend_name": "qubex_emulator"},
            ).json()

        messages = [p["message"] for p in qubex["problems"] if p["path"] == "backend_name"]
        assert len(messages) == 1
        assert "custom-layout" in messages[0]
        assert "MUX 0 lists qubits [1, 0, 2, 3]" in messages[0]
        assert not any(p["path"] == "backend_name" for p in fake["problems"])

    def test_qid_targets_follow_standalone_semantics(self, test_client, chip, auth_headers):
        from qdash.common.mux_mapping import MuxMapping

        chip_doc = ChipDocument.find_one({"project_id": "test_project", "chip_id": CHIP}).run()
        assert chip_doc is not None
        chip_doc.topology_id = "partial-layout"
        chip_doc.save()
        # Qubits 0-3 share MUX 0, 4-6 are standalone, 7 is not in the topology.
        partial = MuxMapping.from_groups(
            {0: [0, 1, 2, 3]}, known_qids=[str(q) for q in range(7)], topology_id="partial-layout"
        )
        spec = good_spec()
        spec["targets"] = {"qids": ["0", "4", "7"]}
        spec["steps"] = [{"type": "BringUp"}, *spec["steps"]]
        with patch(
            "qdash.api.services.calibration_run_service.resolve_topology_mux_mapping",
            return_value=partial,
        ):
            fake = test_client.post(
                "/calibration-runs/validate",
                headers=auth_headers,
                json={"chip_id": CHIP, "spec": spec, "backend_name": "qubex_emulator"},
            ).json()
            qubex = test_client.post(
                "/calibration-runs/validate",
                headers=auth_headers,
                json={"chip_id": CHIP, "spec": good_spec()},
            ).json()

        problems = {p["path"]: p["message"] for p in fake["problems"]}
        assert "not defined by topology" in problems["targets.qids[2]"]
        assert "targets.qids[1]" not in problems  # standalone is a valid target
        assert "standalone qubits ['4']" in problems["steps[0]"]
        assert not any(path.startswith("steps[") and path != "steps[0]" for path in problems)
        backend = [p["message"] for p in qubex["problems"] if p["path"] == "backend_name"]
        assert len(backend) == 1
        assert "[4, 5, 6] are standalone" in backend[0]

    @pytest.mark.parametrize(
        "targets",
        [{"qids": ["0"]}, {"mux_ids": [0], "exclude_qids": []}],
        ids=["qubit-targets", "mux-targets"],
    )
    def test_configure_all_mux_ids_follow_the_chip_topology(
        self, test_client, chip, auth_headers, targets
    ):
        # The public 16Q template defines MUX 0-3; an explicit step MUX 9 would reach the boxes.
        chip_doc = ChipDocument.find_one({"project_id": "test_project", "chip_id": CHIP}).run()
        assert chip_doc is not None
        chip_doc.topology_id = "square-lattice-mux-16"
        chip_doc.save()
        spec = good_spec()
        spec["targets"] = targets
        spec["steps"] = [{"type": "ConfigureAll", "mux_ids": [1, 9]}, *spec["steps"]]
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        data = response.json()
        assert data["valid"] is False
        problems = {p["path"]: p["message"] for p in data["problems"]}
        assert list(problems) == ["steps[0].mux_ids[1]"]
        assert "MUX 9 is not defined" in problems["steps[0].mux_ids[1]"]
        assert "(defined: 0-3)" in problems["steps[0].mux_ids[1]"]


def test_describe_ids_does_not_expand_sparse_mux_ranges():
    from qdash.api.services.calibration_run_service import _describe_ids

    # A range between these IDs would need about 8 TB; the check compares the span instead.
    assert _describe_ids([0, 10**12]) == "0, 1000000000000"
    assert _describe_ids([4, 5, 6]) == "4-6"
    assert _describe_ids([7]) == "7"


def prefect_gateway_mocks() -> tuple[AsyncMock, AsyncMock]:
    read_deployment = AsyncMock(return_value="deployment-1")
    create_flow_run = AsyncMock(return_value="flow-run-1")
    return read_deployment, create_flow_run


class TestExecute:
    def test_execute_dispatches_the_system_deployment(self, test_client, chip, auth_headers):
        read_deployment, create_flow_run = prefect_gateway_mocks()
        with (
            patch(
                "qdash.api.adapters.prefect.gateway.PrefectGateway.read_deployment_id",
                new=read_deployment,
            ),
            patch(
                "qdash.api.adapters.prefect.gateway.PrefectGateway.create_flow_run",
                new=create_flow_run,
            ),
        ):
            response = test_client.post(
                "/calibration-runs/execute",
                headers=auth_headers,
                json={"chip_id": CHIP, "spec": good_spec()},
            )
        assert response.status_code == 202, response.text
        data = response.json()
        assert data["flow_run_id"] == "flow-run-1"
        assert [step["name"] for step in data["steps"]][-1] == "coherence"

        read_deployment.assert_awaited_once_with("calibration-run/system-calibration-run")
        parameters = create_flow_run.call_args.kwargs["parameters"]
        assert parameters["project_id"] == "test_project"
        assert parameters["username"] == "test_user"
        assert parameters["chip_id"] == CHIP
        assert parameters["flow_name"] == "coarse-then-coherence"
        assert parameters["backend_name"] == "qubex"
        assert parameters["tags"] == []
        # The worker gets the normalized spec, not the raw request body.
        assert parameters["spec"]["steps"][0]["step_id"] == "one_qubit_check"
        assert parameters["spec"]["steps"][2]["execution_mode"] == "auto"
        assert parameters["spec"]["spec_version"] == 4
        assert [call["call_id"] for call in parameters["spec"]["steps"][2]["tasks"]] == [
            "t1_short",
            "t1_long",
            "CheckT2Echo",
        ]

    def test_execute_leaves_an_unnamed_spec_unnamed(self, test_client, chip, auth_headers):
        """An omitted name reaches the worker as omitted, and adds no pipeline tag.

        The scheduled execution is named after the first step, as the worker will
        name that step's execution, not after a default pipeline name.
        """
        read_deployment, create_flow_run = prefect_gateway_mocks()
        spec = good_spec()
        del spec["name"]
        with (
            patch(
                "qdash.api.adapters.prefect.gateway.PrefectGateway.read_deployment_id",
                new=read_deployment,
            ),
            patch(
                "qdash.api.adapters.prefect.gateway.PrefectGateway.create_flow_run",
                new=create_flow_run,
            ),
        ):
            response = test_client.post(
                "/calibration-runs/execute",
                headers=auth_headers,
                json={"chip_id": CHIP, "spec": spec},
            )
        assert response.status_code == 202, response.text
        data = response.json()
        parameters = create_flow_run.call_args.kwargs["parameters"]
        assert parameters["flow_name"] is None
        assert "name" not in parameters["spec"]
        assert parameters["tags"] == []
        execution = ExecutionHistoryDocument.find_one({"execution_id": data["execution_id"]}).run()
        assert execution is not None
        assert execution.name == data["steps"][0]["name"] == "one_qubit_check"
        assert execution.tags == []

    def test_execute_keeps_explicit_name_and_tags(self, test_client, chip, auth_headers):
        """A given name, even 'pipeline', and a caller's own 'pipeline' tag are kept."""
        read_deployment, create_flow_run = prefect_gateway_mocks()
        spec = {**good_spec(), "name": "pipeline", "tags": ["pipeline", "nightly"]}
        with (
            patch(
                "qdash.api.adapters.prefect.gateway.PrefectGateway.read_deployment_id",
                new=read_deployment,
            ),
            patch(
                "qdash.api.adapters.prefect.gateway.PrefectGateway.create_flow_run",
                new=create_flow_run,
            ),
        ):
            response = test_client.post(
                "/calibration-runs/execute",
                headers=auth_headers,
                json={"chip_id": CHIP, "spec": spec},
            )
        assert response.status_code == 202, response.text
        parameters = create_flow_run.call_args.kwargs["parameters"]
        assert parameters["flow_name"] == "pipeline"
        assert parameters["spec"]["name"] == "pipeline"
        assert parameters["tags"] == ["nightly", "pipeline"]
        execution = ExecutionHistoryDocument.find_one(
            {"execution_id": response.json()["execution_id"]}
        ).run()
        assert execution is not None
        assert execution.name == "pipeline"

    def test_execute_rejects_invalid_spec_before_dispatch(self, test_client, chip, auth_headers):
        _, create_flow_run = prefect_gateway_mocks()
        spec = good_spec()
        spec["targets"] = {"qids": ["99"]}
        with patch(
            "qdash.api.adapters.prefect.gateway.PrefectGateway.create_flow_run",
            new=create_flow_run,
        ):
            response = test_client.post(
                "/calibration-runs/execute",
                headers=auth_headers,
                json={"chip_id": CHIP, "spec": spec},
            )
        assert response.status_code == 422
        detail = response.json()["detail"]
        assert detail["problems"][0]["path"] == "targets.qids[0]"
        create_flow_run.assert_not_called()

    @pytest.mark.parametrize(
        "change",
        [{"spec_version": 2}, {"spec_version": 3}, {"steps": [{"type": "TwoQubitCalibration"}]}],
        ids=["version-2", "version-3", "removed-step-type"],
    )
    def test_execute_rejects_a_legacy_spec_before_dispatch(
        self, test_client, chip, auth_headers, change
    ):
        _, create_flow_run = prefect_gateway_mocks()
        with patch(
            "qdash.api.adapters.prefect.gateway.PrefectGateway.create_flow_run",
            new=create_flow_run,
        ):
            response = test_client.post(
                "/calibration-runs/execute",
                headers=auth_headers,
                json={"chip_id": CHIP, "spec": {**good_spec(), **change}},
            )
        assert response.status_code == 422, response.text
        problems = response.json()["detail"]["problems"]
        assert problems[-1] == {"path": "spec_version", "message": spec_changes(change)}
        create_flow_run.assert_not_called()

    def test_execute_without_worker_deployment_is_503(self, test_client, chip, auth_headers):
        unavailable = AsyncMock(side_effect=SystemDeploymentUnavailable("missing"))
        with patch(
            "qdash.api.services.flow.execution.ExecutionCoordinator.read_deployment_id",
            new=unavailable,
        ):
            response = test_client.post(
                "/calibration-runs/execute",
                headers=auth_headers,
                json={"chip_id": CHIP, "spec": good_spec()},
            )
        assert response.status_code == 503

    def test_execute_requires_editor(self, test_client, chip, auth_headers, init_db):
        membership = ProjectMembershipDocument.find_one({"username": "test_user"}).run()
        assert membership is not None
        membership.role = ProjectRole.VIEWER
        membership.save()
        response = test_client.post(
            "/calibration-runs/execute",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": good_spec()},
        )
        assert response.status_code == 403


class TestPreflight:
    """Problems a task would raise before measuring are reported by the dry run."""

    def test_missing_calibration_data_is_a_problem(self, test_client, chip, auth_headers):
        spec = {
            "spec_version": 4,
            "targets": {"qids": ["0", "1"]},
            "steps": [{"type": "OneQubit", "step_id": "t1", "tasks": [{"name": "CheckT1"}]}],
        }
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["valid"] is False
        messages = [p["message"] for p in data["problems"] if p["path"] == "steps[0].tasks[0]"]
        assert any("'rabi_amplitude'" in m and "qubit(s) 0, 1" in m for m in messages), data[
            "problems"
        ]
        assert any("'hpi_amplitude'" in m for m in messages)

    def test_unreadable_task_catalog_fails_closed(self, test_client, chip, auth_headers):
        from fastapi import HTTPException

        from qdash.api.services.task_file_service import TaskFileService

        with patch.object(
            TaskFileService,
            "list_task_info",
            side_effect=HTTPException(status_code=404, detail="Backend directory not found"),
        ):
            response = test_client.post(
                "/calibration-runs/validate",
                headers=auth_headers,
                json={"chip_id": CHIP, "spec": good_spec()},
            )
        assert response.status_code == 200
        data = response.json()
        assert data["valid"] is False
        messages = [p["message"] for p in data["problems"] if p["path"] == "backend_name"]
        assert any("task catalog" in m and "Backend directory not found" in m for m in messages), (
            data["problems"]
        )

    def test_task_readout_duration_must_match_the_session(self, test_client, chip, auth_headers):
        spec = good_spec()
        spec["task_parameters"] = {"CheckT1": {"run": {"readout_duration": 2048}}}
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        assert response.status_code == 200
        problems = {p["path"]: p["message"] for p in response.json()["problems"]}
        assert "session-scoped" in problems["task_parameters.CheckT1.run.readout_duration"]

        spec["default_run_parameters"] = {"readout_duration": 2048}
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        assert response.json()["valid"] is True, response.json()["problems"]

    def test_mux_targets_are_checked_per_qubit(self, test_client, chip, auth_headers):
        qubit = QubitDocument.find_one(
            {"project_id": "test_project", "chip_id": CHIP, "qid": "5"}
        ).run()
        assert qubit is not None
        qubit.set({"data": {}})
        spec = {
            "spec_version": 4,
            "targets": {"mux_ids": [1], "exclude_qids": ["7"]},
            "steps": [{"type": "OneQubit", "tasks": check_1q_tasks()}],
        }
        response = test_client.post(
            "/calibration-runs/validate",
            headers=auth_headers,
            json={"chip_id": CHIP, "spec": spec},
        )
        data = response.json()
        assert data["valid"] is False
        messages = [p["message"] for p in data["problems"] if p["path"] == "steps[0].tasks[0]"]
        assert any("'control_frequency'" in m and "qubit(s) 5" in m for m in messages), data[
            "problems"
        ]
