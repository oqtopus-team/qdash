"""Tests for the activity-origin provenance lineage endpoint."""

from datetime import UTC, datetime

import pytest

from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.dbmodel.provenance.provenance import (
    ActivityDocument,
    ParameterVersionDocument,
    ProvenanceRelationDocument,
    ProvenanceRelationType,
)

PROJECT_ID = "test_project"
CHIP_ID = "chip-001"


@pytest.fixture
def auth_headers(init_db):
    user = UserDocument(
        username="test_user",
        hashed_password="hashed",
        access_token="test_token",
        default_project_id=PROJECT_ID,
        system_info=SystemInfoModel(),
    )
    user.insert()
    ProjectDocument(
        project_id=PROJECT_ID,
        name="Test Project",
        owner_user_id=user.user_id,
        owner_username="test_user",
    ).insert()
    ProjectMembershipDocument(
        project_id=PROJECT_ID,
        user_id=user.user_id,
        username="test_user",
        role=ProjectRole.OWNER,
        status="active",
        invited_by_user_id=user.user_id,
        invited_by="test_user",
    ).insert()
    return {"Authorization": "Bearer test_token", "X-Project-Id": PROJECT_ID}


def _activity(execution_id: str, task_id: str, task_name: str, status: str, **kw):
    doc = ActivityDocument(
        activity_id=f"{execution_id}:{task_id}",
        execution_id=execution_id,
        task_id=task_id,
        task_name=task_name,
        task_type="qubit",
        qid="Q0",
        started_at=datetime(2025, 1, 1, 10, 0, 0, tzinfo=UTC),
        status=status,
        project_id=kw.get("project_id", PROJECT_ID),
        chip_id=kw.get("chip_id", CHIP_ID),
    )
    doc.insert()
    return doc


def _entity(parameter_name: str, execution_id: str, task_id: str, task_name: str, value: float):
    doc = ParameterVersionDocument(
        entity_id=f"{parameter_name}:Q0:{execution_id}:{task_id}",
        parameter_name=parameter_name,
        qid="Q0",
        value=value,
        unit="GHz",
        version=1,
        execution_id=execution_id,
        task_id=task_id,
        task_name=task_name,
        project_id=PROJECT_ID,
        chip_id=CHIP_ID,
    )
    doc.insert()
    return doc


def _relation(
    relation_type, source_type, source_id, target_type, target_id, execution_id, suffix=""
):
    ProvenanceRelationDocument(
        relation_id=f"{relation_type.value}:{source_id}:{target_id}{suffix}",
        relation_type=relation_type,
        source_type=source_type,
        source_id=source_id,
        target_type=target_type,
        target_id=target_id,
        project_id=PROJECT_ID,
        execution_id=execution_id,
        confidence=1.0,
    ).insert()


@pytest.fixture
def failed_task_chain(auth_headers):
    """A failed DRAG task that used a Rabi output, which used a frequency from an older run.

    exec-002:task-drag (failed, no outputs)
      used -> rabi_amplitude:Q0:exec-002:task-rabi
        wasGeneratedBy -> exec-002:task-rabi
          used -> qubit_frequency:Q0:exec-001:task-freq
            wasGeneratedBy -> exec-001:task-freq
    """
    _activity("exec-001", "task-freq", "CheckQubitFrequency", "completed")
    _activity("exec-002", "task-rabi", "CheckRabi", "completed")
    _activity("exec-002", "task-drag", "CreateDRAGHPIPulse", "failed")
    freq = _entity("qubit_frequency", "exec-001", "task-freq", "CheckQubitFrequency", 5.0)
    rabi = _entity("rabi_amplitude", "exec-002", "task-rabi", "CheckRabi", 0.3)
    _relation(
        ProvenanceRelationType.GENERATED_BY,
        "entity",
        freq.entity_id,
        "activity",
        "exec-001:task-freq",
        "exec-001",
    )
    _relation(
        ProvenanceRelationType.USED,
        "activity",
        "exec-002:task-rabi",
        "entity",
        freq.entity_id,
        "exec-002",
    )
    _relation(
        ProvenanceRelationType.GENERATED_BY,
        "entity",
        rabi.entity_id,
        "activity",
        "exec-002:task-rabi",
        "exec-002",
    )
    _relation(
        ProvenanceRelationType.USED,
        "activity",
        "exec-002:task-drag",
        "entity",
        rabi.entity_id,
        "exec-002",
    )
    return auth_headers


