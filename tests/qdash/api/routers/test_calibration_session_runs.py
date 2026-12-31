"""One run of a calibration session, read with its whole flow run's current state."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

from qdash.common.utils.datetime import now
from qdash.datamodel.calibration_session import CalibrationSessionStatus
from qdash.datamodel.run import RunDispatchStatus, RunFlowEndState, RunKind
from qdash.datamodel.run_triage import RunTriageConfig, RunTriageState, RunTriageStatus
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.calibration.calibration_session import CalibrationSessionDocument
from qdash.dbmodel.calibration.run import RunDocument
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.repository.run_ledger import NOTE_RUN_KEY
from tests.qdash.api.routers.test_calibration_sessions import (
    CHIP,
    _create_session,
    _headers,
    _release_locks,
    _run,
    _step_execution,
    lab,  # noqa: F401 - fixture
    prefect,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

pytestmark = pytest.mark.usefixtures("lab")

READER = "qdash.api.services.calibration_session.lifecycle.read_prefect_flow_states"


class FakePrefect:
    """Prefect flow run state types by flow run ID; a missing ID is not reported."""

    def __init__(self) -> None:
        self.states: dict[str, str | None] = {}
        self.calls: list[list[str]] = []
        self.fail = False

    def __call__(self, flow_run_ids: Sequence[str]) -> Mapping[str, str | None]:
        self.calls.append(list(flow_run_ids))
        if self.fail:
            raise TimeoutError("prefect timed out")
        return {fid: self.states[fid] for fid in flow_run_ids if fid in self.states}


@pytest.fixture
def flows() -> Iterator[FakePrefect]:
    fake = FakePrefect()
    with patch(READER, new=fake):
        yield fake


def _launch(test_client, session_id: str | None, key: str, flow_run_id: str) -> RunDocument:
    with prefect([flow_run_id]):
        response = _run(test_client, session_id, key)
    assert response.status_code == 202, response.text
    _release_locks()
    [run] = RunDocument.find({"idempotency_key": key}).to_list()
    return run


def _get(test_client, session_id: str, run_id: str, **headers: str):
    return test_client.get(
        f"/calibration-sessions/{session_id}/runs/{run_id}", headers=_headers(**headers)
    )


def _session_status(session_id: str) -> CalibrationSessionStatus:
    doc = CalibrationSessionDocument.find_one({"calibration_session_id": session_id}).run()
    assert doc is not None
    return doc.status


def _run_step_execution(
    run: RunDocument, execution_id: str, index: int, key: str, status: str, *, start: int
) -> None:
    """The execution of one step of ``run``, stamped with it as the worker does."""
    ExecutionHistoryDocument.get_collection().delete_many({"execution_id": execution_id})
    ExecutionHistoryDocument(
        project_id=run.project_id,
        username="owner",
        name="coarse-then-coherence",
        execution_id=execution_id,
        calib_data_path="/tmp",
        note={
            NOTE_RUN_KEY: run.run_id,
            "flow_run_id": run.flow_run_id,
            "step_index": index,
            "step_key": key,
            **(
                {}
                if key == "FilterByStatus"
                else {"segment": {"segment_id": key, "step_keys": [key]}}
            ),
            "pipeline": {
                "name": "coarse-then-coherence",
                "steps": [
                    {"index": 1, "name": "one_qubit_check", "step_id": "one_qubit_check"},
                    {"index": 2, "name": "FilterByStatus", "kind": "transform"},
                    {"index": 3, "name": "coherence", "step_id": "coherence"},
                ],
            },
        },
        status=status,
        tags=[],
        chip_id=run.chip_id,
        start_at=now() + timedelta(seconds=start),
        message="",
        system_info=SystemInfoModel(),
    ).insert()


class TestFlowStatus:
    def test_a_manual_session_run_follows_the_whole_flow_and_stays_open(self, test_client, flows):
        session_id = _create_session(test_client)
        run = _launch(test_client, session_id, "m-1", "fr-manual")
        # The first step's execution completed; the flow goes on to its next step.
        _step_execution(str(run.execution_id), "fr-manual", 1, "completed")
        flows.states["fr-manual"] = "RUNNING"

        body = _get(test_client, session_id, run.run_id).json()
        assert body["run_id"] == run.run_id
        assert body["calibration_session_id"] == session_id
        assert body["flow_status"] == "running"
        assert body["prefect_state"] == "RUNNING"
        assert body["flow_end_state"] is None
        assert body["executions"][0]["status"] == "completed"
        assert body["observed_at"]

        flows.states["fr-manual"] = "COMPLETED"
        body = _get(test_client, session_id, run.run_id).json()
        assert body["flow_status"] == "completed"
        assert body["flow_end_state"] == "completed"
        assert flows.calls == [["fr-manual"], ["fr-manual"]]
        # Reading changes nothing: the manual session stays open, nothing is recorded.
        assert _session_status(session_id) == CalibrationSessionStatus.OPEN
        stored = RunDocument.find_one({"run_id": run.run_id}).run()
        assert stored is not None
        assert stored.flow_end_state is None

    @pytest.mark.parametrize("prefect_state", ["FAILED", "CANCELLED", "CRASHED"])
    def test_terminal_failures_are_reported_apart(self, test_client, flows, prefect_state):
        session_id = _create_session(test_client)
        run = _launch(test_client, session_id, "m-end", "fr-end")
        _step_execution(str(run.execution_id), "fr-end", 1, "completed")
        flows.states["fr-end"] = prefect_state

        body = _get(test_client, session_id, run.run_id).json()
        assert body["flow_status"] == prefect_state.lower()
        assert body["flow_end_state"] == prefect_state.lower()

    @pytest.mark.parametrize("transient", ["SCHEDULED", "PENDING", "PAUSED", "CANCELLING"])
    def test_states_prefect_may_leave_are_running(self, test_client, flows, transient):
        session_id = _create_session(test_client)
        run = _launch(test_client, session_id, "m-wait", "fr-wait")
        flows.states["fr-wait"] = transient

        body = _get(test_client, session_id, run.run_id).json()
        assert body["flow_status"] == "running"
        assert body["prefect_state"] == transient

    def test_a_restarted_flow_is_running_whatever_an_earlier_read_recorded(
        self, test_client, flows
    ):
        session_id = _create_session(test_client)
        run = _launch(test_client, session_id, "m-again", "fr-again")
        RunDocument.get_collection().update_one(
            {"run_id": run.run_id},
            {"$set": {"flow_end_state": RunFlowEndState.COMPLETED.value}},
        )
        flows.states["fr-again"] = "RUNNING"

        body = _get(test_client, session_id, run.run_id).json()
        assert body["flow_status"] == "running"
        assert body["flow_end_state"] is None

    def test_prefect_unreadable_is_unavailable_not_running_or_ended(self, test_client, flows):
        session_id = _create_session(test_client)
        run = _launch(test_client, session_id, "m-down", "fr-down")
        _step_execution(str(run.execution_id), "fr-down", 1, "completed")
        RunDocument.get_collection().update_one(
            {"run_id": run.run_id},
            {"$set": {"flow_end_state": RunFlowEndState.COMPLETED.value}},
        )
        flows.states["fr-down"] = "COMPLETED"
        flows.fail = True

        response = _get(test_client, session_id, run.run_id)
        assert response.status_code == 200
        body = response.json()
        assert body["flow_status"] == "unavailable"
        assert body["flow_end_state"] is None
        assert body["prefect_state"] is None
        assert "could not be read" in body["flow_status_reason"]

    def test_a_flow_run_prefect_does_not_report_is_unknown(self, test_client, flows):
        session_id = _create_session(test_client)
        run = _launch(test_client, session_id, "m-gone", "fr-gone")

        body = _get(test_client, session_id, run.run_id).json()
        assert body["flow_status"] == "unknown"
        assert body["flow_end_state"] is None

    def test_launch_outcomes_are_decided_without_prefect(self, test_client, flows):
        with prefect(side_effect=RuntimeError("prefect timed out")):
            response = _run(test_client, None, "lost")
        assert response.status_code >= 500
        _release_locks()
        [lost] = RunDocument.find({"idempotency_key": "lost"}).to_list()
        assert lost.status == RunDispatchStatus.UNKNOWN
        session_id = str(lost.calibration_session_id)

        body = _get(test_client, session_id, lost.run_id).json()
        assert body["flow_status"] == "unknown"

        RunDocument.get_collection().update_one(
            {"run_id": lost.run_id}, {"$set": {"status": RunDispatchStatus.REJECTED.value}}
        )
        assert _get(test_client, session_id, lost.run_id).json()["flow_status"] == "not_launched"
        RunDocument.get_collection().update_one(
            {"run_id": lost.run_id},
            {"$set": {"status": RunDispatchStatus.DISPATCHING.value, "updated_at": now()}},
        )
        assert _get(test_client, session_id, lost.run_id).json()["flow_status"] == "dispatching"
        assert flows.calls == []

    def test_an_automatic_session_is_not_closed_by_reading_its_ended_run(self, test_client, flows):
        run = _launch(test_client, None, "auto", "fr-auto")
        session_id = str(run.calibration_session_id)
        flows.states["fr-auto"] = "COMPLETED"

        body = _get(test_client, session_id, run.run_id).json()
        assert body["flow_status"] == "completed"
        assert _session_status(session_id) == CalibrationSessionStatus.OPEN


class TestLookup:
    def test_a_run_past_the_detail_page_is_found(self, test_client, flows):
        from qdash.api.services.calibration_session.service import MAX_DETAIL_CHILDREN

        session_id = _create_session(test_client)
        oldest = _launch(test_client, session_id, "old", "fr-old")
        base = now() - timedelta(hours=2)
        RunDocument.get_collection().update_one(
            {"run_id": oldest.run_id}, {"$set": {"requested_at": base}}
        )
        for index in range(1, MAX_DETAIL_CHILDREN + 1):
            RunDocument(
                run_id=f"cpr-many-{index:03d}",
                project_id="lab-a",
                calibration_session_id=session_id,
                chip_id=CHIP,
                run_kind=RunKind.WORKFLOW,
                idempotency_key=f"many-{index}",
                request_hash="h",
                requested_by="owner",
                status=RunDispatchStatus.DISPATCHED,
                dispatch_token="t",
                flow_run_id=f"fr-many-{index}",
                requested_at=base + timedelta(seconds=index),
            ).insert()
        detail = test_client.get(f"/calibration-sessions/{session_id}", headers=_headers())
        listed = {run["run_id"] for run in detail.json()["runs"]}
        assert oldest.run_id not in listed
        flows.states["fr-old"] = "RUNNING"

        body = _get(test_client, session_id, oldest.run_id).json()
        assert body["run_id"] == oldest.run_id
        assert body["flow_status"] == "running"

    def test_runs_are_scoped_to_their_session_and_project(self, test_client, flows):
        first = _create_session(test_client)
        second = _create_session(test_client)
        run = _launch(test_client, first, "scoped", "fr-scoped")
        flows.states["fr-scoped"] = "RUNNING"

        assert _get(test_client, first, run.run_id, user="viewer").status_code == 200
        assert _get(test_client, second, run.run_id).status_code == 404
        assert _get(test_client, first, "cpr-missing").status_code == 404
        # The owner is a member of lab-b too; lab-a's session is not found from there.
        assert _get(test_client, first, run.run_id, project_id="lab-b").status_code == 404
        assert test_client.get(f"/calibration-sessions/{first}/runs/{run.run_id}").status_code in {
            401,
            403,
        }
        assert flows.calls == [["fr-scoped"]]


class TestWorkflowOverview:
    def test_only_the_run_itself_carries_its_planned_workflow(self, test_client, flows):
        session_id = _create_session(test_client)
        run = _launch(test_client, session_id, "m-plan", "fr-plan")
        flows.states["fr-plan"] = "RUNNING"

        one = _get(test_client, session_id, run.run_id).json()
        detail = test_client.get(f"/calibration-sessions/{session_id}", headers=_headers()).json()

        overview = one["workflow_overview"]
        steps = [step for segment in overview["segments"] for step in segment["steps"]]
        assert run.spec is not None
        assert [step["index"] for step in steps] == list(range(1, len(run.spec["steps"]) + 1))
        # The row QDash created at dispatch is the first segment's.
        assert overview["segments"][0]["execution_id"] == run.execution_id
        assert overview["segments"][0]["status"] == "scheduled"
        assert {s["status"] for s in overview["segments"][1:]} <= {"pending"}
        assert "workflow_overview" not in detail["runs"][0]

        flows.states["fr-plan"] = "CANCELLED"
        ended = _get(test_client, session_id, run.run_id).json()["workflow_overview"]
        assert {s["status"] for s in ended["segments"][1:]} <= {"skipped"}

    def test_a_run_shows_nothing_of_another_run_of_its_flow_run(self, test_client, flows):
        session_id = _create_session(test_client)
        run = _launch(test_client, session_id, "m-shared", "fr-shared")
        flows.states["fr-shared"] = "RUNNING"
        other = RunDocument(
            **{
                **run.model_dump(exclude={"id"}),
                "run_id": "cpr-other",
                "idempotency_key": "m-other",
                "idempotency_scope": "m-other",
                "chip_id": "chip-other",
                "execution_id": "other-1",
            }
        )
        other.insert()
        # The other run is older and further on.
        for index, (key, status) in enumerate(
            [
                ("one_qubit_check", "completed"),
                ("FilterByStatus", "completed"),
                ("coherence", "failed"),
            ],
            start=1,
        ):
            _run_step_execution(other, f"other-{index}", index, key, status, start=index)
        _run_step_execution(run, str(run.execution_id), 1, "one_qubit_check", "running", start=10)

        body = _get(test_client, session_id, run.run_id).json()
        others = _get(test_client, session_id, "cpr-other").json()

        def states(answer: dict[str, Any]) -> list[tuple[str, str]]:
            segments = answer["workflow_overview"]["segments"]
            return [(s["key"], s["status"]) for segment in segments for s in segment["steps"]]

        first, rest = states(body)[0], states(body)[1:]
        assert first == ("one_qubit_check", "pending")
        assert {status for _, status in rest} == {"pending"}
        progress = body["run_progress"]
        assert progress["status"] == "running"
        assert [s.get("execution_id") for s in progress["steps"]] == [run.execution_id, None, None]
        assert [s.get("execution_id") for s in others["run_progress"]["steps"]] == [
            "other-1",
            "other-2",
            "other-3",
        ]
        # Its segments ended without a task recorded for any of their steps.
        assert states(others)[0] == ("one_qubit_check", "skipped")
        steps = others["run_progress"]["steps"]
        assert (steps[0]["status"], steps[2]["status"]) == ("skipped", "skipped")

    def test_a_run_without_a_stored_spec_has_none(self, test_client, flows):
        session_id = _create_session(test_client)
        run = _launch(test_client, session_id, "m-old", "fr-old-spec")
        RunDocument.get_collection().update_one({"run_id": run.run_id}, {"$set": {"spec": None}})

        response = _get(test_client, session_id, run.run_id)

        assert response.status_code == 200, response.text
        assert response.json()["workflow_overview"] is None

    def test_a_python_flows_run_shows_the_specs_its_calls_recorded(self, test_client, flows):
        session_id = _create_session(test_client)
        run = _launch(test_client, session_id, "m-python", "fr-python")
        spec = run.spec
        RunDocument.get_collection().update_one({"run_id": run.run_id}, {"$set": {"spec": None}})
        flows.states["fr-python"] = "RUNNING"
        executions = ExecutionHistoryDocument.get_collection()
        for call, execution_id in enumerate((str(run.execution_id), "python-2"), start=1):
            _run_step_execution(
                run, execution_id, 1, "one_qubit_check", "completed", start=call * 10
            )
            # A Python flow writes no pipeline plan of its own.
            executions.update_one(
                {"execution_id": execution_id},
                {
                    "$set": {"note.workflow_call_id": f"call-{call}", "note.workflow_spec": spec},
                    "$unset": {"note.pipeline": ""},
                },
            )

        body = _get(test_client, session_id, run.run_id).json()

        assert body["run_progress"] is None
        segments = body["workflow_overview"]["segments"]
        assert {s["call_index"] for s in segments} == {1, 2}
        assert [s["execution_id"] for s in segments if s.get("execution_id")] == [
            run.execution_id,
            "python-2",
        ]


class TestFigures:
    def test_figure_paths_are_read_for_one_run_only_and_on_request(self, test_client, flows):
        session_id = _create_session(test_client)
        run = _launch(test_client, session_id, "m-figures", "fr-figures")
        flows.states["fr-figures"] = "RUNNING"
        _run_step_execution(run, str(run.execution_id), 1, "one_qubit_check", "running", start=1)
        TaskResultHistoryDocument(
            project_id=run.project_id,
            username="owner",
            task_id="t-1",
            name="CheckRabi",
            qid="0",
            upstream_id="",
            status="completed",
            message="",
            input_parameters={},
            output_parameters={},
            output_parameter_names=[],
            note={},
            figure_path=["rabi.png"],
            start_at=now(),
            end_at=now(),
            elapsed_time=None,
            task_type="qubit",
            system_info=SystemInfoModel(),
            execution_id=str(run.execution_id),
            tags=[],
            chip_id=run.chip_id,
            invocation={"step_id": "one_qubit_check", "call_id": "CheckRabi"},
        ).insert()

        def first_step(answer: dict[str, Any]) -> tuple[Any, Any]:
            step = answer["run_progress"]["steps"][0]
            return step["figure_paths"], step["task_completed"]

        path = f"/calibration-sessions/{session_id}/runs/{run.run_id}"
        without = test_client.get(f"{path}?include_figures=false", headers=_headers()).json()
        detail = test_client.get(f"/calibration-sessions/{session_id}", headers=_headers()).json()

        assert first_step(_get(test_client, session_id, run.run_id).json()) == (["rabi.png"], 1)
        assert first_step(without) == ([], 1)
        assert first_step(detail["runs"][0]) == ([], 1)


class TestSessionListing:
    def test_only_a_run_with_progress_to_show_has_its_task_results_read(
        self, test_client, flows, monkeypatch
    ):
        session_id = _create_session(test_client)
        run = _launch(test_client, session_id, "m-listed", "fr-listed")
        flows.states["fr-listed"] = "RUNNING"
        _run_step_execution(run, str(run.execution_id), 1, "one_qubit_check", "running", start=1)
        queries: list[Any] = []
        find = TaskResultHistoryDocument.find

        def counting_find(*args: Any, **kwargs: Any) -> Any:
            queries.append(args[0])
            return find(*args, **kwargs)

        monkeypatch.setattr(TaskResultHistoryDocument, "find", counting_find)

        def listed() -> dict[str, Any]:
            path = f"/calibration-sessions/{session_id}"
            [answer] = test_client.get(path, headers=_headers()).json()["runs"]
            return answer

        assert listed()["run_progress"] is not None
        assert len(queries) == 1

        # A Python flow records no pipeline, so there are no steps to count tasks for.
        ExecutionHistoryDocument.get_collection().update_one(
            {"execution_id": run.execution_id}, {"$unset": {"note.pipeline": ""}}
        )
        queries.clear()
        answer = listed()

        assert queries == []
        assert answer["run_progress"] is None
        assert [e["execution_id"] for e in answer["executions"]] == [run.execution_id]


class TestTriageReport:
    def test_the_session_lists_a_runs_triage_without_its_report_and_the_run_carries_it(
        self, test_client, flows
    ):
        session_id = _create_session(test_client)
        run = _launch(test_client, session_id, "m-report", "fr-report")
        flows.states["fr-report"] = "COMPLETED"
        # Stored with a code this version does not know: reads keep it as it is.
        report = {
            "schema_version": 1,
            "findings": [
                {
                    "subject": {"kind": "coupling", "id": "0-1"},
                    "cause": "future_cause",
                    "status": "needs_human",
                    "confidence": "low",
                    "primary_task_id": None,
                    "evidence_task_ids": [],
                    "summary": "s",
                    "evidence": "e",
                    "next_step": "n",
                    "evidence_gaps": ["No figure saved"],
                    "proposed_action": None,
                }
            ],
            "overall_summary": None,
        }
        triage = RunTriageState(
            config=RunTriageConfig(enabled=True), status=RunTriageStatus.COMPLETED, summary="S"
        )
        RunDocument.get_collection().update_one(
            {"run_id": run.run_id},
            {"$set": {"triage": {**triage.model_dump(mode="json"), "report": report}}},
        )

        detail = test_client.get(f"/calibration-sessions/{session_id}", headers=_headers())
        one = _get(test_client, session_id, run.run_id)

        assert detail.status_code == 200, detail.text
        [listed] = [r for r in detail.json()["runs"] if r["run_id"] == run.run_id]
        assert listed["triage"]["summary"] == "S"
        assert "report" not in listed["triage"]
        assert one.status_code == 200, one.text
        assert one.json()["triage"]["summary"] == "S"
        assert one.json()["triage"]["report"] == report
