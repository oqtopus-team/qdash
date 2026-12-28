"""Tests for the QuEL-3 ``capture_delay`` to ``capture_delay_ns`` migration."""

import copy
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import mongomock
import pytest

from qdash.dbmodel.migration import (
    RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID,
    MigrationError,
    migrate_rename_quel3_capture_delay_ns,
    run_pending_database_migrations,
)
from qdash.dbmodel.migration import capture_delay as capture_delay_migration
from qdash.repository.execution_lock import MongoExecutionLockRepository


def _param(value: float, unit: str, name: str = "capture_delay") -> dict[str, Any]:
    return {"parameter_name": name, "value": value, "unit": unit, "value_type": "float"}


def _qubit(qid: str, data: dict[str, Any]) -> dict[str, Any]:
    return {"project_id": "p", "chip_id": "c", "qid": qid, "data": data}


def _task_result(task_id: str, outputs: dict[str, Any], inputs: dict[str, Any] | None = None):
    return {
        "task_id": task_id,
        "name": "CorrectCaptureDelay",
        "output_parameters": outputs,
        "output_parameter_names": list(outputs),
        "input_parameters": inputs or {},
    }


def _version(qid: str, version: int, unit: str, name: str = "capture_delay") -> dict[str, Any]:
    return {
        "entity_id": f"{name}:{qid}:e{version}:t{version}",
        "parameter_name": name,
        "project_id": "p",
        "chip_id": "c",
        "qid": qid,
        "unit": unit,
        "value": version,
        "version": version,
    }


def _seed(db) -> None:
    quel3 = _param(1024.0, "ns")
    quel3_output = {
        **quel3,
        "database_updates": [{"parameter_name": "capture_delay", "updated_value": 1024.0}],
    }
    quel1 = _param(4, "ndelay")
    db["qubit"].insert_many(
        [
            _qubit("0", {"capture_delay": quel3, "qubit_frequency": _param(8.0, "GHz")}),
            _qubit("1", {"capture_delay": quel1, "capture_delay_word": _param(4, "word")}),
        ]
    )
    db["qubit_history"].insert_many(
        [_qubit("0", {"capture_delay": quel3}), _qubit("1", {"capture_delay": quel1})]
    )
    db["task_result_history"].insert_many(
        [
            _task_result("t-quel3", {"capture_delay": quel3_output}),
            _task_result(
                "t-quel1",
                {"capture_delay": quel1, "capture_delay_word": _param(4, "word")},
                inputs={"capture_delay": quel1},
            ),
            _task_result("t-input", {}, inputs={"capture_delay": quel3}),
        ]
    )
    db["parameter_versions"].insert_many(
        [
            _version("0", 1, "ns"),
            _version("0", 2, "ns"),
            _version("1", 1, "ndelay"),
        ]
    )


def _snapshot(db) -> dict[str, list[dict[str, Any]]]:
    return {
        name: [copy.deepcopy(doc) for doc in db[name].find({}, sort=[("_id", 1)])]
        for name in ("qubit", "qubit_history", "task_result_history", "parameter_versions")
    }


def test_dry_run_reports_counts_without_writing(init_db):
    _seed(init_db)
    before = _snapshot(init_db)

    stats = migrate_rename_quel3_capture_delay_ns(init_db)

    assert stats["matched"] == 6
    assert stats["updated"] == 0
    assert stats["conflicts"] == 0
    assert stats["targets"]["qubit.data"] == {"matched": 1, "updated": 0, "conflicts": 0}
    assert stats["targets"]["task_result_history.input_parameters"]["matched"] == 1
    assert stats["targets"]["parameter_versions"]["matched"] == 2
    assert _snapshot(init_db) == before


