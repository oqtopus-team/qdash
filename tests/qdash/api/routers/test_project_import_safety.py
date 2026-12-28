"""Consistency, confidentiality, and concurrency guarantees of cross-project imports."""

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pymongo.database import Database as PyMongoDatabase

from qdash.api.schemas.project_import import ProjectImportApplyRequest
from qdash.api.services.project_import import service as service_module
from qdash.api.services.project_import.plan import parameter_fingerprint
from qdash.api.services.project_import.provenance import ImportProvenance
from qdash.api.services.project_import.service import ProjectImportService
from qdash.common.utils.datetime import now
from qdash.datamodel.project_import import ProjectImportLineageModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.dbmodel.identity.project_import import (
    ProjectImportDocument,
    ProjectImportLineageDocument,
    ProjectImportLockDocument,
)
from qdash.dbmodel.provenance.provenance import ParameterVersionDocument, ProvenanceRelationDocument
from qdash.repository import project_import as repository_module
from qdash.repository.project_import import MongoProjectImportRepository
from qdash.repository.provenance import MongoParameterVersionRepository
from qdash.repository.provenance import parameter_version as parameter_version_module
from tests.qdash.api.routers._project_import import (
    assert_destination_untouched,
    auth,
    body,
    dst_qubit,
    find_item,
    param,
    post_apply,
    post_preview,
    seed_projects,
    set_source_value,
)

_SOURCE_FIELDS = (
    "source_value",
    "source_calibrated_at",
    "source_execution_id",
    "source_task_id",
    "source_entity_id",
)


@pytest.fixture
def projects(init_db: PyMongoDatabase[Any]) -> None:
    """Create a source project with one chip and a destination project with none."""
    seed_projects()


def _edit_destination(qid: str, name: str, parameter: dict[str, Any] | None) -> None:
    update = (
        {"$unset": {f"data.{name}": ""}}
        if parameter is None
        else {"$set": {f"data.{name}": parameter}}
    )
    QubitDocument.get_collection().update_one({"project_id": "dst", "qid": qid}, update)


def _apply_response(client: TestClient, **overrides: Any) -> Any:
    return client.post(
        "/projects/dst/imports/apply", headers=auth("alice-token"), json=body(**overrides)
    )


def _assert_redacted(item: dict[str, Any]) -> None:
    assert item["outcome"] == "skipped"
    assert {field: item[field] for field in _SOURCE_FIELDS} == dict.fromkeys(_SOURCE_FIELDS)
    assert item["reason"]


@pytest.mark.usefixtures("projects")
def test_skipped_items_never_disclose_source_data_to_destination_viewers(
    test_client: TestClient,
) -> None:
    post_apply(test_client)
    _edit_destination("0", "qubit_frequency", param(4.9, execution_id="local"))
    set_source_value("0", "qubit_frequency", 5.05)
    skipped = post_apply(test_client)

    # The watcher views the destination but not the source project.
    detail = test_client.get(
        f"/projects/dst/imports/{skipped['import_id']}", headers=auth("watcher-token")
    )

    assert detail.status_code == 200, detail.text
    item = find_item(detail.json()["items"], "qubit", "0", "qubit_frequency")
    _assert_redacted(item)
    assert (item["action"], item["destination_value"]) == ("conflict", 4.9)
    stored = ProjectImportDocument.find_one({"import_id": skipped["import_id"]}).run()
    assert stored is not None
    assert all(i.source_value is None for i in stored.items if i.outcome == "skipped")


@pytest.mark.usefixtures("projects")
def test_import_refuses_a_preview_the_source_changed_after(test_client: TestClient) -> None:
    token = post_preview(test_client)["preview_token"]
    set_source_value("0", "qubit_frequency", 5.05)

    response = _apply_response(test_client, preview_token=token)

    assert response.status_code == 409, response.text
    assert_destination_untouched()


