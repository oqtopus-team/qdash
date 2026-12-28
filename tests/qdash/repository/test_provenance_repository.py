"""Tests for provenance repository."""

from datetime import UTC, datetime
from typing import Literal
from unittest.mock import ANY, MagicMock, patch

import pytest

from qdash.dbmodel.provenance.provenance import (
    ActivityDocument,
    ParameterVersionDocument,
    ProvenanceRelationDocument,
    ProvenanceRelationType,
)
from qdash.repository.provenance import (
    MongoActivityRepository,
    MongoParameterVersionRepository,
    MongoProvenanceRelationRepository,
)


class TestMongoParameterVersionRepository:
    """Test MongoParameterVersionRepository."""

    @pytest.fixture
    def repo(self):
        """Create repository instance."""
        return MongoParameterVersionRepository()

    def test_get_current_delegates_to_document(self, repo):
        """Test get_current delegates to ParameterVersionDocument."""
        mock_result = MagicMock()
        with patch.object(
            ParameterVersionDocument, "get_current_version", return_value=mock_result
        ) as mock_get:
            result = repo.get_current(
                project_id="project-001",
                parameter_name="qubit_frequency",
                qid="Q0",
            )

            mock_get.assert_called_once_with(
                project_id="project-001",
                parameter_name="qubit_frequency",
                qid="Q0",
                chip_id=None,
            )
            assert result == mock_result

    def test_create_version_supersedes_older_versions_after_inserting(self, repo):
        """create_version inserts first, then invalidates the chip's older current versions."""
        # Mock the entire ParameterVersionDocument class
        with patch(
            "qdash.repository.provenance.parameter_version.ParameterVersionDocument"
        ) as MockDocument:
            MockDocument.get_next_version.return_value = 2
            MockDocument.latest_current_valid_from.return_value = None
            MockDocument.generate_entity_id.return_value = "qubit_frequency:Q0:exec-001:task-001"

            mock_instance = MagicMock()
            mock_instance.entity_id = "qubit_frequency:Q0:exec-001:task-001"
            mock_instance.version = 2
            MockDocument.return_value = mock_instance

            entity = repo.create_version(
                parameter_name="qubit_frequency",
                qid="Q0",
                value=5.0,
                execution_id="exec-001",
                task_id="task-001",
                project_id="project-001",
                task_name="CheckQubit",
                chip_id="chip-001",
                unit="GHz",
                error=0.01,
                value_type="float",
            )

            MockDocument.get_next_version.assert_called_once_with(
                project_id="project-001",
                parameter_name="qubit_frequency",
                qid="Q0",
                chip_id="chip-001",
            )
            MockDocument.invalidate_current.assert_called_once_with(
                project_id="project-001",
                parameter_name="qubit_frequency",
                qid="Q0",
                invalidated_at=ANY,
                chip_id="chip-001",
                exclude_entity_id="qubit_frequency:Q0:exec-001:task-001",
                below_version=2,
            )
            mock_instance.insert.assert_called_once()
            assert entity.entity_id == "qubit_frequency:Q0:exec-001:task-001"