def test_execute_renames_quel3_records_and_leaves_quel1_untouched(init_db):
    _seed(init_db)
    quel1_before = {
        "qubit": init_db["qubit"].find_one({"qid": "1"}),
        "qubit_history": init_db["qubit_history"].find_one({"qid": "1"}),
        "task_result_history": init_db["task_result_history"].find_one({"task_id": "t-quel1"}),
        "parameter_versions": init_db["parameter_versions"].find_one({"qid": "1"}),
    }

    stats = migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert stats["matched"] == 6
    assert stats["updated"] == 6
    assert stats["conflicts"] == 0

    for name in ("qubit", "qubit_history"):
        data = init_db[name].find_one({"qid": "0"})["data"]
        assert "capture_delay" not in data
        assert data["capture_delay_ns"] == _param(1024.0, "ns", name="capture_delay_ns")
    assert "qubit_frequency" in init_db["qubit"].find_one({"qid": "0"})["data"]

    quel3_task = init_db["task_result_history"].find_one({"task_id": "t-quel3"})
    assert "capture_delay" not in quel3_task["output_parameters"]
    output = quel3_task["output_parameters"]["capture_delay_ns"]
    assert output["parameter_name"] == "capture_delay_ns"
    assert output["database_updates"][0]["parameter_name"] == "capture_delay_ns"
    assert quel3_task["output_parameter_names"] == ["capture_delay_ns"]
    input_task = init_db["task_result_history"].find_one({"task_id": "t-input"})
    assert set(input_task["input_parameters"]) == {"capture_delay_ns"}

    versions = list(init_db["parameter_versions"].find({"qid": "0"}, sort=[("version", 1)]))
    assert [v["parameter_name"] for v in versions] == ["capture_delay_ns", "capture_delay_ns"]
    # entity_id stays put so provenance relations keep resolving.
    assert versions[0]["entity_id"] == "capture_delay:0:e1:t1"
    assert init_db["migration_lock"].count_documents({}) == 0

    assert init_db["qubit"].find_one({"qid": "1"}) == quel1_before["qubit"]
    assert init_db["qubit_history"].find_one({"qid": "1"}) == quel1_before["qubit_history"]
    assert (
        init_db["task_result_history"].find_one({"task_id": "t-quel1"})
        == quel1_before["task_result_history"]
    )
    assert (
        init_db["parameter_versions"].find_one({"qid": "1"}) == quel1_before["parameter_versions"]
    )


def test_rerun_after_execute_is_a_no_op(init_db):
    _seed(init_db)
    migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)
    after_first = _snapshot(init_db)

    stats = migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert stats["matched"] == 0
    assert stats["updated"] == 0
    assert _snapshot(init_db) == after_first


def test_existing_capture_delay_ns_is_never_overwritten(init_db):
    existing = _param(512.0, "ns", name="capture_delay_ns")
    init_db["qubit"].insert_one(
        _qubit("0", {"capture_delay": _param(1024.0, "ns"), "capture_delay_ns": existing})
    )
    init_db["task_result_history"].insert_one(
        _task_result("t", {"capture_delay": _param(1024.0, "ns"), "capture_delay_ns": existing})
    )
    init_db["parameter_versions"].insert_many(
        [_version("0", 1, "ns"), _version("0", 1, "ns", name="capture_delay_ns")]
    )
    before = _snapshot(init_db)

    stats = migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert stats["matched"] == 3
    assert stats["updated"] == 0
    assert stats["conflicts"] == 3
    assert stats["targets"]["parameter_versions"] == {
        "matched": 1,
        "updated": 0,
        "conflicts": 1,
        "rolled_back": 0,
    }
    assert _snapshot(init_db) == before


def test_version_chain_mixed_with_quel1_units_is_left_alone(init_db):
    init_db["parameter_versions"].insert_many(
        [_version("0", 1, "ndelay"), _version("0", 2, "ns"), _version("1", 1, "ns")]
    )

    stats = migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert stats["targets"]["parameter_versions"] == {
        "matched": 2,
        "updated": 1,
        "conflicts": 1,
        "rolled_back": 0,
    }
    assert init_db["parameter_versions"].find_one({"qid": "0", "version": 2})["parameter_name"] == (
        "capture_delay"
    )
    assert init_db["parameter_versions"].find_one({"qid": "1"})["parameter_name"] == (
        "capture_delay_ns"
    )


