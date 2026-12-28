"""Tests for calibration evaluation runs: selection, execution, records, verdicts."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from qdash.api.dependencies import get_evaluation_service, get_knowledge_draft_store
from qdash.api.main import app
from qdash.api.services.agent import pi_chat
from qdash.api.services.agent.evaluation import EvaluationService
from qdash.api.services.agent.pi_chat import QDashAuth
from qdash.api.services.agent.pi_evaluation_service import EvaluationRuntimeError
from qdash.api.services.knowledge_draft_service import KnowledgeDraftStore
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution.evaluation import EvaluationDocument
from qdash.dbmodel.execution.evaluation_run import EvaluationRunDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.dbmodel.workspace.agent_chat_turn import AgentChatTurnDocument
from qdash.repository.chip import MongoChipRepository
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository
from tests.qdash.api._knowledge_drafts import GENERATOR, RABI, make_zip

HEADERS = {"Authorization": "Bearer eval_token", "X-Project-Id": "eval_project"}
AUTH = QDashAuth(access_token="eval_token", project_id="eval_project")

# One answer per QCalEval question, as pi-qcaleval parses them, plus the derived success.
DIAGNOSIS: dict[str, Any] = {
    "technical_description": {
        "plot_type": "scatter",
        "x_axis": {"label": "Pulse duration (ns)", "scale": "linear", "range": [0, 200]},
        "y_axis": {"label": "Signal", "scale": "linear", "range": [-1, 1]},
        "main_features": "A damped cosine.",
    },
    "experimental_conclusion": {"classification": "expected", "reason": "Clear oscillation."},
    "experimental_significance": "The drive amplitude is right.",
    "fit_reliability": {"assessment": "reliable", "reason": "The fit tracks the data."},
    "parameter_extraction": {"rabi_frequency": 12.5},
    "calibration_diagnosis": {"status": "SUCCESS", "suggested_range": None, "notes": "Good."},
    "success": True,
}
ANSWERS: dict[str, str] = {
    "technical_description": '{"plot_type": "scatter"}',
    "experimental_conclusion": "Classification: Expected behavior\nReason: Clear oscillation.",
    "experimental_significance": "The drive amplitude is right.",
    "fit_reliability": "Assessment: Reliable\nReason: The fit tracks the data.",
    "parameter_extraction": '{"rabi_frequency": 12.5}',
    "calibration_diagnosis": "Status: SUCCESS\nSuggested range: N/A\nNotes: Good.",
}

RECORD: dict[str, Any] = {
    "task_id": "task-q0-new",
    "task_name": "CheckRabi",
    "target": {"kind": "qubit", "id": "0", "chip_id": "chip-1"},
    "context": "Task: CheckRabi\nTarget: Q00",
    "figures": [{"sha256": "ab" * 32, "mime_type": "image/png", "bytes": 33088}],
    "knowledge": {"chars": 1534, "sha256": "cd" * 32},
    "examples": [
        {
            "id": "short-t1",
            "title": "Short T1",
            "outcome": "suboptimal",
            "status": "SHORT_T1",
            "figures": [
                {
                    "sha256": "ef" * 32,
                    "mime_type": "image/png",
                    "bytes": 2048,
                    "path": "examples/figures/t1.png",
                }
            ],
        }
    ],
    "evaluation": {
        "model": "vllm/nvidia/Ising-Calibration",
        "fallback": False,
        "prompt": "Reference for this experiment ...\nExperiment context:\nTask: CheckRabi",
        "system_prompt": "You evaluate superconducting qubit calibration experiment plots.",
        "diagnosis": DIAGNOSIS,
        "raw": None,
        "answers": ANSWERS,
        "questions": list(ANSWERS),
        "attempts": 6,
        "stop_reason": "stop",
        "calls": [
            {
                "question": question,
                "duration_ms": 5000,
                "stop_reason": "stop",
                "input_tokens": 190,
                "output_tokens": 60,
            }
            for question in ANSWERS
        ],
        "duration_ms": 31000,
        "usage": {"input": 1145, "output": 337},
    },
    "evaluator": {
        "name": "@orangekame3/pi-qcaleval",
        "version": "0.0.1",
        "source": "checkout",
        "commit": "042e454323b2",
    },
}


@pytest.fixture
def project(init_db) -> None:
    user = UserDocument(
        username="eval_user",
        hashed_password="hashed",
        access_token="eval_token",
        default_project_id="eval_project",
        system_info=SystemInfoModel(),
    )
    user.insert()
    ProjectDocument(
        project_id="eval_project",
        name="Eval Project",
        owner_user_id=user.user_id,
        owner_username="eval_user",
    ).insert()
    ProjectMembershipDocument(
        project_id="eval_project",
        user_id=user.user_id,
        username="eval_user",
        role=ProjectRole.OWNER,
        status="active",
        invited_by_user_id=user.user_id,
        invited_by="eval_user",
    ).insert()
    ChipDocument(
        project_id="eval_project",
        username="eval_user",
        chip_id="chip-1",
        size=64,
        system_info=SystemInfoModel(),
    ).insert()
    for qid in ("0", "1", "2"):
        QubitDocument(
            project_id="eval_project",
            username="eval_user",
            chip_id="chip-1",
            qid=qid,
            data={},
            system_info=SystemInfoModel(),
        ).insert()


def _task_result(
    *,
    task_id: str,
    qid: str,
    end_at: datetime,
    figure: bool = True,
    status: str = "completed",
) -> None:
    TaskResultHistoryDocument(
        project_id="eval_project",
        username="eval_user",
        task_id=task_id,
        name="CheckRabi",
        upstream_id="",
        status=status,
        message="",
        input_parameters={},
        output_parameters={},
        output_parameter_names=[],
        note={},
        figure_path=["/figures/x.png"] if figure else [],
        json_figure_path=[],
        raw_data_path=[],
        start_at=end_at,
        end_at=end_at,
        elapsed_time=1.0,
        task_type="qubit",
        system_info=SystemInfoModel(),
        qid=qid,
        execution_id="exec-1",
        tags=[],
        chip_id="chip-1",
    ).insert()


@dataclass
class _Availability:
    """What the faked runtime answers for evaluation model availability, and how often asked."""

    available: set[tuple[str, str]] | Exception | None = None
    calls: int = 0


@pytest.fixture(autouse=True)
def evaluation_availability(monkeypatch) -> _Availability:
    """The runtime's evaluation model availability; ``None`` (unknown) unless a test sets it."""
    state = _Availability()

    async def answer() -> set[tuple[str, str]] | None:
        state.calls += 1
        if isinstance(state.available, Exception):
            raise state.available
        return state.available

    monkeypatch.setattr(pi_chat, "available_evaluation_models", answer)
    return state


@pytest.fixture
def service(project):
    """The app's evaluation service, with the runtime replaced and launches recorded."""
    calls: list[tuple[str, str | None]] = []
    modes: list[tuple[Any, Any, Any]] = []

    async def evaluate(
        task_id: str, *, auth: QDashAuth, question: str | None = None, **kwargs: Any
    ):
        calls.append((task_id, question))
        modes.append((kwargs.get("mode"), kwargs.get("model"), kwargs.get("evaluation_model")))
        if task_id == "task-q1":
            raise EvaluationRuntimeError("evaluation", "qcal_evaluate: HTTP 400 Non-base64")
        return {**RECORD, "task_id": task_id}

    svc = EvaluationService(
        MongoChipRepository(), MongoTaskResultHistoryRepository(), concurrency=2, evaluate=evaluate
    )
    launched: list[str] = []
    svc.launch = lambda run_id, auth: launched.append(run_id)
    svc.calls = calls  # ty: ignore[missing-attribute]
    svc.modes = modes  # ty: ignore[missing-attribute]
    svc.launched = launched  # ty: ignore[missing-attribute]
    app.dependency_overrides[get_evaluation_service] = lambda: svc
    yield svc
    app.dependency_overrides.pop(get_evaluation_service, None)