@pytest.mark.usefixtures("projects")
def test_import_refuses_a_preview_the_destination_changed_after(test_client: TestClient) -> None:
    post_apply(test_client)
    set_source_value("0", "qubit_frequency", 5.05)
    token = post_preview(test_client)["preview_token"]
    _edit_destination("0", "qubit_frequency", param(4.9, execution_id="local"))

    response = _apply_response(test_client, preview_token=token)

    assert response.status_code == 409, response.text
    assert dst_qubit("0").data["qubit_frequency"]["value"] == 4.9


@pytest.mark.usefixtures("projects")
def test_unchanged_state_keeps_the_preview_token(test_client: TestClient) -> None:
    first = post_preview(test_client)
    assert post_preview(test_client)["preview_token"] == first["preview_token"]

    result = post_apply(test_client, preview_token=first["preview_token"])

    assert result["counts"]["applied_count"] == 8


@pytest.mark.usefixtures("projects")
def test_overwrite_keeps_a_local_change_made_while_the_import_runs(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    post_apply(test_client)
    _edit_destination("0", "qubit_frequency", param(4.9, execution_id="local"))
    write = MongoProjectImportRepository.write_parameters

    def racing_write(self: MongoProjectImportRepository, **kwargs: Any) -> set[str]:
        if kwargs["qid"] == "0":
            _edit_destination("0", "qubit_frequency", param(4.8, execution_id="later"))
        return write(self, **kwargs)

    monkeypatch.setattr(MongoProjectImportRepository, "write_parameters", racing_write)

    result = post_apply(test_client, conflict_policy="overwrite")

    assert dst_qubit("0").data["qubit_frequency"]["execution_id"] == "later"
    kept = find_item(result["items"], "qubit", "0", "qubit_frequency")
    assert kept["action"] == "conflict"
    _assert_redacted(kept)
    assert result["counts"]["conflict_count"] == 1
    assert result["counts"]["skipped_count"] == 1
    assert result["counts"]["applied_count"] == 0


@pytest.mark.usefixtures("projects")
def test_running_writes_count_as_skipped_conflicts(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    post_apply(test_client)
    set_source_value("0", "qubit_frequency", 5.05)
    write = MongoProjectImportRepository.write_parameters

    def racing_write(self: MongoProjectImportRepository, **kwargs: Any) -> set[str]:
        _edit_destination("0", "qubit_frequency", param(4.8, execution_id="later"))
        return write(self, **kwargs)

    monkeypatch.setattr(MongoProjectImportRepository, "write_parameters", racing_write)

    result = post_apply(
        test_client,
        qids=["0"],
        parameter_names=["qubit_frequency"],
        include_chip_metadata=False,
    )

    assert result["counts"] == {
        "import_count": 0,
        "unchanged_count": 0,
        "conflict_count": 1,
        "missing_count": 0,
        "applied_count": 0,
        "skipped_count": 1,
    }


@pytest.mark.usefixtures("projects")
def test_locally_deleted_parameters_are_not_revived_by_skip(test_client: TestClient) -> None:
    post_apply(test_client)
    _edit_destination("0", "qubit_frequency", None)

    preview = post_preview(test_client)
    deleted = find_item(preview["items"], "qubit", "0", "qubit_frequency")
    assert deleted["action"] == "conflict"
    assert "Deleted" in deleted["reason"]

    post_apply(test_client)
    assert "qubit_frequency" not in dst_qubit("0").data

    post_apply(test_client, conflict_policy="overwrite")
    assert dst_qubit("0").data["qubit_frequency"] == param(5.0)


def _existing_destination(data: dict[str, Any]) -> None:
    ChipDocument(
        project_id="dst",
        chip_id="chipA",
        username="alice",
        size=16,
        topology_id="square-lattice-mux-16",
        system_info=SystemInfoModel(),
    ).insert()
    QubitDocument(
        project_id="dst",
        username="alice",
        chip_id="chipA",
        qid="0",
        status="active",
        data=data,
        system_info=SystemInfoModel(),
    ).insert()


@pytest.mark.usefixtures("projects")
def test_a_value_in_an_incompatible_unit_is_never_replaced(test_client: TestClient) -> None:
    _existing_destination({"qubit_frequency": param(3.0, "us")})

    preview = post_preview(test_client, conflict_policy="overwrite")
    item = find_item(preview["items"], "qubit", "0", "qubit_frequency")
    assert (item["action"], item["blocked"]) == ("conflict", True)
    assert "unit" in item["reason"]

    result = post_apply(test_client, conflict_policy="overwrite")

    assert dst_qubit("0").data["qubit_frequency"] == param(3.0, "us")
    assert find_item(result["items"], "qubit", "0", "qubit_frequency")["outcome"] == "skipped"


@pytest.mark.usefixtures("projects")
def test_a_value_in_another_scale_of_the_same_dimension_is_replaced(
    test_client: TestClient,
) -> None:
    _existing_destination({"qubit_frequency": param(5000.0, "MHz")})

    result = post_apply(test_client, conflict_policy="overwrite")

    assert dst_qubit("0").data["qubit_frequency"] == param(5.0)
    assert find_item(result["items"], "qubit", "0", "qubit_frequency")["outcome"] == "applied"


@pytest.mark.usefixtures("projects")
def test_preview_explains_a_value_that_cannot_be_imported(test_client: TestClient) -> None:
    set_source_value("1", "qubit_frequency", "NaN")

    preview = post_preview(test_client)

    item = find_item(preview["items"], "qubit", "1", "qubit_frequency")
    assert item["problem"]
    assert find_item(preview["items"], "qubit", "0", "qubit_frequency")["problem"] is None


@pytest.mark.usefixtures("projects")
def test_imports_store_the_validated_value(test_client: TestClient) -> None:
    set_source_value("0", "qubit_frequency", "5.25")

    post_apply(test_client)

    assert dst_qubit("0").data["qubit_frequency"]["value"] == 5.25
    version = ParameterVersionDocument.find_one(
        {"project_id": "dst", "qid": "0", "parameter_name": "qubit_frequency"}
    ).run()
    assert version is not None
    assert (version.value, version.value_type) == (5.25, "float")
    assert post_apply(test_client)["counts"]["applied_count"] == 0


@pytest.mark.usefixtures("projects")
def test_a_second_import_into_the_same_chip_is_refused_while_one_runs(
    test_client: TestClient,
) -> None:
    ProjectImportLockDocument(
        project_id="dst", chip_id="chipA", import_id="other", expires_at=now() + timedelta(hours=1)
    ).insert()

    response = _apply_response(test_client)

    assert response.status_code == 409, response.text
    assert_destination_untouched()


@pytest.mark.usefixtures("projects")
def test_an_expired_import_lock_is_taken_over_and_released(test_client: TestClient) -> None:
    ProjectImportLockDocument(
        project_id="dst", chip_id="chipA", import_id="gone", expires_at=now() - timedelta(hours=1)
    ).insert()

    post_apply(test_client)

    assert not MongoProjectImportRepository().lock_held(project_id="dst", chip_id="chipA")
    lock = ProjectImportLockDocument.find_one({"project_id": "dst"}).run()
    assert lock is not None
    assert lock.epoch == 1


@pytest.mark.usefixtures("projects")
def test_the_audit_record_exists_before_the_first_write(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    statuses: list[str] = []
    write = MongoProjectImportRepository.write_parameters

    def observed_write(self: MongoProjectImportRepository, **kwargs: Any) -> set[str]:
        record = ProjectImportDocument.find_one({"project_id": "dst"}).run()
        statuses.append(record.status if record is not None else "absent")
        return write(self, **kwargs)

    monkeypatch.setattr(MongoProjectImportRepository, "write_parameters", observed_write)

    result = post_apply(test_client)

    assert set(statuses) == {"running"}
    assert result["status"] == "completed"
    stored = ProjectImportDocument.find_one({"project_id": "dst"}).run()
    assert stored is not None
    assert stored.status == "completed"


def _fail(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("storage down")


@pytest.mark.usefixtures("projects")
def test_an_interrupted_running_import_is_completed_by_the_next_one(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(MongoProjectImportRepository, "save_lineage", _fail)
        # Neither the completed nor the failed record lands, as when the server stops.
        patch.setattr(MongoProjectImportRepository, "finish_record", _fail)
        assert _apply_response(test_client).status_code == 500
    record = ProjectImportDocument.find_one({"project_id": "dst"}).run()
    assert record is not None
    assert record.status == "running"
    assert [(i.qid, i.parameter_name) for i in record.items if i.outcome == "applied"] == [
        ("0", "qubit_frequency"),
        ("0", "t1"),
    ]
    assert not MongoProjectImportRepository().lock_held(project_id="dst", chip_id="chipA")
    assert post_preview(test_client)["repair_count"] == 2

    post_apply(test_client)

    for name in ("qubit_frequency", "t1"):
        lineage = ProjectImportLineageDocument.find_one(
            {"project_id": "dst", "qid": "0", "parameter_name": name}
        ).run()
        assert lineage is not None
    assert post_preview(test_client)["repair_count"] == 0


@pytest.mark.usefixtures("projects")
def test_a_local_edit_matching_the_source_never_gains_a_failed_imports_lineage(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(MongoProjectImportRepository, "save_lineage", _fail)
        assert _apply_response(test_client).status_code == 500
    # The source and a local edit independently arrive at the same new value.
    edited = param(5.07, execution_id="independent")
    _edit_destination("0", "qubit_frequency", edited)
    source = QubitDocument.find_one({"project_id": "src", "qid": "0"}).run()
    assert source is not None
    source.data["qubit_frequency"] = edited
    source.save()

    post_apply(test_client)

    assert (
        ProjectImportLineageDocument.find_one(
            {"project_id": "dst", "qid": "0", "parameter_name": "qubit_frequency"}
        ).run()
        is None
    )
    assert (
        ProjectImportLineageDocument.find_one(
            {"project_id": "dst", "qid": "0", "parameter_name": "t1"}
        ).run()
        is not None
    )


@pytest.mark.usefixtures("init_db")
def test_saving_lineage_twice_keeps_one_document() -> None:
    repository = MongoProjectImportRepository()
    for import_id in ("first", "second"):
        repository.save_lineage(
            ProjectImportLineageModel(
                project_id="dst",
                chip_id="chipA",
                target_type="qubit",
                qid="0",
                parameter_name="t1",
                source_project_id="src",
                source_chip_id="chipA",
                fingerprint="hash",
                import_id=import_id,
            )
        )

    stored = list(ProjectImportLineageDocument.find({"project_id": "dst"}).run())
    assert [doc.import_id for doc in stored] == ["second"]


@pytest.mark.usefixtures("projects")
def test_a_selection_over_the_item_limit_is_rejected(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_module, "MAX_IMPORT_ITEMS", 3)

    preview = test_client.post(
        "/projects/dst/imports/preview", headers=auth("alice-token"), json=body()
    )
    applied = _apply_response(test_client)

    assert (preview.status_code, applied.status_code) == (422, 422)
    assert_destination_untouched()


@pytest.mark.usefixtures("projects")
def test_source_versions_are_linked_only_when_they_record_the_imported_value(
    test_client: TestClient,
) -> None:
    versions = MongoParameterVersionRepository()
    matching = versions.create_version(
        parameter_name="qubit_frequency",
        qid="0",
        value=5.0,
        execution_id="exec-1",
        task_id="task-1",
        project_id="src",
        chip_id="chipA",
        unit="GHz",
    )
    versions.create_version(
        parameter_name="t1",
        qid="0",
        value=41.0,
        execution_id="exec-1",
        task_id="task-1",
        project_id="src",
        chip_id="chipA",
        unit="us",
    )

    result = post_apply(test_client)

    linked = find_item(result["items"], "qubit", "0", "qubit_frequency")
    assert linked["source_entity_id"] == matching.entity_id
    assert find_item(result["items"], "qubit", "0", "t1")["source_entity_id"] is None


def _lineage(qid: str, name: str) -> ProjectImportLineageDocument | None:
    return ProjectImportLineageDocument.find_one(
        {"project_id": "dst", "qid": qid, "parameter_name": name}
    ).run()


@pytest.mark.usefixtures("projects")
def test_an_import_stopped_right_after_storing_a_value_is_completed_later(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    write = MongoProjectImportRepository.write_parameters
    stopped: list[str] = []

    def stopping_write(self: MongoProjectImportRepository, **kwargs: Any) -> set[str]:
        on_written = kwargs["on_written"]

        def stop_after_first(name: str) -> None:
            on_written(name)
            if not stopped:
                stopped.append(name)
                raise RuntimeError("process stopped")

        kwargs["on_written"] = stop_after_first
        return write(self, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(MongoProjectImportRepository, "write_parameters", stopping_write)
        # Neither the completed nor the failed record lands, as when the server stops.
        patch.setattr(MongoProjectImportRepository, "finish_record", _fail)
        assert _apply_response(test_client).status_code == 500
    record = ProjectImportDocument.find_one({"project_id": "dst"}).run()
    assert record is not None
    assert record.status == "running"
    # The stop came before the write was recorded as applied; only the plan to write it remains.
    assert not [i for i in record.items if i.target_type != "chip"]
    assert ("0", "qubit_frequency") in {(i.qid, i.parameter_name) for i in record.pending_writes}
    assert stopped == ["qubit_frequency"]
    assert dst_qubit("0").data["qubit_frequency"] == param(5.0)

    assert post_preview(test_client)["repair_count"] >= 1
    post_apply(test_client)

    assert _lineage("0", "qubit_frequency") is not None
    [current] = ParameterVersionDocument.find(
        {"project_id": "dst", "qid": "0", "parameter_name": "qubit_frequency", "valid_until": None}
    ).run()
    assert current.value == 5.0
    relation = ProvenanceRelationDocument.find_one(
        {"project_id": "dst", "source_id": current.entity_id, "relation_type": "wasGeneratedBy"}
    ).run()
    assert relation is not None
    assert post_preview(test_client)["repair_count"] == 0


@pytest.mark.usefixtures("projects")
def test_an_import_whose_lock_was_taken_over_stops_and_keeps_the_new_lineage(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    write = MongoProjectImportRepository.write_parameters
    taken_over: list[Any] = []
    real_now = now

    def stalled_write(self: MongoProjectImportRepository, **kwargs: Any) -> set[str]:
        written = write(self, **kwargs)
        if kwargs["qid"] == "0" and not taken_over:
            # Import A stalls past its lock, and import B takes the chip over meanwhile.
            taken_over.append(None)
            monkeypatch.setattr(repository_module, "now", lambda: real_now() + timedelta(hours=1))
            set_source_value("0", "qubit_frequency", 6.0)
            taken_over[0] = ProjectImportService().apply(
                destination_project_id="dst",
                request=ProjectImportApplyRequest(
                    source_project_id="src", source_chip_id="chipA", conflict_policy="overwrite"
                ),
                actor="alice",
                actor_user_id=None,
            )
        return written

    monkeypatch.setattr(MongoProjectImportRepository, "write_parameters", stalled_write)

    response = _apply_response(test_client)

    assert response.status_code == 409, response.text
    second = taken_over[0]
    assert second.status == "completed"
    assert dst_qubit("0").data["qubit_frequency"]["value"] == 6.0
    lineage = _lineage("0", "qubit_frequency")
    assert lineage is not None
    assert lineage.import_id == second.import_id
    assert lineage.fingerprint == parameter_fingerprint(dst_qubit("0").data["qubit_frequency"])


@pytest.mark.usefixtures("init_db")
def test_lineage_of_an_earlier_lock_epoch_never_replaces_a_later_one() -> None:
    repository = MongoProjectImportRepository()

    def lineage(import_id: str, epoch: int) -> ProjectImportLineageModel:
        return ProjectImportLineageModel(
            project_id="dst",
            chip_id="chipA",
            target_type="qubit",
            qid="0",
            parameter_name="t1",
            source_project_id="src",
            source_chip_id="chipA",
            fingerprint=import_id,
            import_id=import_id,
            lock_epoch=epoch,
        )

    assert repository.save_lineage(lineage("later", 2)) is True
    assert repository.save_lineage(lineage("earlier", 1)) is False
    assert repository.save_lineage(lineage("latest", 3)) is True

    assert [doc.import_id for doc in ProjectImportLineageDocument.find({}).run()] == ["latest"]


@pytest.mark.usefixtures("projects")
def test_a_repair_skips_a_value_edited_after_it_was_planned(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(MongoProjectImportRepository, "save_lineage", _fail)
        assert _apply_response(test_client).status_code == 500
    start = ImportProvenance.start_activity

    def editing_start(self: ImportProvenance, *args: Any, **kwargs: Any) -> Any:
        # The repairs are already planned; a local edit lands before they run.
        _edit_destination("0", "qubit_frequency", param(9.0, execution_id="local"))
        return start(self, *args, **kwargs)

    monkeypatch.setattr(ImportProvenance, "start_activity", editing_start)

    result = post_apply(test_client)

    assert dst_qubit("0").data["qubit_frequency"]["value"] == 9.0
    assert _lineage("0", "qubit_frequency") is None
    assert _lineage("0", "t1") is not None
    assert not any(
        item["qid"] == "0" and item["parameter_name"] == "qubit_frequency"
        for item in result["items"]
    )


@pytest.mark.usefixtures("projects")
def test_an_overtaken_import_never_leaves_its_provenance_current(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    record_version = ImportProvenance.record_version
    taken_over: list[Any] = []
    real_now = now

    def stalled_record(self: ImportProvenance, *args: Any, **kwargs: Any) -> None:
        if not taken_over and args[2:4] == ("0", "qubit_frequency"):
            # Import A stalls right after its lock check, and import B completes meanwhile.
            taken_over.append(None)
            monkeypatch.setattr(repository_module, "now", lambda: real_now() + timedelta(hours=1))
            set_source_value("0", "qubit_frequency", 6.0)
            taken_over[0] = ProjectImportService().apply(
                destination_project_id="dst",
                request=ProjectImportApplyRequest(source_project_id="src", source_chip_id="chipA"),
                actor="alice",
                actor_user_id=None,
            )
        record_version(self, *args, **kwargs)

    monkeypatch.setattr(ImportProvenance, "record_version", stalled_record)

    response = _apply_response(test_client)

    assert response.status_code == 409, response.text
    second = taken_over[0]
    assert second.status == "completed"
    stored = dst_qubit("0").data["qubit_frequency"]
    assert stored["value"] == 6.0
    lineage = _lineage("0", "qubit_frequency")
    assert lineage is not None
    assert (lineage.import_id, lineage.fingerprint) == (
        second.import_id,
        parameter_fingerprint(stored),
    )
    current = list(
        ParameterVersionDocument.find(
            {
                "project_id": "dst",
                "qid": "0",
                "parameter_name": "qubit_frequency",
                "valid_until": None,
            }
        ).run()
    )
    assert [version.value for version in current] == [6.0]


@pytest.mark.usefixtures("projects")
def test_planned_writes_keep_no_source_data(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        # The process stops before the first target is written, and before any final record.
        patch.setattr(MongoProjectImportRepository, "write_parameters", _fail)
        patch.setattr(MongoProjectImportRepository, "finish_record", _fail)
        assert _apply_response(test_client).status_code == 500

    stored = ProjectImportDocument.get_collection().find_one({"project_id": "dst"})
    assert stored is not None
    assert stored["status"] == "running"
    assert stored["pending_writes"]
    for row in [*stored["pending_writes"], *stored["items"]]:
        assert {field: row.get(field) for field in _SOURCE_FIELDS} == dict.fromkeys(_SOURCE_FIELDS)
    assert all(row["written_fingerprint"] for row in stored["pending_writes"])


@pytest.mark.usefixtures("projects")
def test_withdrawing_a_superseded_version_never_revives_an_older_one(
    test_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _existing_destination({"qubit_frequency": param(4.0)})
    versions = MongoParameterVersionRepository()
    versions.create_version(
        parameter_name="qubit_frequency",
        qid="0",
        value=4.0,
        execution_id="local",
        task_id="task-local",
        project_id="dst",
        chip_id="chipA",
        unit="GHz",
    )
    create_version = MongoParameterVersionRepository.create_version
    taken_over: list[Any] = []
    real_now = now

    def stalled_create(self: MongoParameterVersionRepository, **kwargs: Any) -> Any:
        created = create_version(self, **kwargs)
        if (
            not taken_over
            and kwargs["qid"] == "0"
            and kwargs["parameter_name"] == ("qubit_frequency")
        ):
            # Import A stalls right after recording 5.0; import B then records 6.0 over it.
            taken_over.append(None)
            monkeypatch.setattr(repository_module, "now", lambda: real_now() + timedelta(hours=1))
            set_source_value("0", "qubit_frequency", 6.0)
            taken_over[0] = ProjectImportService().apply(
                destination_project_id="dst",
                request=ProjectImportApplyRequest(
                    source_project_id="src", source_chip_id="chipA", conflict_policy="overwrite"
                ),
                actor="alice",
                actor_user_id=None,
            )
        return created

    monkeypatch.setattr(MongoParameterVersionRepository, "create_version", stalled_create)

    response = _apply_response(test_client, conflict_policy="overwrite")

    assert response.status_code == 409, response.text
    assert taken_over[0].status == "completed"
    assert dst_qubit("0").data["qubit_frequency"]["value"] == 6.0
    current = ParameterVersionDocument.find(
        {"project_id": "dst", "qid": "0", "parameter_name": "qubit_frequency", "valid_until": None}
    ).run()
    assert [version.value for version in current] == [6.0]


@pytest.mark.usefixtures("init_db")
def test_restoring_an_invalidated_version_never_adds_a_second_current_one() -> None:
    versions = MongoParameterVersionRepository()

    def record(value: float, execution_id: str) -> str:
        return versions.create_version(
            parameter_name="t1",
            qid="0",
            value=value,
            execution_id=execution_id,
            task_id="task",
            project_id="dst",
            chip_id="chipA",
        ).entity_id

    older = record(40.0, "first")
    moment = now()
    invalidated_at = moment.replace(microsecond=moment.microsecond // 1000 * 1000)
    versions.invalidate_current(
        project_id="dst",
        parameter_name="t1",
        qid="0",
        chip_id="chipA",
        invalidated_at=invalidated_at,
    )
    record(41.0, "second")

    versions.restore_current(project_id="dst", entity_ids=[older], invalidated_at=invalidated_at)

    current = ParameterVersionDocument.find(
        {"project_id": "dst", "parameter_name": "t1", "valid_until": None}
    ).run()
    assert [version.value for version in current] == [41.0]


@pytest.mark.usefixtures("init_db")
def test_withdrawing_restores_only_the_version_it_superseded_within_one_millisecond(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    moment = now()
    frozen = moment.replace(microsecond=moment.microsecond // 1000 * 1000)
    monkeypatch.setattr(parameter_version_module, "now", lambda: frozen)
    versions = MongoParameterVersionRepository()

    def record(value: float, execution_id: str) -> str:
        return versions.create_version(
            parameter_name="qubit_frequency",
            qid="0",
            value=value,
            execution_id=execution_id,
            task_id="task",
            project_id="dst",
            chip_id="chipA",
            unit="GHz",
        ).entity_id

    record(4.0, "local")
    record(6.0, "import-b")
    stale = record(5.0, "import-a")

    versions.withdraw_version(project_id="dst", entity_id=stale)

    current = ParameterVersionDocument.find(
        {"project_id": "dst", "parameter_name": "qubit_frequency", "valid_until": None}
    ).run()
    assert [version.value for version in current] == [6.0]