class TestMongoProvenanceRelationRepository:
    """Test MongoProvenanceRelationRepository."""

    @pytest.fixture
    def repo(self):
        """Create repository instance."""
        return MongoProvenanceRelationRepository()

    def test_create_relation_delegates_to_document(self, repo):
        """Test create_relation delegates to ProvenanceRelationDocument."""
        mock_result = MagicMock()
        with patch.object(
            ProvenanceRelationDocument, "create_relation", return_value=mock_result
        ) as mock_create:
            result = repo.create_relation(
                relation_type=ProvenanceRelationType.GENERATED_BY,
                source_type="entity",
                source_id="entity-001",
                target_type="activity",
                target_id="activity-001",
                project_id="project-001",
                execution_id="exec-001",
            )

            mock_create.assert_called_once_with(
                relation_type=ProvenanceRelationType.GENERATED_BY,
                source_type="entity",
                source_id="entity-001",
                target_type="activity",
                target_id="activity-001",
                project_id="project-001",
                execution_id="exec-001",
            )
            assert result == mock_result

    def test_count_by_type_counts_known_types_in_one_aggregation(self, repo, init_db):
        """Only present, known relation types are counted, in declaration order."""
        rows = [
            ("project-001", ProvenanceRelationType.DERIVED_FROM.value),
            ("project-001", ProvenanceRelationType.USED.value),
            ("project-001", ProvenanceRelationType.DERIVED_FROM.value),
            ("project-001", "unknownRelation"),
            ("project-002", ProvenanceRelationType.GENERATED_BY.value),
        ]
        ProvenanceRelationDocument.get_collection().insert_many(
            [
                {"relation_id": f"rel-{i}", "project_id": project_id, "relation_type": rel_type}
                for i, (project_id, rel_type) in enumerate(rows)
            ]
        )

        with patch.object(
            ProvenanceRelationDocument, "find", side_effect=AssertionError("count per type")
        ):
            counts = repo.count_by_type("project-001")

        assert list(counts.items()) == [
            (ProvenanceRelationType.USED.value, 1),
            (ProvenanceRelationType.DERIVED_FROM.value, 2),
        ]
        assert repo.count_by_type("project-missing") == {}


class TestMongoActivityRepository:
    """Test MongoActivityRepository."""

    @pytest.fixture
    def repo(self):
        """Create repository instance."""
        return MongoActivityRepository()

    def test_create_activity_generates_activity_id(self, repo):
        """Test create_activity generates correct activity ID."""
        with patch("qdash.repository.provenance.activity.ActivityDocument") as MockDocument:
            MockDocument.find_one.return_value.run.return_value = None
            MockDocument.generate_activity_id.return_value = "exec-001:task-001"

            mock_instance = MagicMock()
            mock_instance.activity_id = "exec-001:task-001"
            MockDocument.return_value = mock_instance

            activity = repo.create_activity(
                execution_id="exec-001",
                task_id="task-001",
                task_name="CheckQubit",
                project_id="project-001",
                task_type="qubit",
                qid="Q0",
                chip_id="chip-001",
                started_at=datetime(2025, 1, 1, 10, 0, 0, tzinfo=UTC),
                ended_at=datetime(2025, 1, 1, 10, 5, 0, tzinfo=UTC),
                status="completed",
            )

            assert activity.activity_id == "exec-001:task-001"
            mock_instance.insert.assert_called_once()

    def test_create_activity_returns_existing(self, repo):
        """Test create_activity returns existing activity if found."""
        mock_existing = MagicMock()
        mock_existing.activity_id = "exec-001:task-001"

        with patch.object(ActivityDocument, "find_one") as mock_find:
            mock_find.return_value.run.return_value = mock_existing

            activity = repo.create_activity(
                execution_id="exec-001",
                task_id="task-001",
                task_name="CheckQubit",
                project_id="project-001",
                task_type="qubit",
                qid="Q0",
                chip_id="chip-001",
                started_at=datetime(2025, 1, 1, 10, 0, 0, tzinfo=UTC),
                ended_at=datetime(2025, 1, 1, 10, 5, 0, tzinfo=UTC),
                status="completed",
            )

            assert activity == mock_existing


class TestProvenanceRelationDocumentMethods:
    """Test ProvenanceRelationDocument class methods."""

    def test_generate_relation_id(self):
        """Test generate_relation_id creates correct format."""
        relation_id = ProvenanceRelationDocument.generate_relation_id(
            relation_type=ProvenanceRelationType.GENERATED_BY,
            source_id="entity-001",
            target_id="activity-001",
        )

        assert relation_id == "wasGeneratedBy:entity-001:activity-001"

    def test_generate_relation_id_used(self):
        """Test generate_relation_id for USED relation."""
        relation_id = ProvenanceRelationDocument.generate_relation_id(
            relation_type=ProvenanceRelationType.USED,
            source_id="activity-001",
            target_id="entity-001",
        )

        assert relation_id == "used:activity-001:entity-001"

    def test_generate_relation_id_derived_from(self):
        """Test generate_relation_id for DERIVED_FROM relation."""
        relation_id = ProvenanceRelationDocument.generate_relation_id(
            relation_type=ProvenanceRelationType.DERIVED_FROM,
            source_id="entity-002",
            target_id="entity-001",
        )

        assert relation_id == "wasDerivedFrom:entity-002:entity-001"


