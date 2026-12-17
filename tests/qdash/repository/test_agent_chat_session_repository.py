"""Tests for the chat session and pipeline launch repositories' idempotent inserts."""

from __future__ import annotations

from typing import Any

from qdash.datamodel.launch_origin import LaunchSource, ReportedLaunchOrigin
from qdash.dbmodel.pipeline_launch import PipelineLaunchDocument
from qdash.repository.agent_chat_session import MongoAgentChatSessionRepository
from qdash.repository.pipeline_launch import MongoPipelineLaunchRepository, PipelineLaunchRecord


def test_insert_if_absent_creates_a_chat_session_once(init_db: Any) -> None:
    repo = MongoAgentChatSessionRepository()

    assert repo.insert_if_absent(username="alice", session_id="s-1", title="Analysis")
    assert not repo.insert_if_absent(username="alice", session_id="s-1", title="Other")

    stored = repo.find("alice", "s-1")
    assert stored is not None
    assert stored.title == "Analysis"
    assert repo.find("bob", "s-1") is None


def test_insert_once_stores_one_launch_report_per_flow_run(init_db: Any) -> None:
    repo = MongoPipelineLaunchRepository()

    def launch(requested_by: str) -> PipelineLaunchRecord:
        return PipelineLaunchRecord(
            project_id="proj-1",
            chip_id="chip-1",
            flow_run_id="fr-1",
            requested_by=requested_by,
            reported_origin=ReportedLaunchOrigin(
                source=LaunchSource.AGENT_TOOL, tool="qdash_run_pipeline"
            ),
        )

    assert repo.insert_once(launch("alice"))
    assert not repo.insert_once(launch("bob"))
    stored = PipelineLaunchDocument.find({"flow_run_id": "fr-1"}).to_list()
    assert [doc.requested_by for doc in stored] == ["alice"]