def test_runner_records_the_migration_in_the_ledger(init_db):
    _seed(init_db)

    dry_run = run_pending_database_migrations(init_db, dry_run=True)

    assert dry_run[RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID]["stats"]["updated"] == 0
    assert init_db["migration_ledger"].count_documents({}) == 0

    executed = run_pending_database_migrations(init_db, dry_run=False)

    result = executed[RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID]
    assert result["already_completed"] is False
    assert result["stats"]["updated"] == 6
    ledger = init_db["migration_ledger"].find_one(
        {"migration_id": RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID}
    )
    assert ledger["status"] == "completed"

    repeated = run_pending_database_migrations(init_db, dry_run=False)

    assert repeated[RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID]["already_completed"] is True


def _interleave_before_copy(monkeypatch, write, *, times: int = 1) -> None:
    """Run ``write`` as a concurrent writer between the migration's read and its update."""
    original = capture_delay_migration._renamed_parameter
    remaining = [times]

    def racing(parameter: dict[str, Any]) -> dict[str, Any]:
        if remaining[0]:
            remaining[0] -= 1
            write()
        return original(parameter)

    monkeypatch.setattr(capture_delay_migration, "_renamed_parameter", racing)


def test_concurrent_source_change_is_moved_not_overwritten(init_db, monkeypatch):
    init_db["qubit"].insert_one(_qubit("0", {"capture_delay": _param(10.0, "ns")}))
    _interleave_before_copy(
        monkeypatch,
        lambda: init_db["qubit"].update_one({}, {"$set": {"data.capture_delay.value": 99.0}}),
    )

    stats = migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    data = init_db["qubit"].find_one()["data"]
    assert "capture_delay" not in data
    assert data["capture_delay_ns"]["value"] == 99.0
    assert stats["targets"]["qubit.data"] == {"matched": 1, "updated": 1, "conflicts": 0}


def test_concurrent_output_names_change_is_kept(init_db, monkeypatch):
    init_db["task_result_history"].insert_one(
        _task_result("t", {"capture_delay": _param(10.0, "ns")})
    )
    _interleave_before_copy(
        monkeypatch,
        lambda: init_db["task_result_history"].update_one(
            {}, {"$push": {"output_parameter_names": "readout_amplitude"}}
        ),
    )

    migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    doc = init_db["task_result_history"].find_one()
    assert doc["output_parameter_names"] == ["capture_delay_ns", "readout_amplitude"]
    assert set(doc["output_parameters"]) == {"capture_delay_ns"}


def test_source_that_keeps_changing_fails_without_writing(init_db, monkeypatch):
    init_db["qubit"].insert_one(_qubit("0", {"capture_delay": _param(0.0, "ns")}))
    _interleave_before_copy(
        monkeypatch,
        lambda: init_db["qubit"].update_one({}, {"$inc": {"data.capture_delay.value": 1.0}}),
        times=100,
    )

    with pytest.raises(MigrationError, match="kept changing"):
        migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    data = init_db["qubit"].find_one()["data"]
    assert set(data) == {"capture_delay"}
    assert data["capture_delay"]["unit"] == "ns"


