"""Tests for exporting calibration archives and importing them into another deployment."""

from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import mongomock
import pytest
from fastapi.testclient import TestClient
from pymongo.database import Database as PyMongoDatabase

from qdash.api.db.session import set_test_client
from qdash.api.services.project_import import archive as archive_module
from qdash.api.services.project_import import service as service_module
from qdash.api.services.project_import import staging as staging_module
from qdash.api.services.project_import.provenance import ImportProvenance
from qdash.common.utils.datetime import now
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.dbmodel.identity.project_import import (
    ProjectImportDocument,
    ProjectImportLineageDocument,
    ProjectImportLockDocument,
)
from qdash.dbmodel.provenance.provenance import (
    ActivityDocument,
    ParameterVersionDocument,
    ProvenanceRelationDocument,
)
from qdash.repository.deployment import MongoDeploymentRepository
from qdash.repository.project_import import MongoProjectImportRepository
from qdash.repository.provenance import MongoParameterVersionRepository
from tests.conftest import _patched_create_indexes
from tests.qdash.api._calibration_archives import (
    altered,
    apply,
    export,
    import_archive,
    read_members,
    repreview,
    upload,
)
from tests.qdash.api.routers._project_import import (
    assert_destination_untouched,
    auth,
    dst_qubit,
    find_item,
    param,
    post_apply,
    seed_projects,
    set_source_value,
)

SwitchDeployment = Callable[[], None]


@pytest.fixture(autouse=True)
def calib_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))
    return tmp_path


@pytest.fixture
def projects(init_db: PyMongoDatabase[Any]) -> None:
    """Create a source project with one chip and a destination project with none."""
    seed_projects()


@pytest.fixture
def other_deployment(
    projects: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[SwitchDeployment, None, None]:
    """Switch the API to a second deployment: its own database and calibration directory.

    It has the same project IDs and users, as two deployments may.
    """
    with patch.object(mongomock.Collection, "create_indexes", _patched_create_indexes):

        def switch() -> None:
            set_test_client(mongomock.MongoClient(), db_name="qdash_other")
            monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path / "other"))
            seed_projects()

        yield switch


def _staged_files(root: Path, project: str = "dst") -> list[Path]:
    return sorted((root / "projects" / project / "import-staging").glob("*"))


def _set_destination(qid: str, name: str, value: float) -> None:
    QubitDocument.get_collection().update_one(
        {"project_id": "dst", "qid": qid}, {"$set": {f"data.{name}": param(value)}}
    )


def _staged(preview: dict[str, Any]) -> dict[str, str]:
    """What an import request needs to name a previewed archive."""
    return {"archive_id": preview["archive_id"], "preview_token": preview["preview_token"]}


def _record_source_version(value: float) -> str:
    return (
        MongoParameterVersionRepository()
        .create_version(
            parameter_name="qubit_frequency",
            qid="0",
            value=value,
            execution_id="exec-1",
            task_id="task-1",
            project_id="src",
            task_name="CheckFreq",
            chip_id="chipA",
            unit="GHz",
        )
        .entity_id
    )


def test_round_trip_into_an_independent_deployment(
    test_client: TestClient, other_deployment: SwitchDeployment
) -> None:
    entity_id = _record_source_version(5.0)
    content = export(test_client)
    exported_namespace = MongoDeploymentRepository().namespace()
    other_deployment()
    # The other deployment has a project "src" too; its data must not be consulted.
    set_source_value("0", "qubit_frequency", 9.9)

    result = import_archive(test_client, content)

    assert MongoDeploymentRepository().namespace() != exported_namespace
    assert result["source_kind"] == "archive"
    assert result["source_namespace"] == exported_namespace
    assert (result["source_project_id"], result["source_chip_id"]) == ("src", "chipA")
    assert result["archive_digest"]
    assert result["exported_at"].endswith("Z")
    assert result["counts"]["applied_count"] == 8
    item = find_item(result["items"], "qubit", "0", "qubit_frequency")
    assert item["source_entity_id"] == entity_id
    assert item["source_execution_id"] == "exec-1"
    assert item["source_calibrated_at"] == "2026-12-01T10:00:00Z"
    stored = dst_qubit("0").data["qubit_frequency"]
    assert stored == {**param(5.0), "calibrated_at": "2026-12-01T10:00:00+00:00"}
    chip = ChipDocument.find_one({"project_id": "dst", "chip_id": "chipA"}).run()
    assert chip is not None
    assert (chip.size, chip.topology_id, chip.username) == (16, "square-lattice-mux-16", "alice")
    assert QubitDocument.find({"project_id": "dst"}).count() == 16
    coupling = CouplingDocument.find_one({"project_id": "dst", "qid": "0-1"}).run()
    assert coupling is not None
    assert coupling.data["zx90_gate_fidelity"]["value"] == 0.99
    versions = ParameterVersionDocument.find({"project_id": "dst"}).run()
    assert len(versions) == 7
    assert entity_id not in {version.entity_id for version in versions}
    assert ActivityDocument.find({"project_id": "dst"}).count() == 1


