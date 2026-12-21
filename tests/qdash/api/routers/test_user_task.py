"""Tests for the project-defined task endpoints and their task catalog entries."""

from __future__ import annotations

import textwrap
from typing import Any

import pytest

from qdash.api.schemas.task_file import TaskInfo
from qdash.api.services.catalog_task_run import resolve_catalog_task
from qdash.api.services.task_file_service import TaskFileService
from qdash.datamodel.project import ProjectRole
from tests.qdash.api.routers.test_dashboard import _create_project_member, _create_project_owner

BACKEND = "qubex"


def task_source(task_name: str = "LabProbe", *, shots: int = 128, extra: str = "") -> str:
    return textwrap.dedent(
        f'''
        from qdash.plugin_sdk import BaseTask, RunParameterModel, TaskDocumentation


        class {task_name}(BaseTask):
            """Probe the lab setup."""

            name = "{task_name}"
            task_type = "qubit"
            documentation = TaskDocumentation(description="Probe the lab setup.")
            run_parameters = {{
                "shots": RunParameterModel(unit="a.u.", value_type="int", value={shots}),
            }}
            output_parameters = {{"probe_signal": None}}
        {extra}
        '''
    )


@pytest.fixture
def users(init_db: None) -> dict[str, dict[str, str]]:
    return {
        "owner": _create_project_owner(),
        "editor": _create_project_member(username="task_editor"),
        "viewer": _create_project_member(username="task_viewer", role=ProjectRole.VIEWER),
    }


def _create(client: Any, headers: dict[str, str], **body: Any) -> dict[str, Any]:
    response = client.post(
        "/user-tasks", json={"backend": BACKEND, "source": task_source(), **body}, headers=headers
    )
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


def _catalog(client: Any, headers: dict[str, str]) -> dict[str, dict[str, Any]]:
    response = client.get("/task-files/tasks", params={"backend": BACKEND}, headers=headers)
    assert response.status_code == 200, response.text
    return {task["name"]: task for task in response.json()["tasks"]}


def test_editor_registers_a_task_with_its_metadata(test_client: Any, users: Any) -> None:
    created = _create(test_client, users["editor"])

    assert created["task_name"] == "LabProbe"
    assert created["class_name"] == "LabProbe"
    assert created["revision"] == 1
    assert created["enabled"] is True
    assert created["created_by"] == "task_editor"
    assert created["task_type"] == "qubit"
    assert created["description"] == "Probe the lab setup."
    assert created["run_parameters"]["shots"]["value"] == 128
    assert created["output_parameters"] == ["probe_signal"]
    assert created["source"] == task_source()


def test_viewers_read_but_cannot_register(test_client: Any, users: Any) -> None:
    _create(test_client, users["owner"])

    listed = test_client.get("/user-tasks", headers=users["viewer"])
    detail = test_client.get(f"/user-tasks/{BACKEND}/LabProbe", headers=users["viewer"])
    denied = test_client.post(
        "/user-tasks",
        json={"backend": BACKEND, "source": task_source("Other")},
        headers=users["viewer"],
    )

    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert listed.json()["tasks"][0]["task_name"] == "LabProbe"
    assert "source" not in listed.json()["tasks"][0]
    assert detail.json()["source"] == task_source()
    assert denied.status_code == 403


@pytest.mark.parametrize(
    ("body", "status", "detail"),
    [
        ({"source": "class Broken(:\n"}, 422, "line 1: Invalid Python syntax"),
        ({"source": "x = 1\n"}, 422, "declares no task"),
        ({"task_name": "Renamed"}, 422, 'registered as "Renamed"'),
        ({"backend": "unknown"}, 400, "Unknown backend 'unknown'"),
        (
            {"source": task_source("CheckRabi")},
            409,
            "already installed for backend 'qubex'",
        ),
    ],
)
def test_invalid_registrations_are_refused(
    test_client: Any, users: Any, body: dict[str, Any], status: int, detail: str
) -> None:
    response = test_client.post(
        "/user-tasks",
        json={"backend": BACKEND, "source": task_source(), **body},
        headers=users["editor"],
    )

    assert response.status_code == status, response.text
    assert detail in response.json()["detail"]
    assert test_client.get("/user-tasks", headers=users["owner"]).json()["total"] == 0


def test_a_name_is_registered_once_per_project(test_client: Any, users: Any) -> None:
    _create(test_client, users["editor"])

    duplicate = test_client.post(
        "/user-tasks", json={"backend": BACKEND, "source": task_source()}, headers=users["owner"]
    )

    assert duplicate.status_code == 409