def test_concurrent_target_version_rolls_the_chain_back(init_db, monkeypatch):
    init_db["parameter_versions"].insert_many([_version("0", 1, "ns"), _version("0", 2, "ns")])
    native = _version("0", 2, "ns", name="capture_delay_ns")
    original_update_one = mongomock.Collection.update_one
    renames: list[Any] = []

    def racing_update_one(self, query, update, *args, **kwargs):
        if update.get("$set", {}).get("parameter_name") == "capture_delay_ns":
            renames.append(query["_id"])
            if len(renames) == 2:
                # A writer that counted the half-renamed chain takes version 2 first.
                self.insert_one(dict(native))
        return original_update_one(self, query, update, *args, **kwargs)

    monkeypatch.setattr(mongomock.Collection, "update_one", racing_update_one)

    stats = migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert stats["targets"]["parameter_versions"] == {
        "matched": 2,
        "updated": 0,
        "conflicts": 2,
        "rolled_back": 1,
    }
    versions = {
        (v["parameter_name"], v["version"]): v["entity_id"]
        for v in init_db["parameter_versions"].find()
    }
    assert versions == {
        ("capture_delay", 1): "capture_delay:0:e1:t1",
        ("capture_delay", 2): "capture_delay:0:e2:t2",
        ("capture_delay_ns", 2): "capture_delay_ns:0:e2:t2",
    }

    before_rerun = _snapshot(init_db)
    rerun = migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert rerun["targets"]["parameter_versions"]["conflicts"] == 2
    assert _snapshot(init_db) == before_rerun


def test_interrupted_chain_resumes_on_the_next_run(init_db):
    half_moved = {**_version("0", 1, "ns"), "parameter_name": "capture_delay_ns"}
    init_db["parameter_versions"].insert_many([half_moved, _version("0", 2, "ns")])

    stats = migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert stats["targets"]["parameter_versions"] == {
        "matched": 1,
        "updated": 1,
        "conflicts": 0,
        "rolled_back": 0,
    }
    names = [v["parameter_name"] for v in init_db["parameter_versions"].find(sort=[("version", 1)])]
    assert names == ["capture_delay_ns", "capture_delay_ns"]


def test_interrupted_chain_with_a_native_target_is_restored(init_db):
    half_moved = {**_version("0", 1, "ns"), "parameter_name": "capture_delay_ns"}
    native = _version("0", 3, "ns", name="capture_delay_ns")
    init_db["parameter_versions"].insert_many([half_moved, _version("0", 2, "ns"), native])

    dry_run = migrate_rename_quel3_capture_delay_ns(init_db)

    assert dry_run["targets"]["parameter_versions"]["conflicts"] == 2
    assert init_db["parameter_versions"].count_documents({"parameter_name": "capture_delay"}) == 1

    stats = migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert stats["targets"]["parameter_versions"] == {
        "matched": 1,
        "updated": 0,
        "conflicts": 2,
        "rolled_back": 1,
    }
    versions = {(v["parameter_name"], v["version"]) for v in init_db["parameter_versions"].find()}
    assert versions == {("capture_delay", 1), ("capture_delay", 2), ("capture_delay_ns", 3)}


@pytest.mark.parametrize(
    "late_version",
    [
        pytest.param(_version("0", 3, "ns", name="capture_delay_ns"), id="native-target"),
        pytest.param(
            {**_version("0", 3, "ndelay"), "entity_id": "capture_delay:0:e3:quel1"},
            id="other-unit",
        ),
    ],
)
def test_version_written_during_the_rename_loop_rolls_the_chain_back(
    init_db, monkeypatch, late_version
):
    init_db["parameter_versions"].insert_many([_version("0", 1, "ns"), _version("0", 2, "ns")])
    original_update_one = mongomock.Collection.update_one
    renames: list[Any] = []

    def racing_update_one(self, query, update, *args, **kwargs):
        result = original_update_one(self, query, update, *args, **kwargs)
        if update.get("$set", {}).get("parameter_name") == "capture_delay_ns":
            renames.append(query["_id"])
            if len(renames) == 1:
                # Passed the preflight, and version 3 collides with nothing.
                self.insert_one(dict(late_version))
        return result

    monkeypatch.setattr(mongomock.Collection, "update_one", racing_update_one)

    stats = migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    pv_stats = stats["targets"]["parameter_versions"]
    assert pv_stats["updated"] == 0
    assert pv_stats["conflicts"] == 2
    assert pv_stats["rolled_back"] == 2
    ns_versions = init_db["parameter_versions"].find({"unit": "ns", "version": {"$lt": 3}})
    assert {v["parameter_name"] for v in ns_versions} == {"capture_delay"}
    late = init_db["parameter_versions"].find_one({"version": 3})
    assert late["parameter_name"] == late_version["parameter_name"]


