"""Provenance reads compare versions on the same chip and stay inside the project."""

from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar
from unittest.mock import MagicMock

import pytest

from qdash.api.schemas.provenance import LineageNodeResponse, ParameterVersionResponse
from qdash.api.services.provenance import ProvenanceService
from qdash.api.services.provenance.graph import enrich_nodes_with_latest_version
from qdash.common.utils.datetime import now
from qdash.dbmodel.provenance.provenance import ParameterVersionDocument
from qdash.repository.provenance import (
    MongoActivityRepository,
    MongoParameterVersionRepository,
    MongoProvenanceRelationRepository,
)

PROJECT = "project-001"


def _version(
    *,
    chip_id: str,
    version: int,
    value: float,
    valid_from: datetime,
    current: bool = False,
    parameter_name: str = "t1",
    qid: str = "Q0",
    project_id: str = PROJECT,
) -> ParameterVersionDocument:
    return ParameterVersionDocument(
        entity_id=f"{parameter_name}:{qid}:{chip_id}-e{version}:task",
        parameter_name=parameter_name,
        qid=qid,
        value=value,
        version=version,
        valid_from=valid_from,
        valid_until=None if current else valid_from + timedelta(minutes=1),
        execution_id=f"{chip_id}-e{version}",
        task_id="task",
        project_id=project_id,
        chip_id=chip_id,
    ).insert()


@pytest.fixture
def service(init_db: Any) -> ProvenanceService:
    return ProvenanceService(
        parameter_version_repo=MongoParameterVersionRepository(),
        provenance_relation_repo=MongoProvenanceRelationRepository(),
        activity_repo=MongoActivityRepository(),
    )


class TestRecentChanges:
    def test_delta_is_taken_from_the_previous_version_on_the_same_chip(self, service):
        recent = now() - timedelta(hours=1)
        _version(chip_id="chip-A", version=1, value=10.0, valid_from=recent)
        _version(chip_id="chip-A", version=2, value=12.0, valid_from=recent, current=True)
        _version(chip_id="chip-B", version=1, value=100.0, valid_from=recent)
        _version(chip_id="chip-B", version=2, value=90.0, valid_from=recent, current=True)

        result = service.get_recent_changes(PROJECT, limit=10)

        by_chip = {change.chip_id: change for change in result.changes}
        assert by_chip["chip-A"].previous_value == 10.0
        assert by_chip["chip-A"].delta == pytest.approx(2.0)
        assert by_chip["chip-B"].previous_value == 100.0
        assert by_chip["chip-B"].delta == pytest.approx(-10.0)

    def test_changes_older_than_within_hours_are_left_out(self, service):
        _version(chip_id="chip-A", version=2, value=1.0, valid_from=now() - timedelta(hours=2))
        _version(chip_id="chip-A", version=3, value=1.0, valid_from=now() - timedelta(hours=30))

        within_day = service.get_recent_changes(PROJECT, limit=10, within_hours=24)
        within_week = service.get_recent_changes(PROJECT, limit=10, within_hours=168)

        assert [change.version for change in within_day.changes] == [2]
        assert sorted(change.version for change in within_week.changes) == [2, 3]


class TestRecalibrationRecommendations:
    def test_an_entity_of_another_project_is_not_used_as_the_source(self, init_db):
        foreign = _version(
            chip_id="chip-A",
            version=1,
            value=5.0,
            valid_from=now(),
            parameter_name="qubit_frequency",
            project_id="other-project",
        )
        relation_repo = MagicMock()
        relation_repo.get_impact.return_value = {"nodes": [], "edges": []}
        service = ProvenanceService(
            parameter_version_repo=MongoParameterVersionRepository(),
            provenance_relation_repo=relation_repo,
            activity_repo=MagicMock(),
        )

        result = service.get_recalibration_recommendations(PROJECT, foreign.entity_id)

        assert result.source_parameter_name == ""
        assert result.source_qid == ""
        relation_repo.get_impact.assert_called_once_with(
            project_id=PROJECT, entity_id=foreign.entity_id, max_depth=10
        )


def _entity_node(chip_id: str, version: int) -> LineageNodeResponse:
    return LineageNodeResponse(
        node_type="entity",
        node_id=f"t1:Q0:{chip_id}-e{version}:task",
        depth=0,
        entity=ParameterVersionResponse(
            entity_id=f"t1:Q0:{chip_id}-e{version}:task",
            parameter_name="t1",
            qid="Q0",
            value=1.0,
            version=version,
            valid_from=None,
            execution_id=f"{chip_id}-e{version}",
            task_id="task",
            project_id=PROJECT,
            chip_id=chip_id,
        ),
    )


class TestLatestVersionEnrichment:
    def test_staleness_compares_against_the_current_version_on_the_same_chip(self, init_db):
        _version(chip_id="chip-A", version=1, value=1.0, valid_from=now(), current=True)
        _version(chip_id="chip-B", version=1, value=1.0, valid_from=now())
        _version(chip_id="chip-B", version=7, value=1.0, valid_from=now(), current=True)
        on_a = _entity_node("chip-A", 1)
        on_b = _entity_node("chip-B", 1)

        enrich_nodes_with_latest_version(MongoParameterVersionRepository(), PROJECT, [on_a, on_b])

        # Chip B's newer version does not make chip A's current version look stale.
        assert on_a.latest_version is None
        assert on_b.latest_version == 7


class TestDegradationTrends:
    @pytest.fixture(autouse=True)
    def _metrics(self, monkeypatch):
        class _Eval:
            mode = "maximize"

        class _Meta:
            evaluation = _Eval()
            unit = "us"

        class _Config:
            qubit_metrics: ClassVar = {"t1": _Meta()}
            coupling_metrics: ClassVar = {}

        monkeypatch.setattr("qdash.api.services.provenance.trends.load_metrics_config", _Config)

    @staticmethod
    def _versions(values: list[float], chip_id: str) -> list[dict[str, Any]]:
        return [
            {
                "version": len(values) - i,
                "value": value,
                "entity_id": f"t1:Q0:{chip_id}-{i}:task",
                "valid_from": datetime(2026, 1, 1, tzinfo=UTC),
            }
            for i, value in enumerate(values)
        ]

    def test_each_chip_is_a_separate_trend(self):
        repo = MagicMock()
        # Newest first: chip A keeps falling, chip B keeps rising.
        repo.get_recent_versions_bulk.return_value = [
            {
                "chip_id": "chip-A",
                "parameter_name": "t1",
                "qid": "Q0",
                "versions": self._versions([1.0, 2.0, 3.0, 4.0], "chip-A"),
            },
            {
                "chip_id": "chip-B",
                "parameter_name": "t1",
                "qid": "Q0",
                "versions": self._versions([9.0, 8.0, 7.0, 6.0], "chip-B"),
            },
        ]
        service = ProvenanceService(
            parameter_version_repo=repo,
            provenance_relation_repo=MagicMock(),
            activity_repo=MagicMock(),
        )

        result = service.get_degradation_trends(PROJECT, min_streak=3)

        assert [(trend.chip_id, trend.qid, trend.streak_count) for trend in result.trends] == [
            ("chip-A", "Q0", 3)
        ]
