"""Parameter versions are numbered, superseded, and read per chip, and written safely."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pymongo import ASCENDING
from pymongo.errors import DuplicateKeyError

from qdash.dbmodel.initialize import _prepare_parameter_version_indexes
from qdash.dbmodel.odm import init_odm
from qdash.dbmodel.provenance.provenance import ParameterVersionDocument
from qdash.repository.provenance import MongoParameterVersionRepository, parameter_version

PROJECT = "project-001"
LEGACY_INDEX = "project_id_1_parameter_name_1_qid_1_version_1"


@pytest.fixture
def repo(init_db: Any) -> MongoParameterVersionRepository:
    return MongoParameterVersionRepository()


def _create(
    repo: MongoParameterVersionRepository,
    *,
    chip_id: str,
    execution_id: str,
    value: float = 1.0,
    parameter_name: str = "qubit_frequency",
    qid: str = "Q0",
    task_id: str = "task-1",
) -> ParameterVersionDocument:
    return repo.create_version(
        parameter_name=parameter_name,
        qid=qid,
        value=value,
        execution_id=execution_id,
        task_id=task_id,
        project_id=PROJECT,
        chip_id=chip_id,
    )


def _stored(entity_id: str) -> ParameterVersionDocument:
    doc = ParameterVersionDocument.find_one({"entity_id": entity_id}).run()
    assert doc is not None
    return doc


def _current_entity_ids(chip_id: str | None = None) -> list[str]:
    query: dict[str, Any] = {"project_id": PROJECT, "valid_until": None}
    if chip_id is not None:
        query["chip_id"] = chip_id
    return sorted(doc.entity_id for doc in ParameterVersionDocument.find(query).run())


class TestChipScopedVersions:
    def test_versions_are_numbered_and_superseded_per_chip(self, repo):
        a1 = _create(repo, chip_id="chip-A", execution_id="a1")
        b1 = _create(repo, chip_id="chip-B", execution_id="b1")
        a2 = _create(repo, chip_id="chip-A", execution_id="a2")

        assert (a1.version, b1.version, a2.version) == (1, 1, 2)
        assert _stored(a1.entity_id).valid_until is not None
        # A newer version on chip A leaves chip B's current version alone.
        assert _stored(b1.entity_id).valid_until is None
        assert _current_entity_ids() == sorted([a2.entity_id, b1.entity_id])

    def test_get_current_reads_the_requested_chip(self, repo):
        a = _create(repo, chip_id="chip-A", execution_id="a", value=5.0)
        b = _create(repo, chip_id="chip-B", execution_id="b", value=6.0)

        on_a = repo.get_current(PROJECT, "qubit_frequency", "Q0", chip_id="chip-A")
        on_b = repo.get_current(PROJECT, "qubit_frequency", "Q0", chip_id="chip-B")

        assert on_a is not None and on_a.entity_id == a.entity_id
        assert on_b is not None and on_b.entity_id == b.entity_id
        assert repo.get_current(PROJECT, "qubit_frequency", "Q0", chip_id="chip-C") is None

    def test_get_current_without_chip_keeps_legacy_callers_working(self, repo):
        legacy = _create(repo, chip_id="", execution_id="legacy")

        current = repo.get_current(PROJECT, "qubit_frequency", "Q0")

        assert current is not None and current.entity_id == legacy.entity_id

    def test_invalidate_current_on_one_chip_keeps_the_other_chip_current(self, repo):
        a = _create(repo, chip_id="chip-A", execution_id="a")
        b = _create(repo, chip_id="chip-B", execution_id="b")

        repo.invalidate_current(
            project_id=PROJECT, parameter_name="qubit_frequency", qid="Q0", chip_id="chip-A"
        )

        assert _stored(a.entity_id).valid_until is not None
        assert _stored(b.entity_id).valid_until is None

    def test_invalidate_current_without_chip_ends_every_chip(self, repo):
        _create(repo, chip_id="chip-A", execution_id="a")
        _create(repo, chip_id="chip-B", execution_id="b")

        repo.invalidate_current(project_id=PROJECT, parameter_name="qubit_frequency", qid="Q0")

        assert _current_entity_ids() == []

    def test_invalidate_current_ends_every_duplicate_current_version(self, repo):
        # Two current versions can exist after an earlier race; one update ends both.
        for version in (1, 2):
            ParameterVersionDocument(
                entity_id=f"qubit_frequency:Q0:e{version}:t",
                parameter_name="qubit_frequency",
                qid="Q0",
                value=1.0,
                version=version,
                execution_id=f"e{version}",
                task_id="t",
                project_id=PROJECT,
                chip_id="chip-A",
            ).insert()
        at = datetime(2026, 1, 1, tzinfo=UTC)

        repo.invalidate_current(
            project_id=PROJECT,
            parameter_name="qubit_frequency",
            qid="Q0",
            invalidated_at=at,
            chip_id="chip-A",
        )

        assert _current_entity_ids("chip-A") == []

    def test_get_versions_many_does_not_cross_chips(self, repo):
        a = _create(repo, chip_id="chip-A", execution_id="a")
        _create(repo, chip_id="chip-B", execution_id="b")

        found = repo.get_versions_many(PROJECT, keys=[("chip-A", "qubit_frequency", "Q0", 1)])

        assert [doc.entity_id for doc in found] == [a.entity_id]

    def test_get_current_many_does_not_cross_chips(self, repo):
        _create(repo, chip_id="chip-A", execution_id="a")
        b = _create(repo, chip_id="chip-B", execution_id="b")

        found = repo.get_current_many(PROJECT, keys=[("chip-B", "qubit_frequency", "Q0")])

        assert [doc.entity_id for doc in found] == [b.entity_id]

    def test_get_recent_by_task_name_filters_by_chip(self, init_db):
        repo = MongoParameterVersionRepository()
        for chip_id in ("chip-A", "chip-B"):
            repo.create_version(
                parameter_name="qubit_frequency",
                qid="Q0",
                value=1.0,
                execution_id=f"manual-{chip_id}",
                task_id="task-1",
                project_id=PROJECT,
                task_name="ManualParameterEdit",
                chip_id=chip_id,
            )

        scoped = repo.get_recent_by_task_name(
            project_id=PROJECT,
            qid="Q0",
            task_name="ManualParameterEdit",
            limit=10,
            chip_id="chip-B",
        )
        unscoped = repo.get_recent_by_task_name(
            project_id=PROJECT, qid="Q0", task_name="ManualParameterEdit", limit=10
        )

        assert [doc.chip_id for doc in scoped] == ["chip-B"]
        assert sorted(doc.chip_id for doc in unscoped) == ["chip-A", "chip-B"]

    def test_get_recent_changes_keeps_versions_since_the_cutoff(self, repo):
        now = datetime(2026, 3, 1, tzinfo=UTC)
        for version, age in ((2, timedelta(hours=1)), (3, timedelta(hours=48))):
            ParameterVersionDocument(
                entity_id=f"t1:Q0:e{version}:t",
                parameter_name="t1",
                qid="Q0",
                value=1.0,
                version=version,
                valid_from=now - age,
                execution_id=f"e{version}",
                task_id="t",
                project_id=PROJECT,
            ).insert()

        recent = repo.get_recent_changes(PROJECT, limit=10, since=now - timedelta(hours=24))

        assert [doc.version for doc in recent] == [2]

    def test_recent_versions_bulk_groups_and_filters_by_chip(self, repo):
        with patch.object(
            ParameterVersionDocument,
            "aggregate",
            return_value=MagicMock(run=MagicMock(return_value=[])),
        ) as aggregate:
            repo.get_recent_versions_bulk(PROJECT, chip_id="chip-A")

        pipeline = aggregate.call_args.args[0]
        assert pipeline[0]["$match"] == {"project_id": PROJECT, "chip_id": "chip-A"}
        assert pipeline[1]["$group"]["_id"] == {
            "chip_id": "$chip_id",
            "parameter_name": "$parameter_name",
            "qid": "$qid",
        }
        assert pipeline[2]["$project"]["chip_id"] == "$_id.chip_id"


class TestCreateVersionConcurrency:
    def test_recording_the_same_entity_again_returns_the_stored_version(self, repo):
        first = _create(repo, chip_id="chip-A", execution_id="e1", value=1.0)

        again = _create(repo, chip_id="chip-A", execution_id="e1", value=2.0)

        assert again.entity_id == first.entity_id
        assert again.version == first.version
        assert again.value == 1.0
        assert ParameterVersionDocument.find({"project_id": PROJECT}).count() == 1
        assert _stored(first.entity_id).valid_until is None

    def test_a_version_number_taken_concurrently_is_retried(self, repo):
        _create(repo, chip_id="chip-A", execution_id="e1")
        real_next_version = parameter_version._next_version
        stale = iter([1])

        def next_version(**kwargs: Any) -> int:
            # The first read is stale, as when another writer inserted version 1 meanwhile.
            return next(stale, None) or real_next_version(**kwargs)

        with patch.object(parameter_version, "_next_version", side_effect=next_version):
            created = _create(repo, chip_id="chip-A", execution_id="e2")

        assert created.version == 2
        assert _current_entity_ids("chip-A") == [created.entity_id]

    def test_exhausted_retries_raise_and_keep_the_current_version(self, repo):
        existing = _create(repo, chip_id="chip-A", execution_id="e1")

        with (
            patch.object(parameter_version, "_next_version", return_value=1),
            pytest.raises(DuplicateKeyError),
        ):
            _create(repo, chip_id="chip-A", execution_id="e2")

        assert _current_entity_ids("chip-A") == [existing.entity_id]

    def test_a_failed_insert_keeps_the_current_version(self, repo):
        existing = _create(repo, chip_id="chip-A", execution_id="e1")

        with (
            patch.object(ParameterVersionDocument, "insert", side_effect=RuntimeError("down")),
            pytest.raises(RuntimeError, match="down"),
        ):
            _create(repo, chip_id="chip-A", execution_id="e2")

        assert _current_entity_ids("chip-A") == [existing.entity_id]

    def test_a_retry_after_a_failed_invalidation_supersedes_the_older_version(self, repo):
        older = _create(repo, chip_id="chip-A", execution_id="e1")

        with (
            patch.object(
                parameter_version,
                "_invalidate_current",
                side_effect=RuntimeError("down"),
            ),
            pytest.raises(RuntimeError, match="down"),
        ):
            _create(repo, chip_id="chip-A", execution_id="e2")
        # The insert landed but the older version is still current.
        assert len(_current_entity_ids("chip-A")) == 2

        retried = _create(repo, chip_id="chip-A", execution_id="e2")

        assert retried.version == 2
        assert _current_entity_ids("chip-A") == [retried.entity_id]
        assert _stored(older.entity_id).valid_until is not None

    def test_a_delayed_writer_never_inverts_the_superseded_validity_interval(self, repo):
        v1_time = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
        delayed_time = v1_time - timedelta(seconds=10)
        clock = "qdash.repository.provenance.parameter_version.now"

        with patch(clock, return_value=v1_time):
            v1 = _create(repo, chip_id="chip-A", execution_id="e1")
        with patch(clock, return_value=delayed_time):
            v2 = _create(repo, chip_id="chip-A", execution_id="e2")

        superseded = _stored(v1.entity_id)
        assert superseded.valid_until is not None
        valid_from = superseded.valid_from.replace(tzinfo=UTC)
        valid_until = superseded.valid_until.replace(tzinfo=UTC)
        assert valid_until >= valid_from
        assert _stored(v2.entity_id).valid_from.replace(tzinfo=UTC) >= valid_from

    def test_an_older_writer_does_not_invalidate_a_newer_concurrent_version(self, repo):
        older = _create(repo, chip_id="chip-A", execution_id="e1")
        newer = ParameterVersionDocument(
            entity_id="qubit_frequency:Q0:e3:task-1",
            parameter_name="qubit_frequency",
            qid="Q0",
            value=3.0,
            version=5,
            execution_id="e3",
            task_id="task-1",
            project_id=PROJECT,
            chip_id="chip-A",
        ).insert()

        # A writer that read its next version before the newer one was inserted.
        with patch.object(parameter_version, "_next_version", return_value=2):
            late = _create(repo, chip_id="chip-A", execution_id="e2")

        assert _stored(older.entity_id).valid_until is not None
        assert _stored(newer.entity_id).valid_until is None
        assert _stored(late.entity_id).valid_until is None


class TestParameterVersionIndexMigration:
    def test_legacy_unique_index_is_replaced_by_the_chip_scoped_one(self, init_db):
        collection = init_db["parameter_versions"]
        collection.drop_indexes()
        collection.create_index(
            [
                ("project_id", ASCENDING),
                ("parameter_name", ASCENDING),
                ("qid", ASCENDING),
                ("version", ASCENDING),
            ],
            unique=True,
        )

        _prepare_parameter_version_indexes(init_db)
        init_odm(database=init_db, document_models=[ParameterVersionDocument])

        indexes = collection.index_information()
        assert LEGACY_INDEX not in indexes
        assert indexes["project_id_1_chip_id_1_parameter_name_1_qid_1_version_1"]["unique"]

    def test_the_same_version_on_two_chips_is_allowed_after_migration(self, init_db):
        for chip_id in ("chip-A", "chip-B"):
            ParameterVersionDocument(
                entity_id=f"qubit_frequency:Q0:{chip_id}:t",
                parameter_name="qubit_frequency",
                qid="Q0",
                value=1.0,
                version=1,
                execution_id=chip_id,
                task_id="t",
                project_id=PROJECT,
                chip_id=chip_id,
            ).insert()

        assert ParameterVersionDocument.find({"version": 1}).count() == 2

    def test_migration_is_a_no_op_without_the_legacy_index(self, init_db):
        before = init_db["parameter_versions"].index_information()

        _prepare_parameter_version_indexes(init_db)

        assert init_db["parameter_versions"].index_information() == before