@pytest.mark.usefixtures("projects")
def test_export_is_read_only_and_carries_only_allowlisted_fields(
    test_client: TestClient,
) -> None:
    QubitDocument.get_collection().update_one(
        {"project_id": "src", "qid": "0"}, {"$set": {"data.t1.backend_secret": "hidden"}}
    )
    before = list(QubitDocument.get_collection().find({"project_id": "src"}))

    response = test_client.post(
        "/projects/src/exports/calibration",
        headers=auth("viewer-token"),
        json={"chip_id": "chipA"},
    )

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"] == 'attachment; filename="chipA.qdash.zip"'
    manifest, calibration = read_members(response.content)
    assert manifest["format"] == "qdash-calibration-snapshot"
    assert manifest["format_version"] == 1
    assert "backend_secret" not in calibration["qubits"]["0"]["t1"]
    assert "alice" not in str(manifest) + str(calibration)
    assert list(QubitDocument.get_collection().find({"project_id": "src"})) == before
    assert ActivityDocument.find({}).count() == 0


@pytest.mark.usefixtures("projects")
@pytest.mark.parametrize(
    ("selection", "expected"),
    [
        ({"qids": ["0"], "parameter_names": ["t1"]}, {"0": ["t1"]}),
        ({"coupling_ids": ["0-1"]}, {"0-1": ["zx90_gate_fidelity"]}),
        (
            {"parameter_names": ["qubit_frequency"]},
            {"0": ["qubit_frequency"], "1": ["qubit_frequency"], "10": ["qubit_frequency"]},
        ),
        ({"include_parameters": False}, {}),
    ],
)
def test_export_holds_only_the_selection(
    test_client: TestClient, selection: dict[str, Any], expected: dict[str, list[str]]
) -> None:
    manifest, calibration = read_members(export(test_client, **selection))

    exported = {**calibration["qubits"], **calibration["couplings"]}
    assert {qid: sorted(data) for qid, data in exported.items() if data} == expected
    assert (calibration["size"], calibration["topology_id"]) == (16, "square-lattice-mux-16")
    assert {key: manifest["selection"][key] for key in selection} == selection


@pytest.mark.usefixtures("projects")
def test_export_links_only_versions_that_match_the_snapshot(test_client: TestClient) -> None:
    _record_source_version(4.0)

    _, calibration = read_members(export(test_client))

    assert calibration["source_entities"] == {}