def test_validate_reports_problems_without_storing(test_client: Any, users: Any) -> None:
    valid = test_client.post(
        "/user-tasks/validate",
        json={"backend": BACKEND, "source": task_source()},
        headers=users["editor"],
    )
    invalid = test_client.post(
        "/user-tasks/validate",
        json={"backend": BACKEND, "source": "class Broken(:\n"},
        headers=users["editor"],
    )

    assert valid.json()["ok"] is True
    assert valid.json()["task"]["file_path"] == "user-tasks/qubex/LabProbe.py"
    assert invalid.json() == {
        "ok": False,
        "task": None,
        "problems": [{"message": "Invalid Python syntax: invalid syntax", "line": 1, "column": 14}],
    }
    assert test_client.get("/user-tasks", headers=users["owner"]).json()["total"] == 0


def test_a_source_change_is_the_next_revision(test_client: Any, users: Any) -> None:
    _create(test_client, users["editor"])

    updated = test_client.patch(
        f"/user-tasks/{BACKEND}/LabProbe",
        json={"source": task_source(shots=256), "expected_revision": 1},
        headers=users["owner"],
    )
    stale = test_client.patch(
        f"/user-tasks/{BACKEND}/LabProbe",
        json={"source": task_source(shots=512), "expected_revision": 1},
        headers=users["owner"],
    )
    renamed = test_client.patch(
        f"/user-tasks/{BACKEND}/LabProbe",
        json={"source": task_source("Renamed")},
        headers=users["owner"],
    )

    assert updated.status_code == 200, updated.text
    assert updated.json()["revision"] == 2
    assert updated.json()["updated_by"] == "dash_owner"
    assert updated.json()["run_parameters"]["shots"]["value"] == 256
    assert stale.status_code == 409
    assert renamed.status_code == 422
    assert (
        test_client.get(f"/user-tasks/{BACKEND}/LabProbe", headers=users["owner"]).json()[
            "revision"
        ]
        == 2
    )


def test_enabled_tasks_join_their_project_catalog_only(test_client: Any, users: Any) -> None:
    _create(test_client, users["editor"])
    other_project = _create_project_owner(project_id="other_project", username="other_owner")

    listed = _catalog(test_client, users["viewer"])

    assert listed["LabProbe"]["origin"] == "project"
    assert listed["LabProbe"]["file_path"] == "user-tasks/qubex/LabProbe.py"
    assert listed["LabProbe"]["run_parameters"]["shots"]["value"] == 128
    assert listed["CheckRabi"]["origin"] == "installed"
    assert "LabProbe" not in _catalog(test_client, other_project)

    disabled = test_client.patch(
        f"/user-tasks/{BACKEND}/LabProbe", json={"enabled": False}, headers=users["editor"]
    )

    assert disabled.json()["enabled"] is False
    assert disabled.json()["revision"] == 1
    assert "LabProbe" not in _catalog(test_client, users["viewer"])


def test_delete_removes_the_task(test_client: Any, users: Any) -> None:
    _create(test_client, users["editor"])

    denied = test_client.delete(f"/user-tasks/{BACKEND}/LabProbe", headers=users["viewer"])
    deleted = test_client.delete(f"/user-tasks/{BACKEND}/LabProbe", headers=users["editor"])
    missing = test_client.get(f"/user-tasks/{BACKEND}/LabProbe", headers=users["editor"])

    assert denied.status_code == 403
    assert deleted.status_code == 200
    assert missing.status_code == 404
    assert "LabProbe" not in _catalog(test_client, users["editor"])


def test_tasks_are_isolated_per_project(test_client: Any, users: Any) -> None:
    _create(test_client, users["editor"])
    other_project = _create_project_owner(project_id="other_project", username="other_owner")

    assert test_client.get("/user-tasks", headers=other_project).json()["total"] == 0
    assert (
        test_client.get(f"/user-tasks/{BACKEND}/LabProbe", headers=other_project).status_code == 404
    )
    assert _create(test_client, other_project)["revision"] == 1


def test_quick_run_resolves_project_tasks() -> None:
    project_task = TaskInfo(name="LabProbe", class_name="LabProbe", file_path="x", origin="project")
    calls: list[str] = []

    def project_tasks(backend: str) -> list[TaskInfo]:
        calls.append(backend)
        return [project_task]

    task, backend = resolve_catalog_task(
        TaskFileService(), "LabProbe", BACKEND, project_tasks=project_tasks
    )

    assert (task, backend, calls) == (project_task, BACKEND, [BACKEND])