def test_failed_task_lineage_traces_inputs_across_executions(test_client, failed_task_chain):
    response = test_client.get(
        "/provenance/activities/exec-002/task-drag/lineage",
        headers=failed_task_chain,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["origin"]["node_type"] == "activity"
    assert data["origin"]["node_id"] == "exec-002:task-drag"
    assert data["origin"]["activity"]["status"] == "failed"

    nodes = {n["node_id"]: n for n in data["nodes"]}
    assert nodes["rabi_amplitude:Q0:exec-002:task-rabi"]["depth"] == 1
    assert nodes["exec-002:task-rabi"]["depth"] == 2
    assert nodes["qubit_frequency:Q0:exec-001:task-freq"]["depth"] == 3
    assert nodes["exec-001:task-freq"]["depth"] == 4

    upstream = nodes["qubit_frequency:Q0:exec-001:task-freq"]["entity"]
    assert upstream["task_id"] == "task-freq"
    assert upstream["execution_id"] == "exec-001"
    assert upstream["chip_id"] == CHIP_ID
    producer = nodes["exec-001:task-freq"]["activity"]
    assert producer["execution_id"] == "exec-001"
    assert producer["status"] == "completed"

    relations = {(e["source_id"], e["relation_type"], e["target_id"]) for e in data["edges"]}
    assert (
        "exec-002:task-drag",
        "used",
        "rabi_amplitude:Q0:exec-002:task-rabi",
    ) in relations


def test_activity_lineage_respects_max_depth(test_client, failed_task_chain):
    response = test_client.get(
        "/provenance/activities/exec-002/task-drag/lineage?max_depth=2",
        headers=failed_task_chain,
    )

    assert response.status_code == 200
    data = response.json()
    node_ids = {n["node_id"] for n in data["nodes"]}
    assert "exec-002:task-rabi" in node_ids
    assert "qubit_frequency:Q0:exec-001:task-freq" not in node_ids
    # The boundary activity's used edge leads past max_depth, so it is not returned.
    for edge in data["edges"]:
        assert edge["source_id"] in node_ids
        assert edge["target_id"] in node_ids


@pytest.fixture
def converging_chain(auth_headers):
    """The origin used `a` and `b` directly, and `a`'s producer also used `b`.

    exec-2:task-0 --used--> a --generatedBy--> exec-2:task-a --used--> b
    exec-2:task-0 --used--> b --generatedBy--> exec-1:task-b --used--> c
    """
    _activity("exec-2", "task-0", "CreateDRAGHPIPulse", "failed")
    _activity("exec-2", "task-a", "CheckRabi", "completed")
    _activity("exec-1", "task-b", "CheckQubitFrequency", "completed")
    a = _entity("a", "exec-2", "task-a", "CheckRabi", 0.3)
    b = _entity("b", "exec-1", "task-b", "CheckQubitFrequency", 5.0)
    c = _entity("c", "exec-0", "task-c", "CheckResonatorFrequency", 10.0)
    used, generated = ProvenanceRelationType.USED, ProvenanceRelationType.GENERATED_BY
    # Inserted so that a depth-first walk reaches b through a before the direct edge.
    _relation(used, "activity", "exec-2:task-0", "entity", a.entity_id, "exec-2")
    _relation(used, "activity", "exec-2:task-0", "entity", b.entity_id, "exec-2")
    _relation(generated, "entity", a.entity_id, "activity", "exec-2:task-a", "exec-2")
    _relation(used, "activity", "exec-2:task-a", "entity", b.entity_id, "exec-2")
    _relation(generated, "entity", b.entity_id, "activity", "exec-1:task-b", "exec-1")
    _relation(used, "activity", "exec-1:task-b", "entity", c.entity_id, "exec-1")
    # A duplicate record of the same relation is returned as one edge.
    _relation(used, "activity", "exec-2:task-0", "entity", b.entity_id, "exec-2", suffix=":dup")
    return auth_headers


def test_converging_paths_keep_ancestors_within_max_depth(test_client, converging_chain):
    response = test_client.get(
        "/provenance/activities/exec-2/task-0/lineage?max_depth=3",
        headers=converging_chain,
    )

    assert response.status_code == 200
    data = response.json()
    depths = {n["node_id"]: n["depth"] for n in data["nodes"]}
    # b is a direct input (depth 1), so its producer and that producer's input stay in range.
    assert depths["b:Q0:exec-1:task-b"] == 1
    assert depths["exec-1:task-b"] == 2
    assert depths["c:Q0:exec-0:task-c"] == 3
    assert depths["exec-2:task-a"] == 2

    edges = [(e["source_id"], e["relation_type"], e["target_id"]) for e in data["edges"]]
    assert len(edges) == len(set(edges))
    assert ("exec-2:task-0", "used", "b:Q0:exec-1:task-b") in edges
    assert ("exec-2:task-a", "used", "b:Q0:exec-1:task-b") in edges
    for source, _, target in edges:
        assert source in depths
        assert target in depths


def test_lineage_terminates_on_a_cycle_and_returns_each_edge_once(test_client, auth_headers):
    x = _entity("x", "exec-1", "task-x", "CheckRabi", 1.0)
    y = _entity("y", "exec-1", "task-y", "CheckRabi", 2.0)
    derived = ProvenanceRelationType.DERIVED_FROM
    _relation(derived, "entity", x.entity_id, "entity", y.entity_id, "exec-1")
    _relation(derived, "entity", y.entity_id, "entity", x.entity_id, "exec-1")

    response = test_client.get(
        f"/provenance/lineage/{x.entity_id}?max_depth=10",
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    assert {n["node_id"]: n["depth"] for n in data["nodes"]} == {
        x.entity_id: 0,
        y.entity_id: 1,
    }
    assert sorted((e["source_id"], e["target_id"]) for e in data["edges"]) == sorted(
        [(x.entity_id, y.entity_id), (y.entity_id, x.entity_id)]
    )


def test_activity_lineage_missing_activity_returns_404(test_client, auth_headers):
    response = test_client.get(
        "/provenance/activities/exec-404/task-404/lineage",
        headers=auth_headers,
    )

    assert response.status_code == 404
    assert "not found" in response.json()["detail"].lower()


def test_activity_lineage_hides_other_project_activity(test_client, auth_headers):
    _activity("exec-x", "task-x", "CheckRabi", "failed", project_id="other_project")

    response = test_client.get(
        "/provenance/activities/exec-x/task-x/lineage",
        headers=auth_headers,
    )

    assert response.status_code == 404


def test_activity_lineage_rejects_invalid_depth(test_client, failed_task_chain):
    response = test_client.get(
        "/provenance/activities/exec-002/task-drag/lineage?max_depth=21",
        headers=failed_task_chain,
    )

    assert response.status_code == 422
