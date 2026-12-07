"""HTTP endpoints of read-only AI diagnoses of executions."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from qdash.agent.config import AgentConfig
from qdash.datamodel.task import TaskWarning
from tests.qdash.api.routers.test_calibration_sessions import (  # noqa: F401 - fixture
    CHIP,
    _headers,
    lab,
)
from tests.qdash.api.services.test_execution_triage_service import _execution, _task

pytestmark = pytest.mark.usefixtures("lab")

AGENT = "qdash.api.services.execution_triage_service.load_agent_config"
EXECUTE = "qdash.api.services.execution_triage_service.ExecutionTriageService.execute"


def _warned(task_id: str = "spec-12", qid: str = "12") -> None:
    _task(
        task_id,
        "CheckQubitSpectroscopy",
        qid,
        0,
        warnings=[TaskWarning(code="low_quality_level", message="f01_quality_level=1 (<= 2)")],
    )


def _post(
    test_client,
    execution_id: str = "ex-1",
    *,
    body: dict[str, Any] | None = None,
    user: str = "owner",
    agent_enabled: bool = True,
):
    execute = AsyncMock(return_value=None)
    with (
        patch(AGENT, new=lambda: AgentConfig(enabled=agent_enabled)),
        patch(EXECUTE, new=execute),
    ):
        response = test_client.post(
            f"/executions/{execution_id}/triage",
            headers=_headers(user),
            **({"json": body} if body is not None else {}),
        )
    return response, execute


class TestTriageExecution:
    def test_a_flagged_execution_starts_a_read_only_diagnosis(self, test_client):
        _execution()
        _warned()

        response, execute = _post(test_client, user="colleague")

        assert response.status_code == 202, response.text
        body = response.json()
        assert body["status"] == "pending"
        assert body["mode"] == "triage_only"
        assert body["execution_id"] == "ex-1"
        assert body["execution_name"] == "bringup"
        assert body["chip_id"] == CHIP
        assert body["triggered_by"] == "colleague"
        assert body["flagged_qids"] == ["12"]
        assert body["qid"] is None
        assert body["task_id"] is None
        assert body["evaluation_id"].startswith("etr_")
        execute.assert_awaited_once()

    def test_a_clean_execution_is_skipped_without_the_agent(self, test_client):
        _execution(status="completed")
        _task("spec-0", "CheckQubitSpectroscopy", "0", 0)

        response, execute = _post(test_client)

        assert response.status_code == 202, response.text
        assert response.json()["status"] == "skipped_clean"
        execute.assert_not_awaited()

    def test_a_scoped_diagnosis_keeps_its_scope(self, test_client):
        _execution()
        _warned()
        _warned("spec-14", "14")

        response, _ = _post(test_client, body={"qid": "14", "task_id": "spec-14"})

        assert response.status_code == 202, response.text
        body = response.json()
        assert body["qid"] == "14"
        assert body["task_id"] == "spec-14"
        assert body["flagged_task_ids"] == ["spec-14"]

    def test_a_diagnosis_already_active_is_refused(self, test_client):
        _execution()
        _warned()

        first, _ = _post(test_client)
        second, execute = _post(test_client)

        assert first.status_code == 202
        assert second.status_code == 409
        assert "already running" in second.json()["detail"]
        execute.assert_not_awaited()

    def test_refusals(self, test_client):
        _execution()
        _warned()
        _execution("ex-running", status="running")

        disabled, _ = _post(test_client, agent_enabled=False)
        viewer, _ = _post(test_client, user="viewer")
        missing, _ = _post(test_client, "ex-missing")
        running, _ = _post(test_client, "ex-running")
        no_task, _ = _post(test_client, body={"task_id": "missing"})
        empty_qid, _ = _post(test_client, body={"qid": ""})

        assert disabled.status_code == 400
        assert viewer.status_code == 403
        assert missing.status_code == 404
        assert running.status_code == 409
        assert "has not ended" in running.json()["detail"]
        assert no_task.status_code == 404
        assert empty_qid.status_code == 422

    def test_every_conflict_is_documented(self, test_client):
        operation = test_client.get("/openapi.json").json()["paths"][
            "/executions/{execution_id}/triage"
        ]["post"]
        described = operation["responses"]["409"]["description"]
        for case in ("has not ended", "already pending or running"):
            assert case in described


class TestReadDiagnoses:
    def test_the_execution_returns_its_latest_whole_diagnosis(self, test_client):
        _execution()
        _warned()
        whole, _ = _post(test_client)
        scoped, _ = _post(test_client, body={"qid": "12"})

        response = test_client.get("/executions/ex-1/triage", headers=_headers("viewer"))

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["execution_id"] == "ex-1"
        assert body["latest"]["evaluation_id"] == whole.json()["evaluation_id"]
        assert {item["evaluation_id"] for item in body["evaluations"]} == {
            whole.json()["evaluation_id"],
            scoped.json()["evaluation_id"],
        }
        missing = test_client.get("/executions/ex-missing/triage", headers=_headers())
        assert missing.status_code == 404

    def test_an_execution_without_diagnoses_has_no_latest(self, test_client):
        _execution()

        response = test_client.get("/executions/ex-1/triage", headers=_headers())

        assert response.status_code == 200
        assert response.json() == {"execution_id": "ex-1", "latest": None, "evaluations": []}

    def test_the_project_list_filters_by_chip_status_and_execution(self, test_client):
        _execution()
        _warned()
        _execution("ex-2", status="completed")
        _task("ok-0", "CheckRabi", "0", 0, execution_id="ex-2")
        _post(test_client)
        _post(test_client, "ex-2")

        def listed(**params: Any) -> dict[str, Any]:
            response = test_client.get(
                "/evaluations/executions", headers=_headers("viewer"), params=params
            )
            assert response.status_code == 200, response.text
            return response.json()

        everything = listed()
        assert everything["total"] == 2
        assert everything["skip"] == 0
        assert everything["limit"] == 20
        assert everything["has_more"] is False
        assert {item["execution_id"] for item in everything["evaluations"]} == {"ex-1", "ex-2"}
        assert [item["execution_id"] for item in listed(status="skipped_clean")["evaluations"]] == [
            "ex-2"
        ]
        assert [item["execution_id"] for item in listed(execution_id="ex-1")["evaluations"]] == [
            "ex-1"
        ]
        assert listed(chip_id="16Qv1")["total"] == 0
        assert listed(limit=1)["has_more"] is True
        other = test_client.get("/evaluations/executions", headers=_headers(project_id="lab-b"))
        assert other.json()["total"] == 0
