"""Tests for the flow repository's field-scoped updates."""

from __future__ import annotations

from typing import Any

import pytest

from qdash.dbmodel.execution.flow import FlowDocument
from qdash.repository.flow import DuplicateFlowError, MongoFlowRepository


def _create(repo: MongoFlowRepository) -> FlowDocument:
    return repo.create_flow(
        project_id="project-1",
        name="my_flow",
        username="alice",
        chip_id="64Qv3",
        description="original",
        flow_function_name="my_flow",
        default_parameters={},
        file_path="flows/my_flow.py",
        deployment_id="dep-1",
        tags=["a"],
    )


def _raw(flow: FlowDocument) -> dict[str, Any]:
    raw: dict[str, Any] | None = FlowDocument.get_collection().find_one({"_id": flow.id})
    assert raw is not None
    return raw


def test_update_flow_does_not_overwrite_concurrent_archive(init_db) -> None:
    repo = MongoFlowRepository()
    stale = _create(repo)
    concurrent = repo.find_by_project_and_name("project-1", "my_flow")
    assert concurrent is not None
    repo.set_archived(concurrent, is_archived=True)

    repo.update_flow(stale, deployment_id="dep-2", tags=["b"], folder="x")

    raw = _raw(stale)
    assert raw["is_archived"] is True
    assert raw["archived_at"] is not None
    assert raw["deployment_id"] == "dep-2"
    assert raw["tags"] == ["b"]
    assert raw["folder"] == "x"
    assert raw["description"] == "original"
    assert stale.deployment_id == "dep-2"
    assert stale.is_archived is True


def test_set_archived_does_not_overwrite_concurrent_metadata_update(init_db) -> None:
    repo = MongoFlowRepository()
    stale = _create(repo)
    concurrent = repo.find_by_project_and_name("project-1", "my_flow")
    assert concurrent is not None
    repo.update_flow(concurrent, deployment_id="dep-2", tags=["b"], folder="x")

    repo.set_archived(stale, is_archived=True)

    raw = _raw(stale)
    assert raw["is_archived"] is True
    assert raw["archived_at"] is not None
    assert raw["deployment_id"] == "dep-2"
    assert raw["tags"] == ["b"]
    assert raw["folder"] == "x"
    assert stale.is_archived is True
    assert stale.deployment_id == "dep-2"


def test_set_archived_keeps_first_archived_at_and_restore_clears_it(init_db) -> None:
    repo = MongoFlowRepository()
    flow = _create(repo)

    repo.set_archived(flow, is_archived=True)
    first = flow.archived_at
    assert first is not None
    repo.set_archived(flow, is_archived=True)
    assert flow.archived_at == first

    repo.set_archived(flow, is_archived=False)
    raw = _raw(flow)
    assert raw["is_archived"] is False
    assert raw["archived_at"] is None
    assert flow.archived_at is None


def test_the_stored_source_round_trips(init_db) -> None:
    repo = MongoFlowRepository()
    flow = _create(repo)
    assert repo.get_flow_code("project-1", "my_flow") == ""

    repo.update_flow(flow, code="print('v2')\n")

    assert _raw(flow)["code"] == "print('v2')\n"
    assert repo.get_flow_code("project-1", "my_flow") == "print('v2')\n"
    assert repo.get_flow_code("project-1", "missing") is None


def test_create_flow_reports_a_taken_name_as_duplicate(init_db) -> None:
    repo = MongoFlowRepository()
    _create(repo)

    with pytest.raises(DuplicateFlowError):
        _create(repo)

    assert FlowDocument.find({"project_id": "project-1", "name": "my_flow"}).count() == 1


def test_update_flow_sets_keeps_and_clears_the_target_backend(init_db) -> None:
    repo = MongoFlowRepository()
    flow = _create(repo)
    assert _raw(flow).get("backend") is None

    repo.update_flow(flow, backend="sim")
    assert _raw(flow)["backend"] == "sim"

    repo.update_flow(flow, description="edited")
    assert _raw(flow)["backend"] == "sim"
    assert flow.backend == "sim"

    repo.update_flow(flow, backend=None)
    raw = _raw(flow)
    assert "backend" in raw
    assert raw["backend"] is None
    assert flow.backend is None


def test_create_flow_stores_the_target_backend(init_db) -> None:
    repo = MongoFlowRepository()
    flow = repo.create_flow(
        project_id="project-1",
        name="sim_flow",
        username="alice",
        chip_id="64Qv3",
        description="",
        flow_function_name="sim_flow",
        default_parameters={},
        file_path="flows/sim_flow.py",
        deployment_id=None,
        tags=[],
        backend="sim",
    )

    assert _raw(flow)["backend"] == "sim"
    stored = repo.find_by_project_and_name("project-1", "sim_flow")
    assert stored is not None
    assert stored.backend == "sim"


def test_a_flow_stored_without_a_backend_reads_as_the_default(init_db) -> None:
    repo = MongoFlowRepository()
    flow = _create(repo)
    FlowDocument.get_collection().update_one({"_id": flow.id}, {"$unset": {"backend": ""}})

    stored = repo.find_by_project_and_name("project-1", "my_flow")

    assert stored is not None
    assert stored.backend is None