_CHAIN_MARKER_ID = f"{RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID}:chain:p:c:0"
_T3 = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    "lock",
    [
        pytest.param({"project_id": "p", "locked": True, "claims": []}, id="locked"),
        pytest.param(
            {"project_id": "p", "locked": False, "claims": [{"chip_id": "c"}]}, id="claims"
        ),
    ],
)
def test_active_execution_lock_blocks_execute_but_not_dry_run(init_db, lock):
    _seed(init_db)
    init_db["execution_lock"].insert_one(lock)
    before = _snapshot(init_db)

    assert migrate_rename_quel3_capture_delay_ns(init_db)["matched"] == 6
    with pytest.raises(MigrationError, match="execution_lock"):
        migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert _snapshot(init_db) == before
    assert init_db["migration_lock"].count_documents({}) == 0


def test_released_execution_lock_lets_execute_run(init_db):
    _seed(init_db)
    init_db["execution_lock"].insert_one({"project_id": "p", "locked": False, "claims": []})

    assert migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)["updated"] == 6


def test_crash_after_the_final_rename_is_recovered_from_the_chain_marker(init_db):
    v1 = {**_version("0", 1, "ns"), "parameter_name": "capture_delay_ns", "valid_until": _T3}
    v2 = {**_version("0", 2, "ns"), "parameter_name": "capture_delay_ns", "valid_until": _T3}
    native = {**_version("0", 3, "ns", name="capture_delay_ns"), "valid_until": None}
    init_db["parameter_versions"].insert_many([v1, v2, native])
    init_db["migration_lock"].insert_one(
        {
            "_id": _CHAIN_MARKER_ID,
            "kind": RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID,
            "scope": {"project_id": "p", "chip_id": "c", "qid": "0"},
            "head_id": v2["_id"],
        }
    )

    dry_run = migrate_rename_quel3_capture_delay_ns(init_db)

    assert dry_run["targets"]["parameter_versions"]["conflicts"] == 2
    assert init_db["migration_lock"].count_documents({}) == 1

    stats = migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert stats["targets"]["parameter_versions"] == {
        "matched": 0,
        "updated": 0,
        "conflicts": 2,
        "rolled_back": 2,
    }
    versions = {
        v["version"]: (v["parameter_name"], v["valid_until"])
        for v in init_db["parameter_versions"].find()
    }
    assert versions[1] == ("capture_delay", _T3.replace(tzinfo=None))
    assert versions[2] == ("capture_delay", None)
    assert versions[3] == ("capture_delay_ns", None)
    assert init_db["migration_lock"].count_documents({}) == 0


def test_rollback_reopens_the_head_a_native_writer_closed(init_db, monkeypatch):
    v1 = {**_version("0", 1, "ns"), "valid_until": _T3}
    v2 = {**_version("0", 2, "ns"), "valid_until": None}
    init_db["parameter_versions"].insert_many([v1, v2])
    native = {**_version("0", 3, "ns", name="capture_delay_ns"), "valid_until": None}
    original_update_one = mongomock.Collection.update_one
    renames: list[Any] = []

    def racing_update_one(self, query, update, *args, **kwargs):
        result = original_update_one(self, query, update, *args, **kwargs)
        if update.get("$set", {}).get("parameter_name") == "capture_delay_ns":
            renames.append(query["_id"])
            if len(renames) == 2:
                # A native writer appends v3 to the renamed chain and closes v2.
                original_update_one(self, {"_id": v2["_id"]}, {"$set": {"valid_until": _T3}})
                self.insert_one(dict(native))
        return result

    monkeypatch.setattr(mongomock.Collection, "update_one", racing_update_one)

    stats = migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert stats["targets"]["parameter_versions"]["rolled_back"] == 2
    restored = init_db["parameter_versions"].find_one({"_id": v2["_id"]})
    assert restored["parameter_name"] == "capture_delay"
    assert restored["valid_until"] is None
    assert init_db["parameter_versions"].find_one({"_id": v1["_id"]})["valid_until"] is not None
    assert init_db["migration_lock"].count_documents({}) == 0