class TestParameterVersionDocumentMethods:
    """Test ParameterVersionDocument class methods."""

    def test_generate_entity_id(self):
        """Test generate_entity_id creates correct format."""
        entity_id = ParameterVersionDocument.generate_entity_id(
            parameter_name="qubit_frequency",
            qid="Q0",
            execution_id="exec-001",
            task_id="task-001",
        )

        assert entity_id == "qubit_frequency:Q0:exec-001:task-001"

    def test_generate_entity_id_with_coupling(self):
        """Test generate_entity_id with coupling qid."""
        entity_id = ParameterVersionDocument.generate_entity_id(
            parameter_name="coupling_strength",
            qid="Q0-Q1",
            execution_id="exec-001",
            task_id="task-002",
        )

        assert entity_id == "coupling_strength:Q0-Q1:exec-001:task-002"


class TestActivityDocumentMethods:
    """Test ActivityDocument class methods."""

    def test_generate_activity_id(self):
        """Test generate_activity_id creates correct format."""
        activity_id = ActivityDocument.generate_activity_id(
            execution_id="exec-001",
            task_id="task-001",
        )

        assert activity_id == "exec-001:task-001"


class TestGetRecentVersionsBulk:
    """Test MongoParameterVersionRepository.get_recent_versions_bulk."""

    @pytest.fixture
    def repo(self):
        """Create repository instance."""
        return MongoParameterVersionRepository()

    def test_pipeline_construction_normal(self, repo):
        """Test normal pipeline construction and delegation."""
        mock_result = [
            {"parameter_name": "t1", "qid": "Q0", "versions": [{"value": 1}]},
        ]
        with patch.object(
            ParameterVersionDocument,
            "aggregate",
            return_value=MagicMock(run=MagicMock(return_value=mock_result)),
        ) as mock_agg:
            result = repo.get_recent_versions_bulk("project-001", versions_per_param=8)

            mock_agg.assert_called_once()
            pipeline = mock_agg.call_args[0][0]
            # First stage is $match
            assert pipeline[0]["$match"]["project_id"] == "project-001"
            assert "$in" not in str(pipeline[0]["$match"])
            assert result == mock_result
            # $topN bounds each group instead of a global sort and an unbounded $push.
            assert [next(iter(stage)) for stage in pipeline] == ["$match", "$group", "$project"]
            top_n = pipeline[1]["$group"]["versions"]["$topN"]
            assert top_n["n"] == 8
            assert top_n["sortBy"] == {"version": -1}
            assert "$push" not in str(pipeline)

    def test_pipeline_with_parameter_names_filter(self, repo):
        """Test $in filter when parameter_names is provided."""
        with patch.object(
            ParameterVersionDocument,
            "aggregate",
            return_value=MagicMock(run=MagicMock(return_value=[])),
        ) as mock_agg:
            repo.get_recent_versions_bulk(
                "project-001",
                parameter_names=["t1", "t2"],
                versions_per_param=5,
            )

            pipeline = mock_agg.call_args[0][0]
            match_stage = pipeline[0]["$match"]
            assert match_stage["parameter_name"] == {"$in": ["t1", "t2"]}

    def test_pipeline_without_parameter_names(self, repo):
        """Test no $in filter when parameter_names is None."""
        with patch.object(
            ParameterVersionDocument,
            "aggregate",
            return_value=MagicMock(run=MagicMock(return_value=[])),
        ) as mock_agg:
            repo.get_recent_versions_bulk("project-001", parameter_names=None)

            pipeline = mock_agg.call_args[0][0]
            match_stage = pipeline[0]["$match"]
            assert "parameter_name" not in match_stage


