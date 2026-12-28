"""Shared setup and request helpers for the cross-project import endpoint tests."""

from typing import Any

from fastapi.testclient import TestClient

from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_import import ProjectImportDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.dbmodel.provenance.provenance import ActivityDocument

MEMBERSHIPS = {
    "src": {"alice": ProjectRole.OWNER, "viewer": ProjectRole.VIEWER},
    "dst": {
        "alice": ProjectRole.EDITOR,
        "viewer": ProjectRole.VIEWER,
        "outsider": ProjectRole.EDITOR,
        "watcher": ProjectRole.VIEWER,
    },
}


def param(value: float, unit: str = "GHz", execution_id: str = "exec-1") -> dict[str, Any]:
    return {
        "value": value,
        "unit": unit,
        "error": 0.01,
        "execution_id": execution_id,
        "task_id": "task-1",
        "calibrated_at": "2026-12-01T10:00:00",
    }


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def seed_projects() -> None:
    """Create a source project with one chip and a destination project with none."""
    user_ids: dict[str, str] = {}
    for username in ("alice", "viewer", "outsider", "watcher"):
        user = UserDocument(
            username=username,
            hashed_password="hashed",
            access_token=f"{username}-token",
            default_project_id="dst",
            system_info=SystemInfoModel(),
        )
        user.insert()
        assert user.user_id is not None
        user_ids[username] = user.user_id

    for project_id, members in MEMBERSHIPS.items():
        owner = "alice" if project_id == "src" else "outsider"
        ProjectDocument(
            project_id=project_id,
            name=project_id,
            owner_user_id=user_ids[owner],
            owner_username=owner,
        ).insert()
        for username, role in members.items():
            ProjectMembershipDocument(
                project_id=project_id,
                user_id=user_ids[username],
                username=username,
                role=role,
                status="active",
            ).insert()

    ChipDocument(
        project_id="src",
        chip_id="chipA",
        username="alice",
        size=16,
        topology_id="square-lattice-mux-16",
        system_info=SystemInfoModel(),
    ).insert()
    for qid, frequency in (("0", 5.0), ("1", 5.1), ("10", 5.2)):
        QubitDocument(
            project_id="src",
            username="alice",
            chip_id="chipA",
            qid=qid,
            status="active",
            data={"qubit_frequency": param(frequency), "t1": param(40.0, "us")},
            system_info=SystemInfoModel(),
        ).insert()
    CouplingDocument(
        project_id="src",
        username="alice",
        chip_id="chipA",
        qid="0-1",
        status="active",
        data={"zx90_gate_fidelity": param(0.99, "")},
        system_info=SystemInfoModel(),
    ).insert()


def body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"source_project_id": "src", "source_chip_id": "chipA"}
    body.update(overrides)
    return body


def post_preview(client: TestClient, **overrides: Any) -> dict[str, Any]:
    response = client.post(
        "/projects/dst/imports/preview", headers=auth("alice-token"), json=body(**overrides)
    )
    assert response.status_code == 200, response.text
    return response.json()


def post_apply(client: TestClient, **overrides: Any) -> dict[str, Any]:
    response = client.post(
        "/projects/dst/imports/apply", headers=auth("alice-token"), json=body(**overrides)
    )
    assert response.status_code == 201, response.text
    return response.json()


def find_item(
    items: list[dict[str, Any]], target_type: str, qid: str = "", name: str = ""
) -> dict[str, Any]:
    return next(
        item
        for item in items
        if item["target_type"] == target_type
        and item["qid"] == qid
        and item["parameter_name"] == name
    )


def dst_qubit(qid: str) -> QubitDocument:
    doc = QubitDocument.find_one({"project_id": "dst", "chip_id": "chipA", "qid": qid}).run()
    assert doc is not None
    return doc


def set_source_value(qid: str, name: str, value: object) -> None:
    doc = QubitDocument.find_one({"project_id": "src", "qid": qid}).run()
    assert doc is not None
    doc.data[name] = {**param(5.0), "value": value}
    doc.save()


def assert_destination_untouched() -> None:
    assert ChipDocument.find_one({"project_id": "dst"}).run() is None
    assert QubitDocument.find_one({"project_id": "dst"}).run() is None
    assert ActivityDocument.find_one({"project_id": "dst"}).run() is None
    assert ProjectImportDocument.find_one({"project_id": "dst"}).run() is None