def test_run_queues_the_latest_evaluable_result_per_qubit(test_client, service):
    _task_result(task_id="task-q0-old", qid="0", end_at=datetime(2026, 1, 1, tzinfo=UTC))
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    _task_result(task_id="task-q1", qid="1", end_at=datetime(2026, 1, 2, tzinfo=UTC), figure=False)

    response = test_client.post(
        "/evaluations/runs",
        headers=HEADERS,
        json={"chip_id": "chip-1", "task": "CheckRabi"},
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["task_ids"] == ["task-q0-new"]
    assert body["skipped"] == {"1": "no figure", "2": "no result"}
    run = body["run"]
    assert run["status"] == "running"
    assert run["total"] == 1
    assert run["pending_count"] == 1
    assert run["question"] is None
    assert (run["knowledge_draft_id"], run["knowledge_draft_name"]) == (None, None)
    assert (run["trigger"], run["mode"], run["planner_model"]) == ("bulk", "direct", None)
    # Availability unknown: the first configured evaluation model judges the run.
    assert run["evaluation_model"] == "openai/gpt-6-astra"
    assert run["requested_by"] == "eval_user"
    assert service.launched == [run["run_id"]]

    listed = test_client.get("/evaluations/runs", headers=HEADERS, params={"chip_id": "chip-1"})
    assert [item["run_id"] for item in listed.json()["runs"]] == [run["run_id"]]

    detail = test_client.get(f"/evaluations/runs/{run['run_id']}", headers=HEADERS).json()
    assert [item["qid"] for item in detail["evaluations"]] == ["0"]
    assert detail["evaluations"][0]["status"] == "pending"
    assert detail["evaluations"][0]["task_id"] == "task-q0-new"
    assert detail["evaluations"][0]["figure_path"] == ["/figures/x.png"]


def test_execution_records_the_judging_models_context_window(test_client, service, monkeypatch):
    from qdash.agent.config.settings import AgentConfig, ModelConfig

    config = AgentConfig(
        evaluation_models=[
            ModelConfig(provider="vllm", name="nvidia/Ising-Calibration", num_ctx=16384)
        ]
    )
    monkeypatch.setattr(
        "qdash.api.services.agent.evaluation.serialization.load_agent_config", lambda: config
    )
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    run_id = test_client.post(
        "/evaluations/runs", headers=HEADERS, json={"chip_id": "chip-1", "task": "CheckRabi"}
    ).json()["run"]["run_id"]

    asyncio.run(service.execute_run(run_id, AUTH))

    detail = test_client.get(f"/evaluations/runs/{run_id}", headers=HEADERS).json()
    assert detail["evaluations"][0]["output"]["context_window"] == 16384


def test_a_configured_evaluation_model_is_selected_and_an_unknown_one_is_rejected(
    test_client, service, monkeypatch
):
    from qdash.agent.config.settings import AgentConfig, ModelConfig

    config = AgentConfig(
        evaluation_models=[
            ModelConfig(provider="openai-compatible-chat", name="qwen3.8-flash-next")
        ]
    )
    monkeypatch.setattr(
        "qdash.api.services.agent.evaluation.models.load_agent_config", lambda: config
    )
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    selected = {
        "provider": "openai-compatible-chat",
        "name": "qwen3.8-flash-next",
    }
    response = test_client.post(
        "/evaluations/runs",
        headers=HEADERS,
        json={"chip_id": "chip-1", "task": "CheckRabi", "evaluation_model": selected},
    )
    assert response.status_code == 202, response.text
    run = response.json()["run"]
    assert run["evaluation_model"] == "openai-compatible-chat/qwen3.8-flash-next"

    asyncio.run(service.execute_run(run["run_id"], AUTH))
    assert service.modes[-1][2] == selected

    rejected = test_client.post(
        "/evaluations/runs",
        headers=HEADERS,
        json={
            "chip_id": "chip-1",
            "task": "CheckRabi",
            "evaluation_model": {"provider": "unknown", "name": "model"},
        },
    )
    assert rejected.status_code == 400
    assert rejected.json()["detail"] == "evaluation model unknown/model is not configured"


def _availability_config(monkeypatch: pytest.MonkeyPatch) -> None:
    from qdash.agent.config.settings import AgentConfig, ModelConfig

    config = AgentConfig(
        evaluation_models=[
            ModelConfig(
                provider="openai-compatible-evaluation",
                name="nvidia/Ising-Calibration-1.5-31B-NVFP4",
            ),
            ModelConfig(provider="anthropic", name="claude-opus-5-5"),
            ModelConfig(provider="openai", name="gpt-6-astra"),
        ]
    )
    monkeypatch.setattr(
        "qdash.api.services.agent.evaluation.models.load_agent_config", lambda: config
    )
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))


def _request_run(test_client, **extra: Any):
    return test_client.post(
        "/evaluations/runs",
        headers=HEADERS,
        json={"chip_id": "chip-1", "task": "CheckRabi", **extra},
    )


def test_a_run_without_a_model_uses_the_first_available_evaluation_model(
    test_client, service, monkeypatch, evaluation_availability
):
    _availability_config(monkeypatch)
    # A commercial-only deployment: only OPENAI_API_KEY is set.
    evaluation_availability.available = {("openai", "gpt-6-astra")}

    response = _request_run(test_client)

    assert response.status_code == 202, response.text
    assert response.json()["run"]["evaluation_model"] == "openai/gpt-6-astra"


def test_a_run_without_a_model_is_refused_when_no_evaluation_model_has_a_key(
    test_client, service, monkeypatch, evaluation_availability
):
    _availability_config(monkeypatch)
    evaluation_availability.available = set()

    response = _request_run(test_client)

    assert response.status_code == 503
    assert response.json()["detail"].startswith("No evaluation model is available")
    assert service.launched == []


@pytest.mark.parametrize(
    "available",
    [None, RuntimeError("runtime down")],
    ids=["older-runtime", "runtime-down"],
)
def test_a_run_without_a_model_keeps_the_first_configured_one_when_availability_is_unknown(
    test_client, service, monkeypatch, evaluation_availability, available
):
    _availability_config(monkeypatch)
    evaluation_availability.available = available

    response = _request_run(test_client)

    assert response.status_code == 202, response.text
    assert response.json()["run"]["evaluation_model"] == (
        "openai-compatible-evaluation/nvidia/Ising-Calibration-1.5-31B-NVFP4"
    )


def test_an_explicit_model_is_kept_without_asking_the_runtime(
    test_client, service, monkeypatch, evaluation_availability
):
    _availability_config(monkeypatch)
    # Availability that would refuse a default must not touch an explicit choice.
    evaluation_availability.available = set()

    response = _request_run(
        test_client, evaluation_model={"provider": "anthropic", "name": "claude-opus-5-5"}
    )

    assert response.status_code == 202, response.text
    assert response.json()["run"]["evaluation_model"] == "anthropic/claude-opus-5-5"
    assert evaluation_availability.calls == 0