def _version(
    parameter_name: str,
    qid: str,
    version: int,
    *,
    project_id: str = "project-001",
    day: int = 1,
) -> ParameterVersionDocument:
    doc = ParameterVersionDocument(
        entity_id=f"{parameter_name}:{qid}:{project_id}:exec-{version}:task-{version}",
        parameter_name=parameter_name,
        qid=qid,
        value=float(version),
        version=version,
        valid_from=datetime(2026, 1, day, tzinfo=UTC),
        execution_id=f"exec-{version}",
        task_id=f"task-{version}",
        project_id=project_id,
    )
    doc.insert()
    return doc


class TestRecentChangeQueries:
    """Recent-change reads filter in the query and fetch predecessors in one lookup."""

    @pytest.fixture
    def repo(self):
        return MongoParameterVersionRepository()

    def test_get_recent_changes_skips_first_versions_and_filters_names(self, repo, init_db):
        _version("t1", "Q0", 1, day=5)
        _version("t1", "Q0", 2, day=2)
        _version("t1", "Q1", 3, day=4)
        _version("t2", "Q0", 4, day=6)
        _version("t1", "Q2", 2, day=3, project_id="other")

        recent = repo.get_recent_changes("project-001", limit=10, parameter_names=["t1"])

        assert [(d.parameter_name, d.qid, d.version) for d in recent] == [
            ("t1", "Q1", 3),
            ("t1", "Q0", 2),
        ]

    def test_get_recent_changes_without_names_keeps_every_parameter(self, repo, init_db):
        _version("t1", "Q0", 2, day=2)
        _version("t2", "Q0", 2, day=3)
        _version("t2", "Q1", 1, day=4)

        recent = repo.get_recent_changes("project-001", limit=1, parameter_names=None)

        assert [(d.parameter_name, d.qid) for d in recent] == [("t2", "Q0")]

    def test_get_versions_many_reads_requested_versions_in_one_query(self, repo, init_db):
        _version("t1", "Q0", 1)
        _version("t1", "Q0", 2)
        _version("t1", "Q1", 4)
        _version("t1", "Q0", 1, project_id="other")

        with patch.object(
            ParameterVersionDocument, "find", wraps=ParameterVersionDocument.find
        ) as find:
            found = repo.get_versions_many(
                "project-001",
                keys=[("", "t1", "Q0", 1), ("", "t1", "Q1", 4), ("", "t1", "Q9", 1)],
            )

        assert find.call_count == 1
        assert sorted((d.qid, d.version, d.project_id) for d in found) == [
            ("Q0", 1, "project-001"),
            ("Q1", 4, "project-001"),
        ]

    def test_get_versions_many_without_keys_skips_the_query(self, repo):
        with patch.object(ParameterVersionDocument, "find") as find:
            assert repo.get_versions_many("project-001", keys=[]) == []
        find.assert_not_called()


def _activity(activity_id: str, task_name: str) -> None:
    execution_id, task_id = activity_id.split(":")
    ActivityDocument(
        activity_id=activity_id,
        execution_id=execution_id,
        task_id=task_id,
        task_name=task_name,
        qid="Q0",
        project_id="project-001",
    ).insert()


NodeRef = tuple[Literal["entity", "activity"], str]


def _relation(
    relation_type: ProvenanceRelationType,
    source: NodeRef,
    target: NodeRef,
) -> None:
    ProvenanceRelationDocument.create_relation(
        relation_type=relation_type,
        source_type=source[0],
        source_id=source[1],
        target_type=target[0],
        target_id=target[1],
        project_id="project-001",
    )