def test_rollback_keeps_a_head_superseded_by_an_ndelay_version_closed(init_db, monkeypatch):
    t1 = datetime(2026, 11, 1, tzinfo=UTC)
    v1 = {**_version("0", 1, "ns"), "valid_until": t1}
    v2 = {**_version("0", 2, "ns"), "valid_until": None}
    init_db["parameter_versions"].insert_many([v1, v2])
    quel1 = {
        **_version("0", 3, "ndelay"),
        "entity_id": "capture_delay:0:e3:quel1",
        "valid_until": None,
    }
    original_update_one = mongomock.Collection.update_one
    renames: list[Any] = []

    def racing_update_one(self, query, update, *args, **kwargs):
        result = original_update_one(self, query, update, *args, **kwargs)
        if update.get("$set", {}).get("parameter_name") == "capture_delay_ns":
            renames.append(query["_id"])
            if len(renames) == 2:
                # A QuEL-1 writer appends v3 under capture_delay and closes v2.
                original_update_one(self, {"_id": v2["_id"]}, {"$set": {"valid_until": _T3}})
                self.insert_one(dict(quel1))
        return result

    monkeypatch.setattr(mongomock.Collection, "update_one", racing_update_one)

    stats = migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert stats["targets"]["parameter_versions"]["rolled_back"] == 2
    versions = {
        v["version"]: (v["parameter_name"], v["valid_until"])
        for v in init_db["parameter_versions"].find()
    }
    assert versions == {
        1: ("capture_delay", t1.replace(tzinfo=None)),
        2: ("capture_delay", _T3.replace(tzinfo=None)),
        3: ("capture_delay", None),
    }
    assert init_db["migration_lock"].count_documents({}) == 0


def _lock_state(db, project_id: str) -> tuple[bool, list[Any]]:
    doc = db["execution_lock"].find_one({"project_id": project_id})
    return doc["locked"], [claim["execution_id"] for claim in doc["claims"]]


def test_migration_holds_an_exclusive_execution_lock_while_it_runs(init_db, monkeypatch):
    init_db["qubit"].insert_one(_qubit("0", {"capture_delay": _param(10.0, "ns")}))
    seen: dict[str, Any] = {}

    def probe() -> None:
        seen["lock"] = _lock_state(init_db, "p")
        seen["exclusive"] = MongoExecutionLockRepository().try_lock(
            project_id="p", execution_id="exec-new", chip_id="c", exclusive=True
        )
        seen["shared"] = MongoExecutionLockRepository().try_lock(
            project_id="p",
            execution_id="exec-shared",
            chip_id="c",
            resources=("Q0",),
            exclusive=False,
        )

    _interleave_before_copy(monkeypatch, probe)

    stats = migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert stats["updated"] == 1
    locked, owners = seen.pop("lock")
    assert locked is True
    assert len(owners) == 1
    assert re.fullmatch(
        rf"migration:{RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID}:[0-9a-f]{{32}}", owners[0]
    )
    assert seen == {"exclusive": False, "shared": False}
    assert _lock_state(init_db, "p") == (False, [])
    assert MongoExecutionLockRepository().try_lock(project_id="p", execution_id="exec-after")