@pytest.mark.usefixtures("projects")
def test_export_refuses_what_an_import_would_refuse(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def status_of(**overrides: Any) -> int:
        return test_client.post(
            "/projects/src/exports/calibration",
            headers=auth("alice-token"),
            json={"chip_id": "chipA", **overrides},
        ).status_code

    assert status_of(chip_id="nope") == 404
    assert status_of(chip_id="template") == 422
    assert status_of(qids=["15"]) == 422
    assert status_of(include_parameters=False, include_chip_metadata=False) == 422
    set_source_value("0", "t1", float("nan"))
    assert status_of() == 422
    assert status_of(qids=["1"]) == 200
    monkeypatch.setattr(service_module, "MAX_IMPORT_ITEMS", 2)
    assert status_of(qids=["1"]) == 422
    monkeypatch.undo()
    ChipDocument.get_collection().update_one(
        {"project_id": "src"}, {"$set": {"topology_id": "not-here"}}
    )
    assert status_of(qids=["1"]) == 422


@pytest.mark.usefixtures("projects")
def test_access_control(test_client: TestClient, calib_data: Path) -> None:
    content = export(test_client)

    denied = test_client.post(
        "/projects/src/exports/calibration",
        headers=auth("outsider-token"),
        json={"chip_id": "chipA"},
    )
    assert denied.status_code in {403, 404}
    assert upload(test_client, content, user="viewer").status_code == 403
    assert upload(test_client, content, project="src", user="outsider").status_code in {403, 404}
    assert not _staged_files(calib_data)

    uploaded = upload(test_client, content).json()
    archive_id = uploaded["archive_id"]
    staged = {"archive_id": archive_id, "preview_token": uploaded["preview_token"]}
    assert apply(test_client, user="viewer", **staged).status_code == 403
    # Another editor of the project, and the uploader in another project, find nothing.
    assert apply(test_client, user="outsider", **staged).status_code == 404
    assert apply(test_client, project="src", **staged).status_code == 404
    repreview = f"/projects/dst/imports/archive/preview/{archive_id}"
    assert test_client.post(repreview, headers=auth("viewer-token"), json={}).status_code == 403
    assert test_client.post(repreview, headers=auth("outsider-token"), json={}).status_code == 404
    assert test_client.post(repreview, headers=auth("alice-token"), json={}).status_code == 200
    assert_destination_untouched()


@pytest.mark.usefixtures("projects")
def test_preview_classifies_and_repreview_changes_options(test_client: TestClient) -> None:
    content = export(test_client)
    import_archive(test_client, content, qids=["0"])
    _set_destination("0", "qubit_frequency", 4.9)

    first = upload(test_client, content, options={"qids": ["0", "1", "7"]})

    assert first.status_code == 200, first.text
    preview = first.json()
    actions = {(i["qid"], i["parameter_name"]): i["action"] for i in preview["items"]}
    assert actions == {
        ("", ""): "unchanged",
        ("0", "qubit_frequency"): "conflict",
        ("0", "t1"): "unchanged",
        ("1", "qubit_frequency"): "import",
        ("1", "t1"): "import",
        ("7", ""): "missing",
    }
    assert preview["source_kind"] == "archive"
    options: dict[str, Any] = {"qids": ["0"], "conflict_policy": "overwrite"}
    again = test_client.post(
        f"/projects/dst/imports/archive/preview/{preview['archive_id']}",
        headers=auth("alice-token"),
        json=options,
    )
    assert again.status_code == 200, again.text
    assert again.json()["archive_id"] == preview["archive_id"]
    assert again.json()["preview_token"] != preview["preview_token"]

    skipped = import_archive(test_client, content, qids=["0"])
    assert skipped["counts"]["skipped_count"] == 1
    assert dst_qubit("0").data["qubit_frequency"]["value"] == 4.9
    result = apply(
        test_client,
        archive_id=preview["archive_id"],
        preview_token=again.json()["preview_token"],
        **options,
    )
    assert result.status_code == 201, result.text
    assert dst_qubit("0").data["qubit_frequency"]["value"] == 5.0


@pytest.mark.usefixtures("projects")
def test_import_into_another_chip_id(test_client: TestClient) -> None:
    result = import_archive(test_client, export(test_client), target_chip_id="copy")

    assert result["target_chip_id"] == "copy"
    assert ChipDocument.find_one({"project_id": "dst", "chip_id": "copy"}).run() is not None


@pytest.mark.usefixtures("projects")
def test_a_local_value_matches_its_own_export(test_client: TestClient) -> None:
    post_apply(test_client)

    preview = upload(test_client, export(test_client)).json()

    assert {item["action"] for item in preview["items"]} == {"unchanged"}


@pytest.mark.usefixtures("projects")
def test_stale_preview_is_refused_and_can_be_retried(
    test_client: TestClient, calib_data: Path
) -> None:
    content = export(test_client)
    import_archive(test_client, content)
    assert not _staged_files(calib_data)
    preview = upload(test_client, content).json()
    _set_destination("0", "qubit_frequency", 4.9)

    stale = apply(
        test_client, archive_id=preview["archive_id"], preview_token=preview["preview_token"]
    )

    assert stale.status_code == 409
    assert dst_qubit("0").data["qubit_frequency"]["value"] == 4.9
    reviewed = _staged(repreview(test_client, preview["archive_id"]))
    retry = apply(test_client, **reviewed)
    assert retry.status_code == 201, retry.text
    assert not _staged_files(calib_data)
    assert apply(test_client, **reviewed).status_code == 404


@pytest.mark.usefixtures("projects")
@pytest.mark.parametrize("token", [{}, {"preview_token": None}, {"preview_token": ""}])
def test_import_requires_a_preview_token(test_client: TestClient, token: dict[str, Any]) -> None:
    preview = upload(test_client, export(test_client)).json()

    response = apply(test_client, archive_id=preview["archive_id"], **token)

    assert response.status_code == 422
    assert_destination_untouched()


@pytest.mark.usefixtures("projects")
@pytest.mark.parametrize(
    "changed",
    [{"qids": ["0"]}, {"conflict_policy": "overwrite"}, {"target_chip_id": "copy"}],
)
def test_options_other_than_the_previewed_ones_are_refused(
    test_client: TestClient, changed: dict[str, Any]
) -> None:
    preview = upload(test_client, export(test_client)).json()

    assert apply(test_client, **_staged(preview), **changed).status_code == 409
    assert_destination_untouched()


@pytest.mark.usefixtures("projects")
def test_token_is_bound_to_the_archive(test_client: TestClient) -> None:
    content = export(test_client)
    first = upload(test_client, content).json()
    # Equal calibration data in a different file is not what the caller reviewed.
    second = upload(test_client, altered(content)).json()

    response = apply(
        test_client, archive_id=second["archive_id"], preview_token=first["preview_token"]
    )

    assert response.status_code == 409


@pytest.mark.usefixtures("projects")
def test_concurrent_import_is_refused(test_client: TestClient, calib_data: Path) -> None:
    preview = upload(test_client, export(test_client)).json()
    repository = MongoProjectImportRepository()
    epoch = repository.acquire_import_lock(project_id="dst", chip_id="chipA", import_id="other")
    assert epoch is not None

    assert apply(test_client, **_staged(preview)).status_code == 409

    assert_destination_untouched()
    assert len(_staged_files(calib_data)) == 2
    lock = ProjectImportLockDocument.find_one({"project_id": "dst"}).run()
    assert lock is not None
    assert lock.import_id == "other"


@pytest.mark.usefixtures("projects")
def test_destination_edit_during_import_is_kept(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = export(test_client)
    write = MongoProjectImportRepository.write_parameters

    def racing_write(self: MongoProjectImportRepository, **kwargs: Any) -> set[str]:
        if kwargs["qid"] == "0":
            _set_destination("0", "qubit_frequency", 4.9)
        return write(self, **kwargs)

    monkeypatch.setattr(MongoProjectImportRepository, "write_parameters", racing_write)

    result = import_archive(test_client, content, conflict_policy="overwrite")

    item = find_item(result["items"], "qubit", "0", "qubit_frequency")
    assert (item["action"], item["outcome"], item["source_value"]) == ("conflict", "skipped", None)
    assert dst_qubit("0").data["qubit_frequency"]["value"] == 4.9


def _newer(content: bytes, **manifest: Any) -> bytes:
    def change(calibration: dict[str, Any]) -> None:
        calibration["qubits"]["0"]["qubit_frequency"]["value"] = 5.05

    return altered(content, manifest=manifest, change=change)


@pytest.mark.usefixtures("projects")
@pytest.mark.parametrize(
    ("manifest", "action"),
    [
        ({}, "import"),
        ({"source_namespace": "another-deployment"}, "conflict"),
        ({"source_namespace": None}, "conflict"),
        ({"source_project_id": "another-project"}, "conflict"),
    ],
)
def test_newer_values_replace_an_untouched_import_only_from_the_same_source(
    test_client: TestClient, manifest: dict[str, Any], action: str
) -> None:
    content = export(test_client)
    import_archive(test_client, content)

    preview = upload(test_client, _newer(content, **manifest))

    assert preview.status_code == 200, preview.text
    item = find_item(preview.json()["items"], "qubit", "0", "qubit_frequency")
    assert item["action"] == action


@pytest.mark.usefixtures("projects")
def test_archives_without_a_namespace_never_share_lineage(test_client: TestClient) -> None:
    content = altered(export(test_client), manifest={"source_namespace": None})
    import_archive(test_client, content)

    preview = upload(test_client, _newer(content)).json()

    item = find_item(preview["items"], "qubit", "0", "qubit_frequency")
    assert item["action"] == "conflict"


@pytest.mark.usefixtures("projects")
def test_local_and_archive_imports_of_one_project_do_not_share_lineage(
    test_client: TestClient,
) -> None:
    content = export(test_client)
    post_apply(test_client)

    archived = upload(test_client, _newer(content)).json()
    item = find_item(archived["items"], "qubit", "0", "qubit_frequency")
    assert item["action"] == "conflict"

    import_archive(test_client, _newer(content), conflict_policy="overwrite")
    set_source_value("0", "qubit_frequency", 5.2)
    local = post_apply(test_client)
    item = find_item(local["items"], "qubit", "0", "qubit_frequency")
    assert (item["action"], item["outcome"]) == ("conflict", "skipped")


@pytest.mark.usefixtures("projects")
def test_records_stored_before_archives_existed_stay_local(test_client: TestClient) -> None:
    added = {"source_kind": "", "source_namespace": "", "archive_digest": "", "exported_at": ""}
    post_apply(test_client)
    for document in (ProjectImportDocument, ProjectImportLineageDocument):
        document.get_collection().update_many({}, {"$unset": added})
    set_source_value("0", "qubit_frequency", 5.05)

    result = post_apply(test_client)

    item = find_item(result["items"], "qubit", "0", "qubit_frequency")
    assert (item["action"], item["outcome"]) == ("import", "applied")
    listed = test_client.get("/projects/dst/imports", headers=auth("alice-token")).json()
    assert [record["source_kind"] for record in listed["imports"]] == ["project", "project"]


def _interrupt_import(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, run: Callable[[], Any]
) -> None:
    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patched:
        patched.setattr(ImportProvenance, "record_version", fail)
        assert run().status_code == 500


@pytest.mark.usefixtures("projects")
def test_interrupted_archive_import_is_repaired_by_the_same_source_only(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = export(test_client)
    staged = _staged(upload(test_client, content).json())
    _interrupt_import(test_client, monkeypatch, lambda: apply(test_client, **staged))
    foreign = altered(content, manifest={"source_namespace": "another-deployment"})

    assert upload(test_client, foreign).json()["repair_count"] == 0
    local = test_client.post(
        "/projects/dst/imports/preview",
        headers=auth("alice-token"),
        json={"source_project_id": "src", "source_chip_id": "chipA"},
    )
    assert local.json()["repair_count"] == 0

    assert upload(test_client, content).json()["repair_count"] == 2
    # The interrupted import keeps its archive staged, so it can be reviewed and applied again.
    reviewed = repreview(test_client, staged["archive_id"])
    result = apply(test_client, **_staged(reviewed))

    assert result.status_code == 201, result.text
    assert result.json()["counts"]["applied_count"] >= 7
    versions = ParameterVersionDocument.find({"project_id": "dst"}).run()
    assert len(versions) == 7
    generated = ProvenanceRelationDocument.find({"project_id": "dst"}).run()
    assert {r.source_id for r in generated} >= {v.entity_id for v in versions}
    assert upload(test_client, content).json()["repair_count"] == 0


@pytest.mark.usefixtures("projects")
def test_archives_without_a_namespace_repair_only_their_own_interrupted_import(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    exported = export(test_client)
    first = altered(exported, manifest={"source_namespace": None})
    second = altered(
        exported,
        manifest={"source_namespace": None, "exported_at": "2026-12-02T00:00:00Z"},
    )
    staged = _staged(upload(test_client, first).json())
    _interrupt_import(test_client, monkeypatch, lambda: apply(test_client, **staged))

    assert upload(test_client, second).json()["repair_count"] == 0
    assert upload(test_client, first).json()["repair_count"] == 2
    import_archive(test_client, first)
    assert upload(test_client, first).json()["repair_count"] == 0


@pytest.mark.usefixtures("projects")
def test_a_selection_over_the_item_limit_is_refused(
    test_client: TestClient, calib_data: Path
) -> None:
    qids = [f"{index}" for index in range(16)]
    content = altered(
        export(test_client),
        change=lambda data: data["qubits"].update({qid: {} for qid in qids}),
    )

    # Every one of these 32,768 items is a parameter the archive does not hold.
    response = upload(
        test_client,
        content,
        options={"qids": qids, "parameter_names": [f"p{index}" for index in range(2048)]},
    )

    assert response.status_code == 422
    assert "more than the 10000 items" in response.json()["detail"]
    assert not _staged_files(calib_data)


@pytest.mark.usefixtures("projects")
def test_interrupted_local_import_is_not_repaired_by_an_archive(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = export(test_client)
    _interrupt_import(
        test_client,
        monkeypatch,
        lambda: test_client.post(
            "/projects/dst/imports/apply",
            headers=auth("alice-token"),
            json={"source_project_id": "src", "source_chip_id": "chipA"},
        ),
    )
    ProjectImportDocument.get_collection().update_many({}, {"$unset": {"source_kind": ""}})

    assert upload(test_client, content).json()["repair_count"] == 0
    local = test_client.post(
        "/projects/dst/imports/preview",
        headers=auth("alice-token"),
        json={"source_project_id": "src", "source_chip_id": "chipA"},
    )
    assert local.json()["repair_count"] == 2


@pytest.mark.usefixtures("projects")
def test_incompatible_destination_chip_leaves_nothing_staged(
    test_client: TestClient, calib_data: Path
) -> None:
    content = export(test_client)
    import_archive(test_client, content)
    ChipDocument.get_collection().update_one({"project_id": "dst"}, {"$set": {"size": 64}})

    assert upload(test_client, content).status_code == 409
    assert not _staged_files(calib_data)


@pytest.mark.usefixtures("projects")
@pytest.mark.parametrize(
    "options",
    [
        "not json",
        {"include_chip_metadata": False, "include_parameters": False},
        {"target_chip_id": "../x"},
        {"target_chip_id": "template"},
        {"conflict_policy": "merge"},
    ],
)
def test_invalid_options_are_refused_before_staging(
    test_client: TestClient, calib_data: Path, options: dict[str, Any] | str
) -> None:
    response = upload(test_client, export(test_client), options=options)

    assert response.status_code == 422, response.text
    assert response.json()["detail"].startswith("options")
    assert not _staged_files(calib_data)


@pytest.mark.usefixtures("projects")
def test_invalid_uploads_are_refused(
    test_client: TestClient, calib_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = export(test_client)

    corrupt = upload(test_client, b"not a zip")
    assert corrupt.status_code == 422
    assert "ZIP" in corrupt.json()["detail"]
    monkeypatch.setattr(archive_module, "MAX_ARCHIVE_BYTES", len(content) - 1)
    assert upload(test_client, content).status_code == 413
    assert not _staged_files(calib_data)
    assert_destination_untouched()


@pytest.mark.usefixtures("projects")
@pytest.mark.parametrize(
    ("manifest", "qubits", "shown"),
    [
        ({"secret": "x"}, {}, "manifest.json: secret: "),
        ({"\ud800": "x"}, {}, "manifest.json: it holds text that is not valid Unicode"),
        ({}, {"\ud800": {}}, "calibration.json: it holds text that is not valid Unicode"),
    ],
)
def test_an_unexpected_key_is_reported_in_an_encodable_response(
    test_client: TestClient, manifest: dict[str, Any], qubits: dict[str, Any], shown: str
) -> None:
    content = altered(
        export(test_client),
        manifest=manifest,
        change=lambda data: data["qubits"].update(qubits),
    )

    response = upload(test_client, content)

    assert response.status_code == 422
    assert shown in response.json()["detail"]


@pytest.mark.usefixtures("projects")
@pytest.mark.parametrize("suffix", [".zip", ".meta.json"])
def test_staged_files_are_not_served_as_calibration_files(
    test_client: TestClient, calib_data: Path, suffix: str
) -> None:
    archive_id = upload(test_client, export(test_client)).json()["archive_id"]
    staged = calib_data / "projects" / "dst" / "import-staging" / f"{archive_id}{suffix}"
    assert staged.is_file()
    ordinary = calib_data / "projects" / "dst" / f"figure{suffix}"
    ordinary.write_bytes(b"data")

    for endpoint in (
        "/executions/figure",
        "/executions/artifact",
        "/executions/artifact/metadata",
        "/executions/artifact/preview",
    ):
        for path in (staged, staged.relative_to(calib_data)):
            response = test_client.get(endpoint, params={"path": str(path)})
            assert response.status_code == 404, endpoint
    bundled = test_client.get("/executions/artifacts/archive", params={"paths": [str(staged)]})
    assert bundled.status_code == 404
    figures = test_client.post(
        "/task-results/figures/download",
        headers={**auth("alice-token"), "X-Project-Id": "dst"},
        json={"paths": [str(staged)]},
    )
    assert figures.status_code == 400
    raw = test_client.get(
        "/file/raw_data", headers=auth("alice-token"), params={"path": str(staged)}
    )
    assert raw.status_code == 404
    for endpoint in ("/executions/figure", "/executions/artifact"):
        served = test_client.get(endpoint, params={"path": str(ordinary)})
        assert (served.status_code, served.content) == (200, b"data")


@pytest.mark.usefixtures("projects")
def test_staged_archive_expires(test_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    staged = _staged(upload(test_client, export(test_client)).json())
    later = now() + staging_module.STAGED_ARCHIVE_TTL
    monkeypatch.setattr(staging_module, "now", lambda: later)

    assert apply(test_client, **staged).status_code == 404
