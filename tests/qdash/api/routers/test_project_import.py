"""Tests for the selective cross-project import endpoints."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from pymongo.database import Database as PyMongoDatabase

from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.chip import ChipDocument
from qdash.dbmodel.coupling import CouplingDocument
from qdash.dbmodel.coupling_history import CouplingHistoryDocument
from qdash.dbmodel.project import ProjectDocument
from qdash.dbmodel.project_import import ProjectImportDocument, ProjectImportLineageDocument
from qdash.dbmodel.project_membership import ProjectMembershipDocument
from qdash.dbmodel.provenance import (
    ActivityDocument,
    ParameterVersionDocument,
    ProvenanceRelationDocument,
)
from qdash.dbmodel.qubit import QubitDocument
from qdash.dbmodel.qubit_history import QubitHistoryDocument
from qdash.dbmodel.user import UserDocument
from qdash.repository.project_import import MongoProjectImportRepository
from qdash.repository.provenance import (
    MongoParameterVersionRepository,
    MongoProvenanceRelationRepository,
    ProvenanceRelationType,
)
from qdash.repository.provenance import parameter_version as parameter_version_module

_MEMBERSHIPS = {
    "src": {"alice": ProjectRole.OWNER, "viewer": ProjectRole.VIEWER},
    "dst": {
        "alice": ProjectRole.EDITOR,
        "viewer": ProjectRole.VIEWER,
        "outsider": ProjectRole.EDITOR,
    },
}


def _param(value: float, unit: str = "GHz", execution_id: str = "exec-1") -> dict[str, Any]:
    return {
        "value": value,
        "unit": unit,
        "error": 0.01,
        "execution_id": execution_id,
        "task_id": "task-1",
        "calibrated_at": "2026-12-01T10:00:00",
    }


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def projects(init_db: PyMongoDatabase[Any]) -> None:
    """Create a source project with one chip and a destination project with none."""
    user_ids: dict[str, str] = {}
    for username in ("alice", "viewer", "outsider"):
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

    for project_id, members in _MEMBERSHIPS.items():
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
            data={"qubit_frequency": _param(frequency), "t1": _param(40.0, "us")},
            system_info=SystemInfoModel(),
        ).insert()
    CouplingDocument(
        project_id="src",
        username="alice",
        chip_id="chipA",
        qid="0-1",
        status="active",
        data={"zx90_gate_fidelity": _param(0.99, "")},
        system_info=SystemInfoModel(),
    ).insert()


def _request(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"source_project_id": "src", "source_chip_id": "chipA"}
    body.update(overrides)
    return body


def _preview(client: TestClient, **overrides: Any) -> dict[str, Any]:
    response = client.post(
        "/projects/dst/imports/preview", headers=_headers("alice-token"), json=_request(**overrides)
    )
    assert response.status_code == 200, response.text
    return response.json()


def _apply(client: TestClient, **overrides: Any) -> dict[str, Any]:
    response = client.post(
        "/projects/dst/imports/apply", headers=_headers("alice-token"), json=_request(**overrides)
    )
    assert response.status_code == 201, response.text
    return response.json()


def _item(
    items: list[dict[str, Any]], target_type: str, qid: str = "", name: str = ""
) -> dict[str, Any]:
    return next(
        item
        for item in items
        if item["target_type"] == target_type
        and item["qid"] == qid
        and item["parameter_name"] == name
    )


def _dst_qubit(qid: str) -> QubitDocument:
    doc = QubitDocument.find_one({"project_id": "dst", "chip_id": "chipA", "qid": qid}).run()
    assert doc is not None
    return doc


@pytest.mark.usefixtures("projects")
def test_preview_classifies_items_in_order_and_writes_nothing(test_client: TestClient) -> None:
    preview = _preview(test_client)

    assert preview["target_chip_exists"] is False
    keys = [(i["target_type"], i["qid"], i["parameter_name"]) for i in preview["items"]]
    assert keys == [
        ("chip", "", ""),
        ("qubit", "0", "qubit_frequency"),
        ("qubit", "0", "t1"),
        ("qubit", "1", "qubit_frequency"),
        ("qubit", "1", "t1"),
        ("qubit", "10", "qubit_frequency"),
        ("qubit", "10", "t1"),
        ("coupling", "0-1", "zx90_gate_fidelity"),
    ]
    assert {item["action"] for item in preview["items"]} == {"import"}
    assert preview["counts"]["import_count"] == 8
    assert ChipDocument.find_one({"project_id": "dst"}).run() is None
    assert QubitDocument.find_one({"project_id": "dst"}).run() is None


@pytest.mark.usefixtures("projects")
def test_apply_imports_into_destination_and_records_audit(test_client: TestClient) -> None:
    result = _apply(test_client)

    assert result["chip_created"] is True
    assert result["actor"] == "alice"
    assert result["counts"]["applied_count"] == 8
    chip = ChipDocument.find_one({"project_id": "dst", "chip_id": "chipA"}).run()
    assert chip is not None
    assert (chip.size, chip.topology_id) == (16, "square-lattice-mux-16")
    assert _dst_qubit("1").data["qubit_frequency"] == _param(5.1)
    coupling = CouplingDocument.find_one({"project_id": "dst", "qid": "0-1"}).run()
    assert coupling is not None
    assert coupling.data["zx90_gate_fidelity"]["value"] == 0.99

    applied = _item(result["items"], "qubit", "0", "qubit_frequency")
    assert applied["outcome"] == "applied"
    assert applied["source_execution_id"] == "exec-1"

    activity = ActivityDocument.find_one({"activity_id": result["provenance_activity_id"]}).run()
    assert activity is not None
    assert (activity.project_id, activity.status) == ("dst", "completed")
    version = ParameterVersionDocument.find_one(
        {"project_id": "dst", "qid": "0", "parameter_name": "qubit_frequency"}
    ).run()
    assert version is not None
    assert version.value == 5.0

    listing = test_client.get("/projects/dst/imports", headers=_headers("viewer-token"))
    assert listing.status_code == 200
    assert [r["import_id"] for r in listing.json()["imports"]] == [result["import_id"]]
    detail = test_client.get(
        f"/projects/dst/imports/{result['import_id']}", headers=_headers("viewer-token")
    )
    assert detail.status_code == 200
    assert len(detail.json()["items"]) == 8


@pytest.mark.usefixtures("projects")
def test_apply_never_modifies_the_source_project(test_client: TestClient) -> None:
    before = {doc.qid: dict(doc.data) for doc in QubitDocument.find({"project_id": "src"}).run()}

    _apply(test_client)
    dst_qubit = _dst_qubit("0")
    dst_qubit.data["qubit_frequency"]["value"] = 4.2
    dst_qubit.save()

    after = {doc.qid: dict(doc.data) for doc in QubitDocument.find({"project_id": "src"}).run()}
    assert after == before
    assert ParameterVersionDocument.find_one({"project_id": "src"}).run() is None


@pytest.mark.usefixtures("projects")
def test_repeated_import_is_idempotent(test_client: TestClient) -> None:
    _apply(test_client)

    second = _apply(test_client)

    assert second["counts"]["applied_count"] == 0
    assert second["counts"]["unchanged_count"] == 8
    assert second["provenance_activity_id"] == ""


@pytest.mark.usefixtures("projects")
def test_repeated_import_pulls_newer_source_values(test_client: TestClient) -> None:
    _apply(test_client)
    source = QubitDocument.find_one({"project_id": "src", "qid": "0"}).run()
    assert source is not None
    source.data["qubit_frequency"] = _param(5.05, execution_id="exec-2")
    source.save()

    preview = _preview(test_client)
    pulled = _item(preview["items"], "qubit", "0", "qubit_frequency")
    assert pulled["action"] == "import"
    assert (pulled["source_value"], pulled["destination_value"]) == (5.05, 5.0)
    assert preview["counts"]["conflict_count"] == 0

    _apply(test_client)
    assert _dst_qubit("0").data["qubit_frequency"]["execution_id"] == "exec-2"


@pytest.mark.usefixtures("projects")
def test_destination_edits_conflict_and_follow_the_policy(test_client: TestClient) -> None:
    _apply(test_client)
    edited = _dst_qubit("0")
    edited.data["qubit_frequency"] = _param(4.9, execution_id="local")
    edited.save()

    preview = _preview(test_client)
    assert _item(preview["items"], "qubit", "0", "qubit_frequency")["action"] == "conflict"

    skipped = _apply(test_client)
    assert _item(skipped["items"], "qubit", "0", "qubit_frequency")["outcome"] == "skipped"
    assert skipped["counts"]["skipped_count"] == 1
    assert _dst_qubit("0").data["qubit_frequency"]["value"] == 4.9

    overwritten = _apply(test_client, conflict_policy="overwrite")
    item = _item(overwritten["items"], "qubit", "0", "qubit_frequency")
    assert (item["action"], item["outcome"]) == ("conflict", "applied")
    assert _dst_qubit("0").data["qubit_frequency"]["value"] == 5.0
    lineage = ProjectImportLineageDocument.find_one(
        {"project_id": "dst", "qid": "0", "parameter_name": "qubit_frequency"}
    ).run()
    assert lineage is not None
    assert lineage.import_id == overwritten["import_id"]


@pytest.mark.usefixtures("projects")
def test_selection_reports_missing_targets_and_parameters(test_client: TestClient) -> None:
    preview = _preview(
        test_client,
        qids=["1", "99"],
        parameter_names=["t1", "t2_echo"],
        include_chip_metadata=False,
        target_chip_id="chipB",
    )

    assert preview["target_chip_id"] == "chipB"
    actions = {
        (i["target_type"], i["qid"], i["parameter_name"]): i["action"] for i in preview["items"]
    }
    assert actions == {
        ("chip", "", ""): "import",
        ("qubit", "1", "t1"): "import",
        ("qubit", "1", "t2_echo"): "missing",
        ("qubit", "99", ""): "missing",
    }


@pytest.mark.usefixtures("projects")
def test_chip_metadata_mismatch_is_a_conflict(test_client: TestClient) -> None:
    ChipDocument(
        project_id="dst", chip_id="chipA", username="alice", size=64, system_info=SystemInfoModel()
    ).insert()

    preview = _preview(test_client, include_parameters=False)
    assert [i["action"] for i in preview["items"]] == ["conflict"]

    _apply(test_client, include_parameters=False)
    chip = ChipDocument.find_one({"project_id": "dst", "chip_id": "chipA"}).run()
    assert chip is not None
    assert chip.size == 64

    _apply(test_client, include_parameters=False, conflict_policy="overwrite")
    chip = ChipDocument.find_one({"project_id": "dst", "chip_id": "chipA"}).run()
    assert chip is not None
    assert (chip.size, chip.topology_id) == (16, "square-lattice-mux-16")


@pytest.mark.usefixtures("projects")
@pytest.mark.parametrize(
    ("token", "path", "body", "status_code"),
    [
        ("viewer-token", "preview", _request(), 403),
        ("viewer-token", "apply", _request(), 403),
        ("outsider-token", "preview", _request(), 404),
        ("outsider-token", "apply", _request(), 404),
        ("alice-token", "apply", _request(source_project_id="dst"), 400),
        ("alice-token", "preview", _request(source_chip_id="nope"), 404),
        ("alice-token", "preview", _request(source_project_id="unknown"), 404),
        ("alice-token", "preview", _request(source_chip_id="../etc"), 422),
    ],
)
def test_import_requires_source_view_and_destination_edit(
    test_client: TestClient, token: str, path: str, body: dict[str, Any], status_code: int
) -> None:
    response = test_client.post(f"/projects/dst/imports/{path}", headers=_headers(token), json=body)

    assert response.status_code == status_code, response.text
    assert QubitDocument.find_one({"project_id": "dst"}).run() is None


@pytest.mark.usefixtures("projects")
def test_unknown_import_record_is_not_found(test_client: TestClient) -> None:
    response = test_client.get("/projects/dst/imports/missing", headers=_headers("alice-token"))

    assert response.status_code == 404


@pytest.mark.usefixtures("projects")
@pytest.mark.parametrize("path", ["preview", "apply"])
def test_inaccessible_and_unknown_source_projects_look_the_same(
    test_client: TestClient, path: str
) -> None:
    """A destination editor cannot tell a hidden source project from a missing one."""
    hidden = test_client.post(
        f"/projects/dst/imports/{path}", headers=_headers("outsider-token"), json=_request()
    )
    unknown = test_client.post(
        f"/projects/dst/imports/{path}",
        headers=_headers("outsider-token"),
        json=_request(source_project_id="no-such-project"),
    )

    assert hidden.status_code == unknown.status_code == 404
    assert hidden.json() == unknown.json() == {"detail": "Source project not found"}


def _set_source_value(qid: str, name: str, value: object) -> None:
    doc = QubitDocument.find_one({"project_id": "src", "qid": qid}).run()
    assert doc is not None
    doc.data[name] = {**_param(5.0), "value": value}
    doc.save()


def _assert_destination_untouched() -> None:
    assert ChipDocument.find_one({"project_id": "dst"}).run() is None
    assert QubitDocument.find_one({"project_id": "dst"}).run() is None
    assert ActivityDocument.find_one({"project_id": "dst"}).run() is None
    assert ProjectImportDocument.find_one({"project_id": "dst"}).run() is None


@pytest.mark.usefixtures("projects")
@pytest.mark.parametrize(
    "value", [float("nan"), float("inf"), float("-inf"), "NaN", "1e9999", True]
)
def test_non_finite_source_values_are_rejected_before_any_write(
    test_client: TestClient, value: object
) -> None:
    _set_source_value("1", "qubit_frequency", value)

    response = test_client.post(
        "/projects/dst/imports/apply", headers=_headers("alice-token"), json=_request()
    )

    assert response.status_code == 422, response.text
    assert "qubit 1 qubit_frequency" in response.json()["detail"]
    _assert_destination_untouched()


@pytest.mark.usefixtures("projects")
def test_zero_and_missing_values_import_as_they_are(test_client: TestClient) -> None:
    _set_source_value("0", "qubit_frequency", 0)
    _set_source_value("1", "qubit_frequency", None)

    _apply(test_client)

    assert _dst_qubit("0").data["qubit_frequency"]["value"] == 0
    assert _dst_qubit("1").data["qubit_frequency"]["value"] is None
    zero = ParameterVersionDocument.find_one(
        {"project_id": "dst", "qid": "0", "parameter_name": "qubit_frequency"}
    ).run()
    assert zero is not None
    assert zero.value == 0


@pytest.mark.usefixtures("projects")
def test_importing_a_missing_value_retires_the_current_version(test_client: TestClient) -> None:
    _apply(test_client)
    _set_source_value("0", "qubit_frequency", None)

    _apply(test_client)

    current = ParameterVersionDocument.find_one(
        {
            "project_id": "dst",
            "qid": "0",
            "parameter_name": "qubit_frequency",
            "valid_until": None,
        }
    ).run()
    assert current is None
    assert _dst_qubit("0").data["qubit_frequency"]["value"] is None


def _fail(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("storage down")


@pytest.mark.usefixtures("projects")
@pytest.mark.parametrize(
    ("target", "method"),
    [
        (MongoProjectImportRepository, "save_lineage"),
        (MongoParameterVersionRepository, "create_version"),
    ],
)
def test_failure_after_writes_is_audited_and_marks_the_activity_failed(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch, target: type, method: str
) -> None:
    monkeypatch.setattr(target, method, _fail)

    response = test_client.post(
        "/projects/dst/imports/apply", headers=_headers("alice-token"), json=_request()
    )

    assert response.status_code == 500
    assert response.json()["code"] == "project_import_failed"
    record = ProjectImportDocument.find_one({"project_id": "dst"}).run()
    assert record is not None
    assert record.status == "failed"
    written = [item for item in record.items if item.target_type == "qubit"]
    assert [(item.qid, item.outcome) for item in written] == [
        ("0", "applied"),
        ("0", "applied"),
    ]
    assert _dst_qubit("0").data["qubit_frequency"]["value"] == 5.0
    activity = ActivityDocument.find_one({"activity_id": record.provenance_activity_id}).run()
    assert activity is not None
    assert activity.status == "failed"
    listing = test_client.get("/projects/dst/imports", headers=_headers("alice-token")).json()
    assert listing["imports"][0]["status"] == "failed"


_ALL_PARAMETERS = [
    ("qubit", "0", "qubit_frequency", 5.0),
    ("qubit", "0", "t1", 40.0),
    ("qubit", "1", "qubit_frequency", 5.1),
    ("qubit", "1", "t1", 40.0),
    ("qubit", "10", "qubit_frequency", 5.2),
    ("qubit", "10", "t1", 40.0),
    ("coupling", "0-1", "zx90_gate_fidelity", 0.99),
]


def _assert_lineage_and_provenance_complete() -> None:
    for target_type, qid, name, value in _ALL_PARAMETERS:
        lineage = ProjectImportLineageDocument.find_one(
            {"project_id": "dst", "target_type": target_type, "qid": qid, "parameter_name": name}
        ).run()
        assert lineage is not None, (qid, name)
        assert (lineage.source_project_id, lineage.source_chip_id) == ("src", "chipA")
        current = ParameterVersionDocument.find_one(
            {"project_id": "dst", "qid": qid, "parameter_name": name, "valid_until": None}
        ).run()
        assert current is not None, (qid, name)
        assert current.value == value


@pytest.mark.usefixtures("projects")
@pytest.mark.parametrize(
    ("target", "method"),
    [
        (MongoProjectImportRepository, "save_lineage"),
        (MongoParameterVersionRepository, "create_version"),
    ],
)
def test_retry_after_a_failed_import_repairs_lineage_and_provenance(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch, target: type, method: str
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(target, method, _fail)
        failed = test_client.post(
            "/projects/dst/imports/apply", headers=_headers("alice-token"), json=_request()
        )
    assert failed.status_code == 500
    # The written values now match the source, so the retry sees them as unchanged.
    preview = _preview(test_client)
    assert _item(preview["items"], "qubit", "0", "qubit_frequency")["action"] == "unchanged"

    retry = _apply(test_client)

    _assert_lineage_and_provenance_complete()
    repaired = _item(retry["items"], "qubit", "0", "qubit_frequency")
    assert (repaired["action"], repaired["outcome"]) == ("unchanged", "applied")
    assert retry["provenance_activity_id"] != ""

    settled = _apply(test_client)
    assert settled["counts"]["applied_count"] == 0
    assert settled["provenance_activity_id"] == ""


@pytest.mark.usefixtures("projects")
@pytest.mark.parametrize(
    ("history", "target_type", "qid"),
    [(QubitHistoryDocument, "qubit", "0"), (CouplingHistoryDocument, "coupling", "0-1")],
)
def test_history_failure_still_audits_the_stored_parameters(
    test_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    history: type[QubitHistoryDocument] | type[CouplingHistoryDocument],
    target_type: str,
    qid: str,
) -> None:
    monkeypatch.setattr(history, "create_history", _fail)

    response = test_client.post(
        "/projects/dst/imports/apply", headers=_headers("alice-token"), json=_request()
    )

    assert response.status_code == 500
    document = QubitDocument if target_type == "qubit" else CouplingDocument
    stored = document.find_one({"project_id": "dst", "qid": qid}).run()
    assert stored is not None
    record = ProjectImportDocument.find_one({"project_id": "dst"}).run()
    assert record is not None
    assert record.status == "failed"
    audited = {
        item.parameter_name
        for item in record.items
        if item.target_type == target_type and item.qid == qid and item.outcome == "applied"
    }
    assert audited == set(stored.data)

    monkeypatch.undo()
    _apply(test_client)

    snapshot = history.find_one({"project_id": "dst", "qid": qid}).run()
    assert snapshot is not None
    assert set(snapshot.data) == set(stored.data)
    assert snapshot.status == "active"


@pytest.mark.usefixtures("projects")
@pytest.mark.parametrize(
    ("field", "changed", "version_field"),
    [("unit", "MHz", "unit"), ("error", 0.5, "error")],
)
def test_retry_repairs_provenance_when_only_unit_or_error_changed(
    test_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    changed: object,
    version_field: str,
) -> None:
    _apply(test_client)
    source = QubitDocument.find_one({"project_id": "src", "qid": "0"}).run()
    assert source is not None
    source.data["qubit_frequency"] = {**source.data["qubit_frequency"], field: changed}
    source.save()
    with monkeypatch.context() as patch:
        patch.setattr(MongoParameterVersionRepository, "create_version", _fail)
        failed = test_client.post(
            "/projects/dst/imports/apply", headers=_headers("alice-token"), json=_request()
        )
    assert failed.status_code == 500

    _apply(test_client)

    current = ParameterVersionDocument.find_one(
        {"project_id": "dst", "qid": "0", "parameter_name": "qubit_frequency", "valid_until": None}
    ).run()
    assert current is not None
    assert current.value == 5.0
    assert getattr(current, version_field) == changed


@pytest.mark.usefixtures("projects")
def test_identical_values_from_another_source_keep_the_original_lineage(
    test_client: TestClient,
) -> None:
    alice = UserDocument.find_one({"username": "alice"}).run()
    assert alice is not None
    assert alice.user_id is not None
    ProjectDocument(
        project_id="src2", name="src2", owner_user_id=alice.user_id, owner_username="alice"
    ).insert()
    ChipDocument(
        project_id="src2",
        chip_id="chipA",
        username="alice",
        size=16,
        topology_id="square-lattice-mux-16",
        system_info=SystemInfoModel(),
    ).insert()
    for document in (QubitDocument, CouplingDocument):
        for doc in document.find({"project_id": "src"}).run():
            doc.id = None
            doc.project_id = "src2"
            doc.insert()
    first = _apply(test_client)

    second = _apply(test_client, source_project_id="src2")

    assert second["counts"]["applied_count"] == 0
    assert second["counts"]["unchanged_count"] == 8
    assert second["provenance_activity_id"] == ""
    lineages = list(ProjectImportLineageDocument.find({"project_id": "dst"}).run())
    assert len(lineages) == 7
    assert {(doc.source_project_id, doc.import_id) for doc in lineages} == {
        ("src", first["import_id"])
    }


@pytest.mark.usefixtures("projects")
def test_responses_carry_utc_timestamps(test_client: TestClient) -> None:
    preview = _preview(test_client)
    assert _item(preview["items"], "qubit", "0", "t1")["source_calibrated_at"].endswith(
        ("Z", "+00:00")
    )
    _apply(test_client)

    listing = test_client.get("/projects/dst/imports", headers=_headers("alice-token")).json()

    assert listing["imports"][0]["imported_at"].endswith(("Z", "+00:00"))


@pytest.mark.usefixtures("projects")
def test_request_must_select_metadata_or_parameters(test_client: TestClient) -> None:
    response = test_client.post(
        "/projects/dst/imports/apply",
        headers=_headers("alice-token"),
        json=_request(include_chip_metadata=False, include_parameters=False),
    )

    assert response.status_code == 422
    _assert_destination_untouched()


@pytest.mark.usefixtures("projects")
def test_skip_keeps_destination_edits_made_after_the_plan(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _apply(test_client)
    _set_source_value("0", "qubit_frequency", 5.05)
    write = MongoProjectImportRepository.write_parameters

    def racing_write(self: MongoProjectImportRepository, **kwargs: Any) -> set[str]:
        if kwargs["qid"] == "0":
            QubitDocument.get_collection().update_one(
                {"project_id": "dst", "qid": "0"},
                {
                    "$set": {
                        "data.qubit_frequency": _param(4.9, execution_id="local"),
                        "data.local_only": _param(1.0),
                    }
                },
            )
        return write(self, **kwargs)

    monkeypatch.setattr(MongoProjectImportRepository, "write_parameters", racing_write)

    result = _apply(test_client)

    stored = _dst_qubit("0").data
    assert stored["qubit_frequency"]["execution_id"] == "local"
    assert stored["local_only"]["value"] == 1.0
    kept = _item(result["items"], "qubit", "0", "qubit_frequency")
    assert (kept["action"], kept["outcome"]) == ("conflict", "skipped")
    lineage = ProjectImportLineageDocument.find_one(
        {"project_id": "dst", "qid": "0", "parameter_name": "qubit_frequency"}
    ).run()
    assert lineage is not None
    assert lineage.import_id != result["import_id"]


@pytest.mark.usefixtures("projects")
def test_import_keeps_unselected_parameters_written_concurrently(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _apply(test_client)
    _set_source_value("0", "qubit_frequency", 5.05)
    write = MongoProjectImportRepository.write_parameters

    def racing_write(self: MongoProjectImportRepository, **kwargs: Any) -> set[str]:
        QubitDocument.get_collection().update_one(
            {"project_id": "dst", "qid": "0"}, {"$set": {"data.local_only": _param(1.0)}}
        )
        return write(self, **kwargs)

    monkeypatch.setattr(MongoProjectImportRepository, "write_parameters", racing_write)

    _apply(test_client, conflict_policy="overwrite")

    stored = _dst_qubit("0").data
    assert stored["qubit_frequency"]["value"] == 5.05
    assert stored["local_only"]["value"] == 1.0


@pytest.mark.usefixtures("projects")
def test_chip_removed_after_the_plan_fails_the_import(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    ChipDocument(
        project_id="dst", chip_id="chipA", username="alice", size=64, system_info=SystemInfoModel()
    ).insert()
    monkeypatch.setattr(
        MongoProjectImportRepository, "update_chip_metadata", lambda *_a, **_k: False
    )

    response = test_client.post(
        "/projects/dst/imports/apply",
        headers=_headers("alice-token"),
        json=_request(include_parameters=False, conflict_policy="overwrite"),
    )

    assert response.status_code == 409
    record = ProjectImportDocument.find_one({"project_id": "dst"}).run()
    assert record is not None
    assert record.status == "failed"
    assert all(item.outcome != "applied" for item in record.items)


@pytest.mark.usefixtures("projects")
def test_chip_created_concurrently_at_insert_is_a_conflict(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    insert = ChipDocument.insert

    def racing_insert(self: ChipDocument) -> ChipDocument:
        # Another request inserts the same chip after the repository's existence check.
        ChipDocument.get_collection().insert_one(
            {"project_id": self.project_id, "chip_id": self.chip_id, "username": "bob"}
        )
        return insert(self)

    monkeypatch.setattr(ChipDocument, "insert", racing_insert)

    response = test_client.post(
        "/projects/dst/imports/apply", headers=_headers("alice-token"), json=_request()
    )

    assert response.status_code == 409
    record = ProjectImportDocument.find_one({"project_id": "dst"}).run()
    assert record is not None
    assert record.status == "failed"
    assert all(item.outcome != "applied" for item in record.items)
    assert QubitDocument.find_one({"project_id": "dst"}).run() is None


@pytest.mark.usefixtures("projects")
@pytest.mark.parametrize(
    ("history", "target_type", "qid", "selection"),
    [
        (QubitHistoryDocument, "qubit", "0", {"qids": ["0"]}),
        (CouplingHistoryDocument, "coupling", "0-1", {"coupling_ids": ["0-1"]}),
    ],
)
def test_repeated_history_failure_stays_retryable(
    test_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    history: type[QubitHistoryDocument] | type[CouplingHistoryDocument],
    target_type: str,
    qid: str,
    selection: dict[str, list[str]],
) -> None:
    # Selecting one target makes the second attempt a pure repair, so its history failure
    # happens inside the repair rather than while writing another target.
    with monkeypatch.context() as patch:
        patch.setattr(history, "create_history", _fail)
        for _ in range(2):
            failed = test_client.post(
                "/projects/dst/imports/apply",
                headers=_headers("alice-token"),
                json=_request(**selection),
            )
            assert failed.status_code == 500
    assert history.find_one({"project_id": "dst", "qid": qid}).run() is None

    retry = _apply(test_client, **selection)

    document = QubitDocument if target_type == "qubit" else CouplingDocument
    stored = document.find_one({"project_id": "dst", "qid": qid}).run()
    assert stored is not None
    snapshot = history.find_one({"project_id": "dst", "qid": qid}).run()
    assert snapshot is not None
    assert snapshot.status == stored.status == "active"
    assert {name: param["value"] for name, param in snapshot.data.items()} == {
        name: param["value"] for name, param in stored.data.items()
    }
    assert any(
        item["target_type"] == target_type and item["outcome"] == "applied"
        for item in retry["items"]
    )


@pytest.mark.usefixtures("projects")
def test_history_snapshots_keep_the_target_status(test_client: TestClient) -> None:
    _apply(test_client)

    qubit = QubitHistoryDocument.find_one({"project_id": "dst", "qid": "0"}).run()
    coupling = CouplingHistoryDocument.find_one({"project_id": "dst", "qid": "0-1"}).run()

    assert qubit is not None
    assert coupling is not None
    assert (qubit.status, coupling.status) == ("active", "active")


def _current_versions(qid: str, name: str) -> list[ParameterVersionDocument]:
    return list(
        ParameterVersionDocument.find(
            {"project_id": "dst", "qid": qid, "parameter_name": name, "valid_until": None}
        ).run()
    )


@pytest.mark.usefixtures("projects")
@pytest.mark.parametrize("stale_last", [False, True])
def test_retry_retires_a_version_a_failed_supersede_left_current(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch, stale_last: bool
) -> None:
    _apply(test_client)
    _set_source_value("0", "qubit_frequency", 5.05)
    with monkeypatch.context() as patch:
        patch.setattr(parameter_version_module, "_supersede_older_versions", _fail)
        failed = test_client.post(
            "/projects/dst/imports/apply", headers=_headers("alice-token"), json=_request()
        )
    assert failed.status_code == 500
    record = ProjectImportDocument.find_one({"project_id": "dst", "status": "failed"}).run()
    assert record is not None
    duplicates = _current_versions("0", "qubit_frequency")
    assert sorted(version.value for version in duplicates) == [5.0, 5.05]
    # Leave the duplicate as the only gap: link the new version as a full write would.
    new = next(version for version in duplicates if version.value == 5.05)
    MongoProvenanceRelationRepository().create_relation(
        relation_type=ProvenanceRelationType.GENERATED_BY,
        source_type="entity",
        source_id=new.entity_id,
        target_type="activity",
        target_id=record.provenance_activity_id,
        project_id="dst",
    )
    if stale_last:
        stale = next(version for version in duplicates if version.value == 5.0)
        stale.delete()
        stale.id = None
        stale.insert()

    _apply(test_client)

    current = _current_versions("0", "qubit_frequency")
    assert [version.value for version in current] == [5.05]


@pytest.mark.usefixtures("projects")
def test_retry_links_a_version_whose_generation_relation_failed(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(MongoProvenanceRelationRepository, "create_relation", _fail)
        failed = test_client.post(
            "/projects/dst/imports/apply", headers=_headers("alice-token"), json=_request()
        )
    assert failed.status_code == 500

    _apply(test_client)

    [current] = _current_versions("0", "qubit_frequency")
    relation = ProvenanceRelationDocument.find_one(
        {"project_id": "dst", "source_id": current.entity_id, "relation_type": "wasGeneratedBy"}
    ).run()
    assert relation is not None
