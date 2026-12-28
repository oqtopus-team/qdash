"""HTTP endpoints of read-only AI diagnoses of executions."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from qdash.agent.config import AgentConfig, ModelConfig
from qdash.dbmodel.execution.execution_triage import ExecutionTriageDocument
from qdash.plugin_sdk import TaskWarning
from tests.qdash.api.routers.test_calibration_sessions import (  # noqa: F401 - fixture
    CHIP,
    _headers,
    lab,
)
from tests.qdash.api.services.test_execution_triage_service import _execution, _task

pytestmark = pytest.mark.usefixtures("lab")

AGENT = "qdash.api.services.agent.triage.execution_service.load_agent_config"
EVALUATION_AGENT = "qdash.api.services.agent.evaluation.models.load_agent_config"
EXECUTE = "qdash.api.services.agent.triage.execution_service.ExecutionTriageService.execute"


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
    config: AgentConfig | None = None,
):
    execute = AsyncMock(return_value=None)
    agent_config = config or AgentConfig(enabled=agent_enabled)
    with (
        patch(AGENT, new=lambda: agent_config),
        patch(EVALUATION_AGENT, new=lambda: agent_config),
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

    def test_a_chosen_model_and_thinking_level_are_recorded(self, test_client):
        _execution()
        _warned()
        config = AgentConfig(
            enabled=True,
            chat_models=[
                ModelConfig(provider="anthropic", name="claude-opus-5-5"),
                ModelConfig(provider="openai", name="gpt-6"),
            ],
        )

        response, execute = _post(
            test_client,
            body={"chat_model": {"provider": "openai", "name": "gpt-6"}, "thinking": "minimal"},
            config=config,
        )
        unknown, _ = _post(
            test_client,
            body={"qid": "12", "chat_model": {"provider": "openai", "name": "gpt-0"}},
            config=config,
        )
        bad_level, _ = _post(test_client, body={"qid": "12", "thinking": "max"}, config=config)

        assert response.status_code == 202, response.text
        assert response.json()["model"] == "openai/gpt-6"
        assert response.json()["thinking"] == "minimal"
        [started] = execute.await_args.args
        assert started.model.name == "gpt-6"
        assert started.thinking == "minimal"
        assert unknown.status_code == 400
        assert "openai/gpt-0" in unknown.json()["detail"]
        assert bad_level.status_code == 422

    def test_provenance_is_on_unless_the_request_turns_it_off(self, test_client):
        _execution()
        _warned()
        _warned("spec-13", "13")

        default, default_execute = _post(test_client, body={"qid": "12"})
        off, off_execute = _post(test_client, body={"qid": "13", "include_provenance": False})
        invalid, _ = _post(test_client, body={"include_provenance": "sometimes"})

        assert default.status_code == 202, default.text
        assert default.json()["include_provenance"] is True
        assert default.json()["duration_ms"] is None
        assert default.json()["usage"] is None
        [started] = default_execute.await_args.args
        assert "- Provenance: on" in started.opening
        assert off.status_code == 202, off.text
        assert off.json()["include_provenance"] is False
        [started] = off_execute.await_args.args
        assert "`includeProvenance: false`" in started.opening
        assert invalid.status_code == 422

    def test_no_available_chat_model_is_unavailable(self, test_client):
        _execution()
        _warned()
        config = AgentConfig(
            enabled=True, chat_models=[ModelConfig(provider="openai", name="gpt-6")]
        )

        with patch(
            "qdash.api.services.agent.pi_chat.available_chat_models",
            new=AsyncMock(return_value=set()),
        ):
            response, execute = _post(test_client, config=config)

        assert response.status_code == 503
        assert "No chat model is available" in response.json()["detail"]
        execute.assert_not_awaited()

    def test_a_chosen_evaluation_model_is_recorded_and_prompted(self, test_client):
        _execution()
        _warned()
        config = AgentConfig(
            enabled=True,
            chat_models=[ModelConfig(provider="anthropic", name="claude-opus-5-5")],
            evaluation_models=[
                ModelConfig(provider="google", name="gemini-4-pro"),
                ModelConfig(provider="openai", name="gpt-6"),
            ],
        )
        chat = {"provider": "anthropic", "name": "claude-opus-5-5"}

        response, execute = _post(
            test_client,
            body={"chat_model": chat, "evaluation_model": {"provider": "openai", "name": "gpt-6"}},
            config=config,
        )
        unknown, _ = _post(
            test_client,
            body={
                "qid": "12",
                "chat_model": chat,
                "evaluation_model": {"provider": "openai", "name": "gpt-0"},
            },
            config=config,
        )

        assert response.status_code == 202, response.text
        assert response.json()["evaluation_model"] == "openai/gpt-6"
        [started] = execute.await_args.args
        assert started.evaluation_model == "openai/gpt-6"
        assert started.doc.evaluation_model == "openai/gpt-6"
        assert 'Pass model: "openai/gpt-6" to qcal_evaluate.' in started.opening
        assert unknown.status_code == 400
        assert "openai/gpt-0" in unknown.json()["detail"]

    def test_without_an_evaluation_model_the_first_available_one_is_used(self, test_client):
        _execution()
        _warned()
        config = AgentConfig(
            enabled=True,
            chat_models=[ModelConfig(provider="anthropic", name="claude-opus-5-5")],
            evaluation_models=[
                ModelConfig(provider="google", name="gemini-4-pro"),
                ModelConfig(provider="openai", name="gpt-6"),
            ],
        )
        chat = {"provider": "anthropic", "name": "claude-opus-5-5"}

        with patch(
            "qdash.api.services.agent.pi_chat.available_evaluation_models",
            new=AsyncMock(return_value={("openai", "gpt-6")}),
        ):
            picked, picked_execute = _post(test_client, body={"chat_model": chat}, config=config)
        with patch(
            "qdash.api.services.agent.pi_chat.available_evaluation_models",
            new=AsyncMock(return_value=set()),
        ):
            none, none_execute = _post(
                test_client, body={"qid": "12", "chat_model": chat}, config=config
            )

        assert picked.status_code == 202, picked.text
        assert picked.json()["evaluation_model"] == "openai/gpt-6"
        assert picked_execute.await_args.args[0].evaluation_model == "openai/gpt-6"
        # No evaluation key set: the diagnosis still runs, and qcal_evaluate falls back.
        assert none.status_code == 202, none.text
        assert none.json()["evaluation_model"] is None
        assert "Pass model:" not in none_execute.await_args.args[0].opening

    def test_every_conflict_is_documented(self, test_client):
        operation = test_client.get("/openapi.json").json()["paths"][
            "/executions/{execution_id}/triage"
        ]["post"]
        described = operation["responses"]["409"]["description"]
        for case in ("has not ended", "already pending or running"):
            assert case in described
        assert "chat_model" in operation["responses"]["400"]["description"]
        assert "evaluation_model" in operation["responses"]["400"]["description"]
        assert "503" in operation["responses"]


class TestReadDiagnoses:
    def test_one_diagnosis_is_read_by_its_id_in_its_project(self, test_client):
        _execution()
        _warned()
        started, _ = _post(test_client)
        evaluation_id = started.json()["evaluation_id"]

        found = test_client.get(
            f"/evaluations/executions/{evaluation_id}", headers=_headers("viewer")
        )
        missing = test_client.get("/evaluations/executions/etr_missing", headers=_headers())
        other = test_client.get(
            f"/evaluations/executions/{evaluation_id}", headers=_headers(project_id="lab-b")
        )

        assert found.status_code == 200, found.text
        assert found.json()["evaluation_id"] == evaluation_id
        assert found.json()["evidence_tasks"] == []
        assert missing.status_code == 404
        assert other.status_code == 404
        operation = test_client.get("/openapi.json").json()["paths"][
            "/evaluations/executions/{evaluation_id}"
        ]["get"]
        assert operation["operationId"] == "getExecutionDiagnosis"

    def test_the_bundle_is_read_with_the_same_project_scope_as_the_diagnosis(self, test_client):
        _execution()
        _warned()
        started, _ = _post(test_client)
        evaluation_id = started.json()["evaluation_id"]
        ExecutionTriageDocument.get_collection().update_one(
            {"evaluation_id": evaluation_id},
            {
                "$set": {
                    "triage_context": {"flagged_qids": ["12"]},
                    "tool_trace": [{"tool": "qcal_evaluate", "duration_ms": 900}],
                    "tool_call_count": 1,
                    "has_evidence_bundle": True,
                }
            },
        )
        path = f"/evaluations/executions/{evaluation_id}/bundle"

        found = test_client.get(path, headers=_headers("viewer"))
        missing = test_client.get("/evaluations/executions/etr_missing/bundle", headers=_headers())
        other = test_client.get(path, headers=_headers(project_id="lab-b"))
        summary = test_client.get(f"/evaluations/executions/{evaluation_id}", headers=_headers())

        assert found.status_code == 200, found.text
        body = found.json()
        assert body["bundle_version"] == 1
        assert body["evaluation_id"] == evaluation_id
        assert body["execution_id"] == "ex-1"
        assert body["triage_context"] == {"flagged_qids": ["12"]}
        assert body["tool_trace"][0]["tool"] == "qcal_evaluate"
        assert body["tool_trace"][0]["duration_ms"] == 900
        assert body["flagged_qids"] == ["12"]
        assert missing.status_code == 404
        assert other.status_code == 404
        # The diagnosis itself stays light: it only says a bundle exists.
        assert summary.json()["has_evidence_bundle"] is True
        assert summary.json()["tool_call_count"] == 1
        assert "triage_context" not in summary.json()
        operation = test_client.get("/openapi.json").json()["paths"][
            path.replace(evaluation_id, "{evaluation_id}")
        ]["get"]
        assert operation["operationId"] == "getExecutionDiagnosisBundle"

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

    def test_lists_leave_the_report_out_and_reads_of_one_execution_carry_it(self, test_client):
        _execution()
        _warned()
        started, _ = _post(test_client)
        evaluation_id = started.json()["evaluation_id"]
        report = {
            "schema_version": 1,
            "findings": [
                {
                    "subject": {"kind": "qubit", "id": "12"},
                    "cause": "analysis",
                    "status": "resolved_by_reanalysis",
                    "confidence": "high",
                    "primary_task_id": "spec-12",
                    "evidence_task_ids": [],
                    "summary": "s",
                    "evidence": "e",
                    "next_step": "n",
                    "evidence_gaps": [],
                    "proposed_action": None,
                }
            ],
            "overall_summary": "o",
        }
        ExecutionTriageDocument.get_collection().update_one(
            {"evaluation_id": evaluation_id}, {"$set": {"report": report}}
        )

        one = test_client.get(f"/evaluations/executions/{evaluation_id}", headers=_headers())
        bundle = test_client.get(
            f"/evaluations/executions/{evaluation_id}/bundle", headers=_headers()
        )
        of_execution = test_client.get("/executions/ex-1/triage", headers=_headers())
        page = test_client.get("/evaluations/executions", headers=_headers())

        assert one.json()["report"] == report
        assert bundle.json()["report"] == report
        assert of_execution.json()["latest"]["report"] == report
        assert of_execution.json()["evaluations"][0]["report"] == report
        [listed] = page.json()["evaluations"]
        assert listed["evaluation_id"] == evaluation_id
        assert "report" not in listed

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