@pytest.fixture
def provenance_chain(init_db):
    """freq v1 -> CheckRabi -> rabi v1 -> CheckT1 -> t1 v1, with rabi derived from freq."""
    freq = _version("freq", "Q0", 1)
    rabi = _version("rabi", "Q0", 1)
    t1 = _version("t1", "Q0", 1)
    _activity("exec-1:rabi", "CheckRabi")
    _activity("exec-1:t1", "CheckT1")
    entity: Literal["entity"] = "entity"
    activity: Literal["activity"] = "activity"
    _relation(ProvenanceRelationType.USED, (activity, "exec-1:rabi"), (entity, freq.entity_id))
    _relation(
        ProvenanceRelationType.GENERATED_BY, (entity, rabi.entity_id), (activity, "exec-1:rabi")
    )
    _relation(
        ProvenanceRelationType.DERIVED_FROM, (entity, rabi.entity_id), (entity, freq.entity_id)
    )
    _relation(ProvenanceRelationType.USED, (activity, "exec-1:t1"), (entity, rabi.entity_id))
    _relation(ProvenanceRelationType.GENERATED_BY, (entity, t1.entity_id), (activity, "exec-1:t1"))
    return {"freq": freq.entity_id, "rabi": rabi.entity_id, "t1": t1.entity_id}


class TestBatchedTraversal:
    """Lineage and impact read one relation query per level and hydrate nodes in batches."""

    @pytest.fixture
    def repo(self):
        return MongoProvenanceRelationRepository()

    def test_lineage_walks_back_to_the_root_with_batched_queries(self, repo, provenance_chain):
        with (
            patch.object(
                ProvenanceRelationDocument, "find", wraps=ProvenanceRelationDocument.find
            ) as find_relations,
            patch.object(
                ParameterVersionDocument, "find", wraps=ParameterVersionDocument.find
            ) as find_versions,
            patch.object(ActivityDocument, "find", wraps=ActivityDocument.find) as find_acts,
            patch.object(ParameterVersionDocument, "find_one") as find_one_version,
            patch.object(ActivityDocument, "find_one") as find_one_activity,
        ):
            graph = repo.get_lineage("project-001", provenance_chain["t1"], max_depth=10)

        ids = [node["id"] for node in graph["nodes"]]
        assert ids == [
            provenance_chain["t1"],
            "exec-1:t1",
            provenance_chain["rabi"],
            "exec-1:rabi",
            provenance_chain["freq"],
        ]
        by_id = {node["id"]: node for node in graph["nodes"]}
        assert by_id["exec-1:t1"]["metadata"]["task_name"] == "CheckT1"
        assert by_id[provenance_chain["freq"]]["metadata"]["parameter_name"] == "freq"
        assert len(graph["edges"]) == 5
        # One query per level with a non-empty frontier, the last finding nothing new.
        assert find_relations.call_count == 4
        assert find_versions.call_count == 1
        assert find_acts.call_count == 1
        find_one_version.assert_not_called()
        find_one_activity.assert_not_called()

    def test_lineage_stops_at_max_depth_and_drops_edges_to_excluded_nodes(
        self, repo, provenance_chain
    ):
        graph = repo.get_lineage("project-001", provenance_chain["t1"], max_depth=2)

        ids = {node["id"] for node in graph["nodes"]}
        assert ids == {provenance_chain["t1"], "exec-1:t1", provenance_chain["rabi"]}
        assert all(e["source"] in ids and e["target"] in ids for e in graph["edges"])

    def test_activity_lineage_starts_from_the_activity(self, repo, provenance_chain):
        graph = repo.get_activity_lineage("project-001", "exec-1:rabi", max_depth=5)

        assert [node["id"] for node in graph["nodes"]] == ["exec-1:rabi", provenance_chain["freq"]]
        assert graph["edges"] == [
            {
                "source": "exec-1:rabi",
                "target": provenance_chain["freq"],
                "relation_type": ProvenanceRelationType.USED.value,
            }
        ]

    def test_impact_reaches_descendants_once_with_batched_queries(self, repo, provenance_chain):
        with (
            patch.object(
                ProvenanceRelationDocument, "find", wraps=ProvenanceRelationDocument.find
            ) as find_relations,
            patch.object(ParameterVersionDocument, "find_one") as find_one_version,
        ):
            graph = repo.get_impact("project-001", provenance_chain["freq"], max_depth=10)

        ids = [node["id"] for node in graph["nodes"]]
        # rabi is both derived from freq and generated by an activity that used freq;
        # it is reached once, at depth 1.
        assert ids == [
            provenance_chain["freq"],
            "exec-1:rabi",
            provenance_chain["rabi"],
            "exec-1:t1",
            provenance_chain["t1"],
        ]
        edges = {(e["source"], e["target"], e["relation_type"]) for e in graph["edges"]}
        assert len(edges) == len(graph["edges"]) == 5
        assert find_relations.call_count == 4
        find_one_version.assert_not_called()

    def test_impact_respects_max_depth(self, repo, provenance_chain):
        graph = repo.get_impact("project-001", provenance_chain["freq"], max_depth=1)

        ids = {node["id"] for node in graph["nodes"]}
        assert ids == {provenance_chain["freq"], provenance_chain["rabi"], "exec-1:rabi"}
        assert all(e["source"] in ids and e["target"] in ids for e in graph["edges"])

    def test_missing_documents_keep_placeholder_nodes(self, repo, init_db):
        _relation(
            ProvenanceRelationType.DERIVED_FROM, ("entity", "child:Q0:e:t"), ("entity", "gone")
        )

        graph = repo.get_impact("project-001", "gone", max_depth=3)

        assert graph["nodes"] == [
            {"id": "gone", "type": "entity", "name": "gone", "metadata": {}},
            {"id": "child:Q0:e:t", "type": "entity", "name": "child:Q0:e:t", "metadata": {}},
        ]