def test_execution_records_what_the_model_saw_and_answered(test_client, service):
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    _task_result(task_id="task-q1", qid="1", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    run_id = test_client.post(
        "/evaluations/runs",
        headers=HEADERS,
        json={"chip_id": "chip-1", "task": "CheckRabi"},
    ).json()["run"]["run_id"]

    asyncio.run(service.execute_run(run_id, AUTH))

    assert sorted(service.calls) == [("task-q0-new", None), ("task-q1", None)]
    detail = test_client.get(f"/evaluations/runs/{run_id}", headers=HEADERS).json()
    run = detail["run"]
    assert run["status"] == "completed"
    assert run["completed_at"] is not None
    assert (run["completed_count"], run["failed_count"], run["pending_count"]) == (1, 1, 0)
    assert (run["parsed_count"], run["complete_count"], run["success_count"]) == (1, 1, 1)
    assert run["model"] == "vllm/nvidia/Ising-Calibration"
    assert run["evaluator"]["commit"] == "042e454323b2"

    by_qid = {item["qid"]: item for item in detail["evaluations"]}
    good = by_qid["0"]
    assert good["status"] == "completed"
    assert good["input"]["context"] == "Task: CheckRabi\nTarget: Q00"
    assert good["input"]["prompt"].startswith("Reference for this experiment")
    assert good["input"]["question"] is None
    assert good["input"]["knowledge_chars"] == 1534
    assert good["input"]["figures"][0]["bytes"] == 33088
    assert good["input"]["figures"][0]["path"] is None
    assert good["input"]["system_prompt"].startswith("You evaluate")
    example = good["input"]["examples"][0]
    assert (example["id"], example["outcome"], example["status"]) == (
        "short-t1",
        "suboptimal",
        "SHORT_T1",
    )
    assert example["figures"][0]["path"] == "examples/figures/t1.png"
    assert good["output"]["diagnosis"] == DIAGNOSIS
    assert good["output"]["answers"] == ANSWERS
    assert good["output"]["questions"] == list(ANSWERS)
    assert good["output"]["parsed"] is True
    assert good["output"]["complete"] is True
    assert good["output"]["missing_keys"] == []
    assert (good["output"]["attempts"], good["output"]["structured"]) == (6, None)
    assert good["output"]["stop_reason"] == "stop"
    assert len(good["output"]["calls"]) == 6
    assert good["output"]["calls"][3] == {
        "question": "fit_reliability",
        "duration_ms": 5000,
        "stop_reason": "stop",
        "structured": False,
        "input_tokens": 190,
        "output_tokens": 60,
        "missing_keys": [],
    }
    # The run's timing: its own wall time, and the completed evaluations' model time added up.
    assert run["elapsed_ms"] >= 0
    assert run["duration_ms_total"] == 31000
    assert good["output"]["duration_ms"] == 31000
    assert good["evaluator"]["source"] == "checkout"

    failed = by_qid["1"]
    assert failed["status"] == "failed"
    assert failed["error"] == "evaluation: qcal_evaluate: HTTP 400 Non-base64"
    assert failed["output"] is None

    for_task = test_client.get(
        "/evaluations", headers=HEADERS, params={"task_id": "task-q0-new"}
    ).json()
    assert [item["run_id"] for item in for_task["evaluations"]] == [run_id]


def test_a_prose_answer_is_kept_raw_and_counted_as_unparsed(test_client, service):
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    prose = {
        **RECORD,
        "evaluation": {
            **RECORD["evaluation"],
            "diagnosis": None,
            "raw": "The oscillation decays as expected.",
        },
    }

    async def evaluate(task_id: str, **_: Any):
        return prose

    service._evaluate = evaluate
    run_id = test_client.post(
        "/evaluations/runs", headers=HEADERS, json={"chip_id": "chip-1", "task": "CheckRabi"}
    ).json()["run"]["run_id"]

    asyncio.run(service.execute_run(run_id, AUTH))

    detail = test_client.get(f"/evaluations/runs/{run_id}", headers=HEADERS).json()
    assert (detail["run"]["completed_count"], detail["run"]["parsed_count"]) == (1, 0)
    assert detail["run"]["complete_count"] == 0
    output = detail["evaluations"][0]["output"]
    assert output["parsed"] is False
    assert output["complete"] is False
    assert output["missing_keys"] == []
    assert output["diagnosis"] is None
    assert output["raw"] == "The oscillation decays as expected."


def test_a_partial_json_answer_is_parsed_but_counted_as_incomplete(test_client, service):
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    # Of the six questions only the first was answered: the rest errored or ran
    # past the output budget, so the evaluator reports them missing.
    text = '{"plot_type": "scatter"}'
    partial = {
        **RECORD,
        "evaluation": {
            **RECORD["evaluation"],
            "diagnosis": {"technical_description": {"plot_type": "scatter"}, "success": None},
            "raw": text,
            "answers": {"technical_description": text, "experimental_significance": ""},
            "questions": [],
            "missing_keys": [key for key in DIAGNOSIS if key != "technical_description"],
            "attempts": 2,
            "structured": False,
            "calls": [
                {
                    "question": "technical_description",
                    "duration_ms": 195000,
                    "stop_reason": "length",
                    "structured": True,
                },
                {
                    "question": "calibration_diagnosis",
                    "duration_ms": 30000,
                    "stop_reason": "stop",
                    "structured": False,
                    "missing_keys": ["calibration_diagnosis"],
                },
                {"bogus": True},
            ],
        },
    }

    async def evaluate(task_id: str, **_: Any):
        return partial

    service._evaluate = evaluate
    run_id = test_client.post(
        "/evaluations/runs", headers=HEADERS, json={"chip_id": "chip-1", "task": "CheckRabi"}
    ).json()["run"]["run_id"]

    asyncio.run(service.execute_run(run_id, AUTH))

    detail = test_client.get(f"/evaluations/runs/{run_id}", headers=HEADERS).json()
    run = detail["run"]
    assert (run["parsed_count"], run["complete_count"], run["success_count"]) == (1, 0, 0)
    output = detail["evaluations"][0]["output"]
    assert output["parsed"] is True
    assert output["complete"] is False
    assert output["missing_keys"] == [
        "experimental_conclusion",
        "experimental_significance",
        "fit_reliability",
        "parameter_extraction",
        "calibration_diagnosis",
    ]
    assert output["raw"] == text
    # Empty answers are dropped; the question list is empty, so all six count.
    assert output["answers"] == {"technical_description": text}
    assert output["questions"] == []
    assert (output["attempts"], output["structured"]) == (2, False)
    assert [
        (call["question"], call["duration_ms"], call["stop_reason"]) for call in output["calls"]
    ] == [
        ("technical_description", 195000, "length"),
        ("calibration_diagnosis", 30000, "stop"),
    ]
    assert output["calls"][1]["missing_keys"] == ["calibration_diagnosis"]


def test_completeness_follows_the_questions_asked(test_client, service):
    """A subset of questions answered in full is complete; the derived success stays."""
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    subset = {
        **RECORD,
        "evaluation": {
            **RECORD["evaluation"],
            "diagnosis": {
                "calibration_diagnosis": DIAGNOSIS["calibration_diagnosis"],
                "success": True,
            },
            "answers": {"calibration_diagnosis": ANSWERS["calibration_diagnosis"]},
            "questions": ["calibration_diagnosis"],
            "attempts": 1,
            "calls": [
                {"question": "calibration_diagnosis", "duration_ms": 4000, "stop_reason": "stop"}
            ],
        },
    }

    async def evaluate(task_id: str, **_: Any):
        return subset

    service._evaluate = evaluate
    run_id = test_client.post(
        "/evaluations/runs", headers=HEADERS, json={"chip_id": "chip-1", "task": "CheckRabi"}
    ).json()["run"]["run_id"]

    asyncio.run(service.execute_run(run_id, AUTH))

    detail = test_client.get(f"/evaluations/runs/{run_id}", headers=HEADERS).json()
    assert (detail["run"]["complete_count"], detail["run"]["success_count"]) == (1, 1)
    output = detail["evaluations"][0]["output"]
    assert output["complete"] is True
    assert output["missing_keys"] == []
    assert output["questions"] == ["calibration_diagnosis"]


def test_verdicts_are_recorded_counted_and_cleared(test_client, service):
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    run_id = test_client.post(
        "/evaluations/runs", headers=HEADERS, json={"chip_id": "chip-1", "task": "CheckRabi"}
    ).json()["run"]["run_id"]
    asyncio.run(service.execute_run(run_id, AUTH))
    evaluation_id = test_client.get(f"/evaluations/runs/{run_id}", headers=HEADERS).json()[
        "evaluations"
    ][0]["evaluation_id"]

    judged = test_client.put(
        f"/evaluations/{evaluation_id}/verdict",
        headers=HEADERS,
        json={
            "agree": False,
            "note": "The fit ignores the last period.",
            "issues": ["diagnosis", "insufficient_evidence"],
        },
    )
    assert judged.status_code == 200, judged.text
    verdict = judged.json()["verdict"]
    assert verdict["agree"] is False
    assert verdict["note"] == "The fit ignores the last period."
    assert verdict["username"] == "eval_user"
    assert verdict["issues"] == ["diagnosis", "insufficient_evidence"]
    assert judged.json()["verdicts"] == [verdict]
    assert judged.json()["verdict_history"] == [verdict]

    run = test_client.get(f"/evaluations/runs/{run_id}", headers=HEADERS).json()["run"]
    assert (run["agree_count"], run["disagree_count"]) == (0, 1)

    cleared = test_client.put(
        f"/evaluations/{evaluation_id}/verdict", headers=HEADERS, json={"agree": None}
    )
    assert cleared.json()["verdict"] is None
    assert cleared.json()["verdicts"] == []
    assert len(cleared.json()["verdict_history"]) == 2

    missing = test_client.put(
        "/evaluations/ev_missing/verdict", headers=HEADERS, json={"agree": True}
    )
    assert missing.status_code == 404


def test_requests_without_evaluable_results_are_rejected(test_client, service):
    _task_result(task_id="task-q0", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC), figure=False)

    nothing = test_client.post(
        "/evaluations/runs", headers=HEADERS, json={"chip_id": "chip-1", "task": "CheckRabi"}
    )
    assert nothing.status_code == 400
    assert "no figure" in nothing.json()["detail"]
    assert service.launched == []

    unknown_chip = test_client.post(
        "/evaluations/runs", headers=HEADERS, json={"chip_id": "chip-9", "task": "CheckRabi"}
    )
    assert unknown_chip.status_code == 404

    bad_entity = test_client.post(
        "/evaluations/runs",
        headers=HEADERS,
        json={"chip_id": "chip-1", "task": "CheckRabi", "entity_type": "mux"},
    )
    assert bad_entity.status_code == 400

    assert test_client.get("/evaluations/runs/evr_missing", headers=HEADERS).status_code == 404