def test_execution_lock_is_released_when_the_migration_fails(init_db, monkeypatch):
    init_db["qubit"].insert_one(_qubit("0", {"capture_delay": _param(0.0, "ns")}))
    _interleave_before_copy(
        monkeypatch,
        lambda: init_db["qubit"].update_one({}, {"$inc": {"data.capture_delay.value": 1.0}}),
        times=100,
    )

    with pytest.raises(MigrationError, match="kept changing"):
        migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert _lock_state(init_db, "p") == (False, [])


def test_busy_second_project_releases_the_first_and_writes_nothing(init_db):
    for project_id in ("a", "b"):
        init_db["qubit"].insert_one(
            {**_qubit("0", {"capture_delay": _param(10.0, "ns")}), "project_id": project_id}
        )
    assert MongoExecutionLockRepository().try_lock(
        project_id="b", execution_id="exec-b", chip_id="c"
    )
    before = _snapshot(init_db)

    with pytest.raises(MigrationError, match="execution_lock"):
        migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert _snapshot(init_db) == before
    assert _lock_state(init_db, "a") == (False, [])
    assert _lock_state(init_db, "b") == (True, ["exec-b"])


def _migration_lock(owner_id: str, age: timedelta) -> dict[str, Any]:
    claimed_at = datetime.now(UTC) - age
    return {
        "project_id": "p",
        "locked": True,
        "execution_id": owner_id,
        "claims": [
            {
                "execution_id": owner_id,
                "chip_id": "",
                "resources": [],
                "exclusive": True,
                "claimed_at": claimed_at,
            }
        ],
        "system_info": {"created_at": claimed_at, "updated_at": claimed_at},
    }


_OLD_OWNER = f"migration:{RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID}:{'0' * 32}"


def test_a_live_migration_claim_blocks_a_concurrent_run(init_db):
    _seed(init_db)
    init_db["execution_lock"].insert_one(_migration_lock(_OLD_OWNER, timedelta(minutes=5)))
    lock_before = init_db["execution_lock"].find_one({"project_id": "p"})
    before = _snapshot(init_db)

    with pytest.raises(MigrationError, match="execution_lock"):
        migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert _snapshot(init_db) == before
    assert init_db["execution_lock"].find_one({"project_id": "p"}) == lock_before


def test_a_crashed_run_is_taken_over_and_its_chain_recovered(init_db):
    v1 = {**_version("0", 1, "ns"), "parameter_name": "capture_delay_ns", "valid_until": _T3}
    v2 = {**_version("0", 2, "ns"), "parameter_name": "capture_delay_ns", "valid_until": _T3}
    native = {**_version("0", 3, "ns", name="capture_delay_ns"), "valid_until": None}
    init_db["parameter_versions"].insert_many([v1, v2, native])
    init_db["migration_lock"].insert_one(
        {
            "_id": _CHAIN_MARKER_ID,
            "kind": RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID,
            "scope": {"project_id": "p", "chip_id": "c", "qid": "0"},
            "head_id": v2["_id"],
        }
    )
    init_db["execution_lock"].insert_one(_migration_lock(_OLD_OWNER, timedelta(minutes=31)))

    stats = migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert stats["targets"]["parameter_versions"]["rolled_back"] == 2
    restored = init_db["parameter_versions"].find_one({"_id": v2["_id"]})
    assert (restored["parameter_name"], restored["valid_until"]) == ("capture_delay", None)
    assert init_db["migration_lock"].count_documents({}) == 0
    assert _lock_state(init_db, "p") == (False, [])


def test_a_crashed_run_holding_only_its_claim_is_released_on_retry(init_db):
    init_db["execution_lock"].insert_one(_migration_lock(_OLD_OWNER, timedelta(minutes=31)))

    migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert _lock_state(init_db, "p") == (False, [])


def test_releasing_an_older_owner_keeps_a_newer_runs_claim(init_db):
    newer = f"migration:{RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID}:{'1' * 32}"
    init_db["execution_lock"].insert_one(_migration_lock(newer, timedelta(minutes=1)))

    capture_delay_migration._release_project(init_db["execution_lock"], "p", _OLD_OWNER)

    assert _lock_state(init_db, "p") == (True, [newer])