class TestProvenanceRelationType:
    """Test ProvenanceRelationType enum."""

    def test_relation_type_values(self):
        """Test relation type enum values."""
        assert ProvenanceRelationType.GENERATED_BY.value == "wasGeneratedBy"
        assert ProvenanceRelationType.USED.value == "used"
        assert ProvenanceRelationType.DERIVED_FROM.value == "wasDerivedFrom"
        assert ProvenanceRelationType.ATTRIBUTED_TO.value == "wasAttributedTo"
        assert ProvenanceRelationType.INVALIDATED_BY.value == "wasInvalidatedBy"


class TestManualEditVersionQueries:
    """The parameter version reads and writes a manual calibration edit uses."""

    @staticmethod
    def _version(
        parameter_name: str, valid_from: datetime, *, task_name: str = "ManualParameterEdit"
    ) -> None:
        ParameterVersionDocument(
            entity_id=f"{parameter_name}:Q0:{valid_from.isoformat()}",
            parameter_name=parameter_name,
            qid="Q0",
            value=1.0,
            version=1,
            valid_from=valid_from,
            execution_id="exec-1",
            task_id="task-1",
            task_name=task_name,
            project_id="project-001",
        ).insert()

    def test_get_recent_by_task_name_reads_newest_first_up_to_the_limit(self, init_db):
        self._version("a", datetime(2026, 1, 1, tzinfo=UTC))
        self._version("b", datetime(2026, 1, 3, tzinfo=UTC))
        self._version("c", datetime(2026, 1, 2, tzinfo=UTC))
        self._version("d", datetime(2026, 1, 4, tzinfo=UTC), task_name="CheckRabi")

        versions = MongoParameterVersionRepository().get_recent_by_task_name(
            project_id="project-001", qid="Q0", task_name="ManualParameterEdit", limit=2
        )

        assert [v.parameter_name for v in versions] == ["b", "c"]

    def test_invalidate_current_delegates_to_the_document(self):
        with patch.object(ParameterVersionDocument, "invalidate_current") as invalidate:
            MongoParameterVersionRepository().invalidate_current(
                project_id="project-001", parameter_name="qubit_frequency", qid="Q0"
            )

        invalidate.assert_called_once_with(
            project_id="project-001",
            parameter_name="qubit_frequency",
            qid="Q0",
            invalidated_at=None,
            chip_id=None,
        )