def test_task_ids_restrict_the_run_and_running_results_are_skipped(test_client, service):
    _task_result(task_id="task-q0", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    _task_result(task_id="task-q1", qid="1", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    _task_result(
        task_id="task-q2", qid="2", end_at=datetime(2026, 1, 2, tzinfo=UTC), status="running"
    )

    unrestricted = test_client.post(
        "/evaluations/runs", headers=HEADERS, json={"chip_id": "chip-1", "task": "CheckRabi"}
    )
    assert unrestricted.status_code == 202, unrestricted.text
    assert unrestricted.json()["task_ids"] == ["task-q0", "task-q1"]
    assert unrestricted.json()["skipped"] == {"2": "status running"}

    restricted = test_client.post(
        "/evaluations/runs",
        headers=HEADERS,
        json={"chip_id": "chip-1", "task": "CheckRabi", "task_ids": ["task-q1"]},
    )
    assert restricted.status_code == 202, restricted.text
    assert restricted.json()["task_ids"] == ["task-q1"]
    # Entities outside the requested task results are out of scope, not skipped,
    # including those with no result at all.
    assert restricted.json()["skipped"] == {}

    # The chip page narrows a run to chosen entities; a chosen one whose result
    # cannot be evaluated is still reported as skipped.
    by_qid = test_client.post(
        "/evaluations/runs",
        headers=HEADERS,
        json={"chip_id": "chip-1", "task": "CheckRabi", "qids": ["0", "2"]},
    )
    assert by_qid.status_code == 202, by_qid.text
    assert by_qid.json()["task_ids"] == ["task-q0"]
    assert by_qid.json()["skipped"] == {"2": "status running"}


def test_task_ids_select_the_exact_historical_result(test_client, service):
    _task_result(task_id="task-q0-old", qid="0", end_at=datetime(2026, 1, 1, tzinfo=UTC))
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))

    response = test_client.post(
        "/evaluations/runs",
        headers=HEADERS,
        json={"chip_id": "chip-1", "task": "CheckRabi", "task_ids": ["task-q0-old"]},
    )

    assert response.status_code == 202, response.text
    assert response.json()["task_ids"] == ["task-q0-old"]


def test_cancelled_run_can_retry_failed_items(test_client, service):
    _task_result(task_id="task-q0", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    created = test_client.post(
        "/evaluations/runs", headers=HEADERS, json={"chip_id": "chip-1", "task": "CheckRabi"}
    ).json()
    run_id = created["run"]["run_id"]

    cancelled = test_client.post(f"/evaluations/runs/{run_id}/cancel", headers=HEADERS)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    retried = test_client.post(f"/evaluations/runs/{run_id}/retry", headers=HEADERS)
    assert retried.status_code == 202
    assert retried.json()["retried"] == 1
    assert retried.json()["run"]["status"] == "running"
    assert service.launched[-1] == run_id


@pytest.mark.asyncio
async def test_cancel_from_a_worker_thread_stops_the_background_task(service):
    EvaluationRunDocument(
        run_id="run-bg",
        project_id="eval_project",
        chip_id="chip-1",
        task_name="CheckRabi",
        entity_type="qubit",
        requested_by="eval_user",
        requested_at=datetime(2026, 1, 2, tzinfo=UTC),
        status="running",
    ).insert()
    started = asyncio.Event()

    async def run_forever() -> None:
        started.set()
        await asyncio.sleep(3600)

    task = asyncio.create_task(run_forever())
    service._background["run-bg"] = task
    await started.wait()

    # The cancel route runs the service in a worker thread, off the task's loop.
    summary = await asyncio.to_thread(
        service.cancel_run, project_id="eval_project", run_id="run-bg"
    )

    assert summary.status == "cancelled"
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=5)


class _CompletesBeforeFirstWrite:
    """A collection on which an evaluation finishes just before cancel's first write lands."""

    def __init__(self, collection: Any, task_id: str) -> None:
        self._collection = collection
        self._task_id = task_id
        self._pending_completion = True

    def _complete(self) -> None:
        if self._pending_completion:
            self._pending_completion = False
            self._collection.update_one(
                {"task_id": self._task_id}, {"$set": {"status": "completed"}}
            )

    def update_many(self, *args: Any, **kwargs: Any) -> Any:
        self._complete()
        return self._collection.update_many(*args, **kwargs)

    def update_one(self, *args: Any, **kwargs: Any) -> Any:
        self._complete()
        return self._collection.update_one(*args, **kwargs)

    def find_one_and_update(self, *args: Any, **kwargs: Any) -> Any:
        self._complete()
        return self._collection.find_one_and_update(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._collection, name)