def _claimed_at(db) -> datetime:
    claimed_at = db["execution_lock"].find_one({"project_id": "p"})["claims"][0]["claimed_at"]
    assert isinstance(claimed_at, datetime)
    return claimed_at


def test_each_write_renews_the_execution_lock_lease(init_db, monkeypatch):
    init_db["qubit"].insert_many(
        [_qubit(qid, {"capture_delay": _param(10.0, "ns")}) for qid in ("0", "1")]
    )
    seen: list[datetime] = []

    def age_then_observe() -> None:
        if not seen:
            init_db["execution_lock"].update_one(
                {"project_id": "p"},
                {"$set": {"claims.0.claimed_at": datetime.now(UTC) - timedelta(minutes=25)}},
            )
        seen.append(_claimed_at(init_db))

    _interleave_before_copy(monkeypatch, age_then_observe, times=2)

    stats = migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert stats["updated"] == 2
    aged, renewed = seen
    assert renewed - aged >= timedelta(minutes=24)
    assert datetime.now(UTC).replace(tzinfo=None) - renewed < timedelta(minutes=1)


def test_a_run_that_lost_its_claim_stops_before_writing(init_db, monkeypatch):
    init_db["qubit"].insert_one(_qubit("0", {"capture_delay": _param(10.0, "ns")}))
    newer = f"migration:{RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID}:{'1' * 32}"
    _interleave_before_copy(
        monkeypatch,
        lambda: init_db["execution_lock"].replace_one(
            {"project_id": "p"}, _migration_lock(newer, timedelta(0))
        ),
    )
    before = _snapshot(init_db)

    with pytest.raises(MigrationError, match="Lost execution_lock ownership"):
        migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert _snapshot(init_db) == before
    assert _lock_state(init_db, "p") == (True, [newer])


def test_a_run_that_lost_its_claim_stops_before_rolling_back(init_db, monkeypatch):
    init_db["parameter_versions"].insert_many([_version("0", 1, "ns"), _version("0", 2, "ns")])
    native = _version("0", 3, "ns", name="capture_delay_ns")
    original_update_one = mongomock.Collection.update_one
    renames: list[Any] = []

    def racing_update_one(self, query, update, *args, **kwargs):
        result = original_update_one(self, query, update, *args, **kwargs)
        if update.get("$set", {}).get("parameter_name") == "capture_delay_ns":
            renames.append(query["_id"])
            if len(renames) == 2:
                # The run pauses past its lease: lock reconciliation releases the claim and a
                # native writer appends v3, so the post-check wants to roll back.
                init_db["execution_lock"].update_one(
                    {"project_id": "p"},
                    {"$set": {"locked": False, "execution_id": None, "claims": []}},
                )
                self.insert_one(dict(native))
        return result

    monkeypatch.setattr(mongomock.Collection, "update_one", racing_update_one)

    with pytest.raises(MigrationError, match="Lost execution_lock ownership"):
        migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    names = {v["version"]: v["parameter_name"] for v in init_db["parameter_versions"].find()}
    assert names == {1: "capture_delay_ns", 2: "capture_delay_ns", 3: "capture_delay_ns"}
    assert init_db["migration_lock"].count_documents({}) == 1

    monkeypatch.setattr(mongomock.Collection, "update_one", original_update_one)
    retry = migrate_rename_quel3_capture_delay_ns(init_db, dry_run=False)

    assert retry["targets"]["parameter_versions"]["rolled_back"] == 2
    names = {v["version"]: v["parameter_name"] for v in init_db["parameter_versions"].find()}
    assert names == {1: "capture_delay", 2: "capture_delay", 3: "capture_delay_ns"}
    assert init_db["migration_lock"].count_documents({}) == 0
    assert _lock_state(init_db, "p") == (False, [])