def test_cancel_keeps_an_evaluation_that_completes_during_the_cancel(
    test_client, service, monkeypatch
):
    _task_result(task_id="task-q0", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    _task_result(task_id="task-q2", qid="2", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    run_id = test_client.post(
        "/evaluations/runs", headers=HEADERS, json={"chip_id": "chip-1", "task": "CheckRabi"}
    ).json()["run"]["run_id"]
    racing = _CompletesBeforeFirstWrite(EvaluationDocument.get_collection(), "task-q0")
    monkeypatch.setattr(EvaluationDocument, "get_collection", classmethod(lambda cls: racing))

    cancelled = test_client.post(f"/evaluations/runs/{run_id}/cancel", headers=HEADERS)

    assert cancelled.status_code == 200
    statuses = {doc.task_id: doc.status for doc in EvaluationDocument.find({"run_id": run_id})}
    assert statuses == {"task-q0": "completed", "task-q2": "cancelled"}


@pytest.mark.asyncio
async def test_concurrent_retries_of_a_run_launch_it_once(service, monkeypatch):
    from types import SimpleNamespace

    from fastapi import HTTPException
    from fastapi.security import HTTPAuthorizationCredentials

    from qdash.api.routers.evaluation import retry_evaluation_run

    summary = object()

    def slow_retry(*, project_id: str, run_id: str) -> tuple[Any, int]:
        # Holds the worker thread so the second request arrives mid-retry.
        time.sleep(0.2)
        return summary, 1

    monkeypatch.setattr(service, "retry_run", slow_retry)
    monkeypatch.setattr(
        "qdash.api.routers.evaluation.RetryEvaluationRunResponse",
        lambda **fields: fields,
    )
    # Only project_id is read before the reservation and the patched retry.
    ctx: Any = SimpleNamespace(project_id="eval_project")
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="eval_token")

    results = await asyncio.gather(
        retry_evaluation_run("run-1", ctx, credentials, service),
        retry_evaluation_run("run-1", ctx, credentials, service),
        return_exceptions=True,
    )

    assert service.launched == ["run-1"]
    rejected = [r for r in results if isinstance(r, HTTPException)]
    assert [r.status_code for r in rejected] == [409]
    # The reservation ends with the launch, so a later retry is not refused by it.
    assert service._launching == set()


def test_stale_run_is_marked_interrupted_and_can_retry(test_client, service):
    _task_result(task_id="task-q0", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    created = test_client.post(
        "/evaluations/runs", headers=HEADERS, json={"chip_id": "chip-1", "task": "CheckRabi"}
    ).json()
    run_id = created["run"]["run_id"]
    doc = EvaluationDocument.find_one({"run_id": run_id}).run()
    assert doc is not None
    doc.requested_at = datetime.now(UTC) - timedelta(days=30)
    doc.save()
    run = EvaluationRunDocument.find_one({"run_id": run_id}).run()
    assert run is not None
    run.heartbeat_at = datetime.now(UTC) - timedelta(days=30)
    run.save()

    detail = test_client.get(f"/evaluations/runs/{run_id}", headers=HEADERS).json()
    assert detail["run"]["status"] == "interrupted"
    assert detail["evaluations"][0]["status"] == "interrupted"
    assert "retry the run" in detail["evaluations"][0]["error"]


def test_evaluation_figure_is_served_from_the_snapshot(test_client, service):
    _task_result(task_id="task-q0", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    raw = b"exact png bytes"
    encoded = base64.b64encode(raw).decode()
    sha256 = hashlib.sha256(raw).hexdigest()
    service._evaluate = lambda *args, **kwargs: None
    created = test_client.post(
        "/evaluations/runs", headers=HEADERS, json={"chip_id": "chip-1", "task": "CheckRabi"}
    ).json()
    run_id = created["run"]["run_id"]
    doc = EvaluationDocument.find_one({"run_id": run_id}).run()
    assert doc is not None
    record = {
        **RECORD,
        "task_id": "task-q0",
        "figures": [
            {"sha256": sha256, "mime_type": "image/png", "bytes": len(raw), "data": encoded}
        ],
    }

    async def evaluate(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return record

    service._evaluate = evaluate
    asyncio.run(service.execute_run(run_id, AUTH))
    detail = test_client.get(f"/evaluations/runs/{run_id}", headers=HEADERS).json()
    evaluation_id = detail["evaluations"][0]["evaluation_id"]

    response = test_client.get(f"/evaluations/{evaluation_id}/figures/{sha256}", headers=HEADERS)
    assert response.status_code == 200
    assert response.content == raw
    assert response.headers["content-type"] == "image/png"


def test_a_single_planner_run_records_the_planner_turn(test_client, service):
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    _task_result(task_id="task-q1", qid="1", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    with_planner = {
        **RECORD,
        "mode": "planner",
        "planner": {
            "model": "openai-compatible/qwen",
            "answer": "fit_quality good, success true; I agree.",
            "tool_calls": ["qdash_build_qcal_evidence", "qcal_evaluate"],
            "duration_ms": 45000,
        },
    }

    async def evaluate(task_id: str, **kwargs: Any):
        service.modes.append(
            (kwargs.get("mode"), kwargs.get("model"), kwargs.get("evaluation_model"))
        )
        return with_planner

    service._evaluate = evaluate
    created = test_client.post(
        "/evaluations/runs",
        headers=HEADERS,
        json={
            "chip_id": "chip-1",
            "task": "CheckRabi",
            "task_ids": ["task-q0-new"],
            "trigger": "single",
            "mode": "planner",
        },
    )
    assert created.status_code == 202, created.text
    run = created.json()["run"]
    assert (run["trigger"], run["mode"]) == ("single", "planner")
    assert run["planner_model"] and "/" in run["planner_model"]
    assert created.json()["task_ids"] == ["task-q0-new"]

    asyncio.run(service.execute_run(run["run_id"], AUTH))

    mode, model, evaluation_model = service.modes[-1]
    assert mode == "planner"
    assert set(model) == {"provider", "name"}
    assert evaluation_model == {"provider": "openai", "name": "gpt-6-astra"}
    detail = test_client.get(f"/evaluations/runs/{run['run_id']}", headers=HEADERS).json()
    planner = detail["evaluations"][0]["planner"]
    assert planner["model"] == "openai-compatible/qwen"
    assert planner["tool_calls"] == ["qdash_build_qcal_evidence", "qcal_evaluate"]
    assert planner["answer"].startswith("fit_quality good")

    bad = test_client.post(
        "/evaluations/runs",
        headers=HEADERS,
        json={"chip_id": "chip-1", "task": "CheckRabi", "mode": "autopilot"},
    )
    assert bad.status_code == 422


def test_chat_evaluations_are_filed_as_runs_of_one(test_client, service):
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    recorder = service.chat_recorder(
        project_id="eval_project",
        username="eval_user",
        session_id="s1",
        planner_model="openai-compatible/qwen",
    )

    ids = recorder.record({**RECORD, "task_id": "task-q0-new", "mode": "planner"})
    assert ids is not None
    assert recorder.record({**RECORD, "task_id": "task-unknown"}) is None
    assert recorder.record({**RECORD, "task_id": ""}) is None
    recorder.finish("fit_quality good; I agree.")

    # In a chat about a task result, a judgement of its opening figures is filed under it.
    scoped = service.chat_recorder(
        project_id="eval_project",
        username="eval_user",
        session_id="s2",
        planner_model="openai-compatible/qwen",
        task_id="task-q0-new",
    )
    scoped_ids = scoped.record({**RECORD, "task_id": ""})
    assert scoped_ids is not None
    assert scoped.record({**RECORD, "task_id": "task-unknown"}) is None

    detail = test_client.get(f"/evaluations/runs/{ids['run_id']}", headers=HEADERS).json()
    run = detail["run"]
    assert (run["trigger"], run["mode"], run["status"], run["total"]) == (
        "chat",
        "planner",
        "completed",
        1,
    )
    assert run["planner_model"] == "openai-compatible/qwen"
    assert run["model"] == "vllm/nvidia/Ising-Calibration"
    item = detail["evaluations"][0]
    assert item["evaluation_id"] == ids["evaluation_id"]
    assert item["qid"] == "0"
    assert item["status"] == "completed"
    assert item["input"]["prompt"].startswith("Reference for this experiment")
    assert item["output"]["diagnosis"] == DIAGNOSIS
    assert item["planner"]["answer"] == "fit_quality good; I agree."
    assert item["figure_path"] == ["/figures/x.png"]

    for_task = test_client.get(
        "/evaluations", headers=HEADERS, params={"task_id": "task-q0-new"}
    ).json()
    assert sorted(e["run_id"] for e in for_task["evaluations"]) == sorted(
        [ids["run_id"], scoped_ids["run_id"]]
    )


_ENTRIES = {"call-1": "11", "call-2": "13", "call_0": "21"}


def _qcal_end(
    call_id: str,
    task_id: str | None = "task-q0-new",
    *,
    entry_id: str | None = "",
    before_turn: bool = False,
) -> dict[str, Any]:
    """An evaluation's ``tool_end`` presentation envelope; ``entry_id`` is its result's entry."""
    record = {**RECORD, "mode": "planner"}
    if task_id is None:
        record.pop("task_id")
    else:
        record["task_id"] = task_id
    entry = _ENTRIES.get(call_id, "99") if entry_id == "" else entry_id
    return {
        "v": 1,
        "event": "tool_end",
        "data": {
            "id": call_id,
            "tool": "qcal_evaluate",
            "label": "Qcal evaluate",
            "is_error": False,
            "evaluation": {"prompt": "p", "model": "vllm/nvidia/Ising-Calibration"},
        },
        "internal": {
            "evaluation_record": {
                "record": record,
                **({"entry_id": entry} if entry is not None else {}),
                **({"before_turn": True} if before_turn else {}),
            }
        },
    }


def _qcal_start(call_id: str) -> dict[str, Any]:
    data = {"id": call_id, "tool": "qcal_evaluate", "label": "Qcal evaluate", "args": None}
    return {"v": 1, "event": "tool_start", "data": data}


def _done(text: str) -> dict[str, Any]:
    """The turn's final ``result`` envelope, carrying its answer for the recorder."""
    blocks = [{"type": "text", "content": text, "chart": None}]
    return {
        "v": 1,
        "event": "result",
        "data": {"blocks": blocks, "assessment": None},
        "internal": {"answer": text},
    }


def _turn_start(answer: str) -> dict[str, Any]:
    """This turn's own message, closing what a recovered run answered before it."""
    blocks = [{"type": "text", "content": answer, "chart": None}]
    return {
        "v": 1,
        "event": "turn_start",
        "data": {"result": {"blocks": blocks, "assessment": None}},
    }


def _stream_turn(
    service: EvaluationService,
    events: list[dict[str, Any]],
    *,
    request_id: str = "r1",
    session_id: str = "s1",
    project_id: str = "eval_project",
) -> list[tuple[str, dict[str, Any]]]:
    """One stream of a chat turn through the SSE relay, recording as the router does."""
    recorder = service.chat_recorder(
        project_id=project_id,
        username="eval_user",
        session_id=session_id,
        planner_model="openai-compatible/qwen",
        request_id=request_id,
    )
    return _relay(events, recorder)


def _relay(envelopes: list[dict[str, Any]], recorder: Any) -> list[tuple[str, dict[str, Any]]]:
    import json

    from qdash.api.services.agent.runtime_presentation import relay

    async def lines():
        for envelope in envelopes:
            yield json.dumps(envelope)

    async def run() -> list[str]:
        return [sse async for sse in relay(lines(), recorder=recorder)]

    parsed = []
    for sse in asyncio.run(run()):
        if sse.startswith(":"):
            continue
        name, data = sse.strip().split("\n", 1)
        parsed.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return parsed


def _answer(evaluation: EvaluationDocument) -> str:
    assert evaluation.planner is not None
    return evaluation.planner.answer


def _tool_end_ids(events: list[tuple[str, dict[str, Any]]]) -> list[tuple[Any, Any]]:
    return [
        (data["evaluation"].get("run_id"), data["evaluation"].get("evaluation_id"))
        for name, data in events
        if name == "tool_end" and "evaluation" in data
    ]


def test_a_chat_evaluation_the_dropped_stream_missed_is_recorded_from_the_replay(service):
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    turn = [
        _qcal_start("call-1"),
        _qcal_end("call-1"),
        _done("fit_quality good; I agree."),
    ]

    # The stream drops before the evaluation's result: nothing is stored or claimed.
    dropped = _stream_turn(service, turn[:1])
    assert dropped[-1][1]["code"] == "stream_lost"
    assert EvaluationDocument.find_all().to_list() == []

    # The reattach replays the turn from its start: the evaluation is stored once
    # and the answer is attached when the replay sees the turn finish.
    replay = _stream_turn(service, turn)
    [(run_id, evaluation_id)] = _tool_end_ids(replay)
    assert run_id and evaluation_id
    assert replay[-1][0] == "result"

    # Further replays, sequential or racing, store nothing new.
    assert _tool_end_ids(_stream_turn(service, turn)) == [(run_id, evaluation_id)]
    assert _tool_end_ids(_stream_turn(service, turn)) == [(run_id, evaluation_id)]
    [stored] = EvaluationDocument.find_all().to_list()
    assert (stored.run_id, stored.evaluation_id) == (run_id, evaluation_id)
    assert stored.planner is not None
    assert stored.planner.answer == "fit_quality good; I agree."
    assert stored.planner.model == "openai-compatible/qwen"
    assert stored.output is not None and stored.output.model == "vllm/nvidia/Ising-Calibration"
    assert stored.evaluator is not None and stored.evaluator.commit == "042e454323b2"
    [run] = EvaluationRunDocument.find_all().to_list()
    assert (run.run_id, run.project_id, run.trigger, run.total) == (
        run_id,
        "eval_project",
        "chat",
        1,
    )


def test_a_replay_after_the_live_stream_recorded_attaches_the_answer_without_a_copy(service):
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    turn = [_qcal_end("call-1"), _qcal_end("call-2"), _done("Both good.")]

    # The live stream saw both results but dropped before the answer.
    live = _tool_end_ids(_stream_turn(service, turn[:2]))
    assert len(set(live)) == 2
    assert {_answer(e) for e in EvaluationDocument.find_all().to_list()} == {""}

    replay = _tool_end_ids(_stream_turn(service, turn))
    assert replay == live
    stored = EvaluationDocument.find_all().to_list()
    assert sorted(e.evaluation_id for e in stored) == sorted(ids[1] for ids in live)
    assert {_answer(e) for e in stored} == {"Both good."}
    assert EvaluationRunDocument.find({"trigger": "chat"}).count() == 2


def test_two_streams_storing_the_same_call_at_once_keep_one_record(service, monkeypatch):
    """The second writer passed the existence check before the first wrote: the unique
    IDs refuse its copies and it reports the record the first stored."""
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    record = {**RECORD, "task_id": "task-q0-new", "mode": "planner"}

    def recorder():
        return service.chat_recorder(
            project_id="eval_project",
            username="eval_user",
            session_id="s1",
            planner_model="openai-compatible/qwen",
            request_id="r1",
        )

    first, second = recorder(), recorder()
    real_insert = EvaluationRunDocument.insert
    raced: list[Any] = []
    started = False

    def insert_after_the_other_stream(self, *args, **kwargs):
        nonlocal started
        if not started:
            started = True
            raced.append(first.record(record, "entry:11"))
        return real_insert(self, *args, **kwargs)

    monkeypatch.setattr(EvaluationRunDocument, "insert", insert_after_the_other_stream)
    ids = second.record(record, "entry:11")

    assert raced == [ids]
    assert ids is not None
    assert EvaluationDocument.find_all().count() == 1
    assert EvaluationRunDocument.find_all().count() == 1


def test_a_failed_write_is_not_reported_and_a_replay_completes_it(service, monkeypatch):
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    turn = [_qcal_end("call-1"), _done("ok")]
    real_insert = EvaluationDocument.insert

    def fail(self, *args, **kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(EvaluationDocument, "insert", fail)
    failed = _stream_turn(service, turn)
    # No IDs are claimed for an evaluation that was not stored.
    assert _tool_end_ids(failed) == [(None, None)]
    assert EvaluationDocument.find_all().count() == 0

    # The run was written before the failure; a replay completes the record under it.
    monkeypatch.setattr(EvaluationDocument, "insert", real_insert)
    [(run_id, evaluation_id)] = _tool_end_ids(_stream_turn(service, turn))
    assert run_id and evaluation_id
    assert EvaluationRunDocument.find_all().count() == 1
    [stored] = EvaluationDocument.find_all().to_list()
    assert stored.run_id == run_id
    assert stored.planner is not None and stored.planner.answer == "ok"


def test_chat_evaluations_of_other_turns_and_projects_stay_apart(service):
    from qdash.api.services.agent.evaluation import ChatCallKey

    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    # A local model may reuse a tool call ID in every turn; the turns stay separate.
    first = _tool_end_ids(_stream_turn(service, [_qcal_end("call_0"), _done("A")]))
    second = _tool_end_ids(
        _stream_turn(service, [_qcal_end("call_0"), _done("B")], request_id="r2")
    )
    assert first != second
    answers = {e.evaluation_id: _answer(e) for e in EvaluationDocument.find_all()}
    assert answers == {first[0][1]: "A", second[0][1]: "B"}

    key = ChatCallKey(session_id="s1", request_id="r1", call="entry:21")
    base = key.ids("eval_project", "eval_user")
    assert key.ids("other_project", "eval_user") != base
    assert key.ids("eval_project", "other_user") != base
    assert ChatCallKey("s2", "r1", "entry:21").ids("eval_project", "eval_user") != base
    assert ChatCallKey("s1", "r1", "entry:22").ids("eval_project", "eval_user") != base

    # A record under this call's ID that is not this call's is refused, not reported.
    stored = EvaluationDocument.find_one({"evaluation_id": first[0][1]}).run()
    assert stored is not None
    stored.project_id = "other_project"
    stored.save()
    assert _tool_end_ids(_stream_turn(service, [_qcal_end("call_0"), _done("A")])) == [(None, None)]
    kept = EvaluationDocument.find_one({"evaluation_id": first[0][1]}).run()
    assert kept is not None and _answer(kept) == "A"


def _turn_recorder(
    service: EvaluationService,
    *,
    reattach: bool,
    planner_model: str = "openai-compatible/qwen",
    task_id: str | None = "task-q0-new",
    project_id: str = "eval_project",
    request_id: str = "r1",
) -> Any:
    """The recorder the router builds for one request of turn ``request_id``."""
    return service.chat_turn_recorder(
        project_id=project_id,
        username="eval_user",
        session_id="s1",
        request_id=request_id,
        planner_model=planner_model,
        task_id=task_id,
        reattach=reattach,
    )


def test_a_reattach_with_another_model_and_task_files_the_call_as_the_turn_was_sent(service):
    """The stream drops before the evaluation's result; the reattach request names another
    planner and task. The call is filed under the turn's own, as admitted, once."""
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    _task_result(task_id="task-other", qid="1", end_at=datetime(2026, 1, 3, tzinfo=UTC))
    # A task chat's opening figures carry no task ID: the turn's task is theirs.
    turn = [_qcal_end("call-1", task_id=None), _done("ok")]

    original = _turn_recorder(service, reattach=False)
    assert _relay(turn[:0], original)[-1][1]["code"] == "stream_lost"
    assert EvaluationDocument.find_all().count() == 0

    tampered: dict[str, Any] = {"planner_model": "openai-compatible/other", "task_id": "task-other"}
    replay = _relay(turn, _turn_recorder(service, reattach=True, **tampered))
    [(run_id, evaluation_id)] = _tool_end_ids(replay)
    [stored] = EvaluationDocument.find_all().to_list()
    assert stored.evaluation_id == evaluation_id
    assert stored.planner is not None and stored.planner.model == "openai-compatible/qwen"
    assert stored.task_id == "task-q0-new"
    # A retried first request of the same turn, sent with other settings, reads the same record.
    retry = _relay(turn, _turn_recorder(service, reattach=False, **tampered))
    assert _tool_end_ids(retry) == [(run_id, evaluation_id)]
    assert EvaluationDocument.find_all().count() == 1
    [admitted] = AgentChatTurnDocument.find_all().to_list()
    assert (admitted.planner_model, admitted.task_id, admitted.project_id) == (
        "openai-compatible/qwen",
        "task-q0-new",
        "eval_project",
    )


def test_a_partial_write_is_completed_from_the_turns_record_not_the_reattach(service, monkeypatch):
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    _task_result(task_id="task-other", qid="1", end_at=datetime(2026, 1, 3, tzinfo=UTC))
    turn = [_qcal_end("call-1", task_id=None), _done("ok")]
    real_insert = EvaluationDocument.insert

    def fail(self, *args, **kwargs):
        raise RuntimeError("database unavailable")

    # The original stream wrote the run, then failed before the evaluation.
    monkeypatch.setattr(EvaluationDocument, "insert", fail)
    assert _tool_end_ids(_relay(turn, _turn_recorder(service, reattach=False))) == [(None, None)]
    monkeypatch.setattr(EvaluationDocument, "insert", real_insert)
    [run] = EvaluationRunDocument.find_all().to_list()

    tampered = _turn_recorder(
        service, reattach=True, planner_model="openai-compatible/other", task_id="task-other"
    )
    [(run_id, _)] = _tool_end_ids(_relay(turn, tampered))
    assert run_id == run.run_id
    [stored] = EvaluationDocument.find_all().to_list()
    assert stored.planner is not None and stored.planner.model == "openai-compatible/qwen"
    assert stored.task_id == "task-q0-new"
    assert run.planner_model == "openai-compatible/qwen"
    assert EvaluationRunDocument.find_all().count() == 1


def test_a_turn_is_never_filed_from_another_project_or_without_its_record(service):
    from qdash.api.services.agent.evaluation import ChatTurnRefusedError

    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    turn = [_qcal_end("call-1"), _done("ok")]
    _turn_recorder(service, reattach=False)

    # Neither a reattach nor a retry of the turn from another project is accepted.
    for reattach in (True, False):
        with pytest.raises(ChatTurnRefusedError):
            _turn_recorder(service, reattach=reattach, project_id="other_project")
    # A reattach to a turn with no admission record (sent before records were kept)
    # files nothing: what it was sent with is not known.
    assert _turn_recorder(service, reattach=True, request_id="r-legacy") is None
    assert AgentChatTurnDocument.find_all().count() == 1
    assert EvaluationDocument.find_all().count() == 0
    # The record outlives the API process: a new service reads it.
    fresh = EvaluationService(MongoChipRepository(), MongoTaskResultHistoryRepository())
    assert _tool_end_ids(_relay(turn, _turn_recorder(fresh, reattach=True)))[0][0]


def test_an_earlier_turns_result_and_an_unnamed_result_are_not_filed_under_this_turn(service):
    """A run recovered after a restart streamed an evaluation before this turn's message
    (``before_turn``); and a result without a durable entry cannot be named again."""
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    events = [
        _qcal_end("call_0", entry_id="3", before_turn=True),
        _turn_start("earlier answer"),
        _qcal_end("call_0", entry_id=None),
        _qcal_end("call_0", entry_id="7"),
        _done("ok"),
    ]
    out = _relay(events, _turn_recorder(service, reattach=False))
    ids = _tool_end_ids(out)
    assert ids[0] == (None, None)
    assert ids[1] == (None, None)
    assert ids[2][1]
    [stored] = EvaluationDocument.find_all().to_list()
    assert stored.evaluation_id == ids[2][1]
    assert stored.planner is not None and stored.planner.answer == "ok"


def test_a_reused_tool_call_id_is_named_by_its_entry_in_the_live_stream_and_the_replay(service):
    """A local model gives every call the same ID. The live stream saw the second call
    only (it attached late); the replay sees both. Each is filed once, by its entry."""
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    first, second = _qcal_end("call_0", entry_id="5"), _qcal_end("call_0", entry_id="9")
    live = _tool_end_ids(_relay([second], _turn_recorder(service, reattach=False)))
    replay = _tool_end_ids(
        _relay([first, second, _done("ok")], _turn_recorder(service, reattach=True))
    )
    assert replay[1] == live[0]
    assert replay[0] != live[0]
    assert EvaluationDocument.find_all().count() == 2


@pytest.mark.parametrize("mode", ["direct", "planner"])
@pytest.mark.parametrize("with_examples", [False, True])
def test_example_setting_reaches_runtime_and_records_are_persisted(
    test_client, service, mode: str, with_examples: bool
):
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    examples = (
        [
            {
                "id": "short-rabi",
                "title": "Short Rabi decay",
                "outcome": "suboptimal",
                "status": "RAPID_DECAY",
                "figures": [
                    {
                        "sha256": "ef" * 32,
                        "mime_type": "image/png",
                        "bytes": 128,
                        "path": "examples/figures/rabi.png",
                    }
                ],
            }
        ]
        if with_examples
        else []
    )
    calls: list[dict[str, Any]] = []

    async def evaluate(task_id: str, **kwargs: Any):
        calls.append(kwargs)
        return {**RECORD, "task_id": task_id, "examples": examples}

    service._evaluate = evaluate
    response = test_client.post(
        "/evaluations/runs",
        headers=HEADERS,
        json={
            "chip_id": "chip-1",
            "task": "CheckRabi",
            "mode": mode,
            "with_examples": with_examples,
        },
    )
    assert response.status_code == 202, response.text
    run = response.json()["run"]
    assert run["with_examples"] is with_examples

    asyncio.run(service.execute_run(run["run_id"], AUTH))

    assert len(calls) == 1
    assert calls[0]["with_examples"] is with_examples
    assert calls[0]["mode"] == mode
    detail = test_client.get(f"/evaluations/runs/{run['run_id']}", headers=HEADERS).json()
    assert detail["run"]["with_examples"] is with_examples
    assert detail["evaluations"][0]["status"] == "completed"
    assert detail["evaluations"][0]["input"]["examples"] == examples


@pytest.fixture
def drafts(isolated_config_caches, tmp_path, monkeypatch):
    """A draft store under tmp_path, parsing with a stand-in knowledge generator."""
    repo = tmp_path / "config" / "task-knowledge"
    repo.mkdir(parents=True)
    (repo / "generate.py").write_text(GENERATOR, encoding="utf-8")
    monkeypatch.setattr(
        "qdash.common.config.loader.ConfigLoader.get_config_dir",
        classmethod(lambda cls: tmp_path / "config"),
    )
    store = KnowledgeDraftStore(tmp_path / "calib_data")
    app.dependency_overrides[get_knowledge_draft_store] = lambda: store
    yield store
    app.dependency_overrides.pop(get_knowledge_draft_store, None)


def _upload(test_client, files: dict[str, bytes | str], filename: str = "rabi.zip"):
    return test_client.post(
        "/evaluations/knowledge-drafts",
        headers=HEADERS,
        files={"file": (filename, make_zip(files), "application/zip")},
    )


def test_a_knowledge_draft_is_uploaded_and_served_as_task_knowledge(test_client, project, drafts):
    response = _upload(test_client, RABI)

    assert response.status_code == 200, response.text
    draft = response.json()
    assert draft["task_name"] == "CheckRabi"
    assert (draft["filename"], draft["uploaded_by"]) == ("rabi.zip", "eval_user")
    assert draft["warnings"] == []
    assert draft["reference"]["statuses"]["SUCCESS"] == "a damped cosine"
    assert (draft["example_count"], draft["figure_count"]) == (1, 1)

    meta = test_client.get(f"/evaluations/knowledge-drafts/{draft['draft_id']}", headers=HEADERS)
    assert meta.json() == draft

    knowledge = test_client.get(
        f"/evaluations/knowledge-drafts/{draft['draft_id']}/knowledge", headers=HEADERS
    ).json()
    assert knowledge["name"] == "CheckRabi"
    assert knowledge["examples"][0]["figures"][0]["mime_type"] == "image/png"
    assert knowledge["examples"][0]["figures"][0]["base64_data"]

    missing = test_client.get(f"/evaluations/knowledge-drafts/{'0' * 64}", headers=HEADERS)
    assert missing.status_code == 404


def test_an_unusable_zip_is_rejected_on_upload(test_client, project, drafts):
    response = _upload(test_client, {"CheckRabi/task.md": "# CheckRabi", "CheckRabi/x.py": "x"})

    assert response.status_code == 400
    assert "files are allowed" in response.json()["detail"]


def test_a_run_against_a_draft_records_it_and_sends_it_to_the_runtime(test_client, service, drafts):
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    draft_id = _upload(test_client, RABI).json()["draft_id"]
    calls: list[dict[str, Any]] = []

    async def evaluate(task_id: str, **kwargs: Any):
        calls.append(kwargs)
        return {**RECORD, "task_id": task_id}

    service._evaluate = evaluate
    response = test_client.post(
        "/evaluations/runs",
        headers=HEADERS,
        json={"chip_id": "chip-1", "task": "CheckRabi", "knowledge_draft_id": draft_id},
    )
    assert response.status_code == 202, response.text
    run = response.json()["run"]
    assert (run["knowledge_draft_id"], run["knowledge_draft_name"]) == (draft_id, "rabi.zip")

    asyncio.run(service.execute_run(run["run_id"], AUTH))

    assert [call["knowledge_draft_id"] for call in calls] == [draft_id]
    detail = test_client.get(f"/evaluations/runs/{run['run_id']}", headers=HEADERS).json()
    assert detail["run"]["knowledge_draft_id"] == draft_id
    assert detail["evaluations"][0]["status"] == "completed"


@pytest.mark.parametrize(
    ("body", "status_code", "detail"),
    [
        ({"task": "CheckT1"}, 400, "describes CheckRabi, not CheckT1"),
        ({"task": "CheckRabi", "mode": "planner"}, 400, "direct mode"),
        ({"task": "CheckRabi", "knowledge_draft_id": "f" * 64}, 404, "not found"),
    ],
)
def test_a_draft_must_match_the_task_and_run_directly(
    test_client, service, drafts, body, status_code, detail
):
    _task_result(task_id="task-q0-new", qid="0", end_at=datetime(2026, 1, 2, tzinfo=UTC))
    draft_id = _upload(test_client, RABI).json()["draft_id"]

    response = test_client.post(
        "/evaluations/runs",
        headers=HEADERS,
        json={"chip_id": "chip-1", "knowledge_draft_id": draft_id, **body},
    )

    assert response.status_code == status_code, response.text
    assert detail in response.json()["detail"]
    assert service.launched == []


def test_a_drafts_zip_downloads_as_uploaded(test_client, project, drafts):
    data = make_zip(RABI)
    draft_id = test_client.post(
        "/evaluations/knowledge-drafts",
        headers=HEADERS,
        files={"file": ("rabi v2.zip", data, "application/zip")},
    ).json()["draft_id"]

    response = test_client.get(f"/evaluations/knowledge-drafts/{draft_id}/archive", headers=HEADERS)

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"] == "attachment; filename*=utf-8''rabi%20v2.zip"
    assert response.content == data
    missing = test_client.get(f"/evaluations/knowledge-drafts/{'0' * 64}/archive", headers=HEADERS)
    assert missing.status_code == 404


def _stored_run(run_id: str, *, requested_at: datetime, **fields: Any) -> None:
    EvaluationRunDocument(
        run_id=run_id,
        project_id=fields.pop("project_id", "eval_project"),
        chip_id=fields.pop("chip_id", "chip-1"),
        task_name=fields.pop("task_name", "CheckRabi"),
        entity_type="qubit",
        requested_by="eval_user",
        requested_at=requested_at,
        status="completed",
        **fields,
    ).insert()


def _list(test_client: Any, **params: Any) -> dict[str, Any]:
    response = test_client.get("/evaluations/runs", headers=HEADERS, params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_runs_page_past_the_newest_200(test_client, service):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    # 230 runs; pairs share a requested_at so the run ID must break the tie.
    for index in range(230):
        _stored_run(f"evr_{index:04d}", requested_at=start + timedelta(minutes=index // 2))
    newest_first = [f"evr_{index:04d}" for index in reversed(range(230))]

    seen: list[str] = []
    skip = 0
    while True:
        page = _list(test_client, limit=25, skip=skip)
        assert (page["skip"], page["limit"], page["total"]) == (skip, 25, 230)
        seen.extend(run["run_id"] for run in page["runs"])
        if not page["has_more"]:
            break
        skip += 25
    assert seen == newest_first

    last = _list(test_client, limit=200, skip=200)
    assert [run["run_id"] for run in last["runs"]] == newest_first[200:]
    assert last["has_more"] is False
    assert _list(test_client, limit=200)["has_more"] is True

    beyond = _list(test_client, limit=25, skip=1000)
    assert (beyond["runs"], beyond["has_more"], beyond["total"]) == ([], False, 230)


def test_runs_pages_keep_filters_and_project_scope(test_client, service):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for index in range(30):
        _stored_run(
            f"evr_a{index:03d}",
            requested_at=start + timedelta(minutes=index),
            chip_id="chip-1" if index % 2 == 0 else "chip-2",
            task_name="CheckRabi" if index % 3 == 0 else "CheckT1",
        )
    for index in range(5):
        _stored_run(
            f"evr_other{index}",
            requested_at=start + timedelta(hours=1, minutes=index),
            project_id="other_project",
        )

    chip_task = [f"evr_a{i:03d}" for i in reversed(range(30)) if i % 2 == 0 and i % 3 == 0]
    first = _list(test_client, chip_id="chip-1", task="CheckRabi", limit=3)
    second = _list(test_client, chip_id="chip-1", task="CheckRabi", limit=3, skip=3)
    assert [r["run_id"] for r in first["runs"] + second["runs"]] == chip_task
    assert (first["has_more"], second["has_more"]) == (True, False)
    assert first["total"] == second["total"] == len(chip_task)

    every = _list(test_client, limit=200)
    assert (len(every["runs"]), every["total"]) == (30, 30)
    assert all(run["run_id"].startswith("evr_a") for run in every["runs"])


def test_runs_list_defaults_and_bounds(test_client, service):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for index in range(22):
        _stored_run(f"evr_{index:04d}", requested_at=start + timedelta(minutes=index))

    default = _list(test_client)
    assert len(default["runs"]) == 20
    assert (default["skip"], default["limit"], default["has_more"]) == (0, 20, True)
    assert default["runs"][0]["run_id"] == "evr_0021"

    for params in ({"limit": 0}, {"limit": 201}, {"skip": -1}):
        response = test_client.get("/evaluations/runs", headers=HEADERS, params=params)
        assert response.status_code == 422, params

    # Direct service callers keep the list-returning API; out-of-range values are clamped.
    assert len(service.list_runs(project_id="eval_project", limit=500)) == 22
    assert [r.run_id for r in service.list_runs(project_id="eval_project", limit=2, skip=-5)] == [
        "evr_0021",
        "evr_0020",
    ]
