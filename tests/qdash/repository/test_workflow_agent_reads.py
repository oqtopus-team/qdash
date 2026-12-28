"""Tests for the repository reads that the workflow engine and the Agent route through."""

from datetime import UTC, datetime, timedelta

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.calibration.agent_session import AgentCandidateCommitDocument
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.repository import (
    AgentContextRepository,
    MongoAgentContextRepository,
    MongoExecutionHistoryRepository,
    MongoTaskResultHistoryRepository,
)
from qdash.repository.agent_candidate_apply import MongoAgentCandidateApplyRepository
from qdash.repository.provenance import parameter_version_entity_id

_BASE = datetime(2026, 1, 1, tzinfo=UTC)


def _task(
    task_id: str,
    *,
    execution_id: str = "exec-1",
    project_id: str = "proj-1",
    status: str = "completed",
    start_minute: int = 0,
    end_minute: int = 0,
    qid: str = "0",
    output_parameter_names: list[str] | None = None,
) -> TaskResultHistoryDocument:
    doc = TaskResultHistoryDocument(
        project_id=project_id,
        username="tester",
        task_id=task_id,
        name="CheckRabi",
        upstream_id="",
        status=status,
        message="",
        input_parameters={},
        output_parameters={},
        output_parameter_names=output_parameter_names or [],
        note={},
        figure_path=[],
        start_at=_BASE + timedelta(minutes=start_minute),
        end_at=_BASE + timedelta(minutes=end_minute),
        elapsed_time=None,
        task_type="qubit",
        system_info=SystemInfoModel(),
        execution_id=execution_id,
        tags=[],
        chip_id="chip-1",
        qid=qid,
    )
    doc.save()
    return doc


def _execution(execution_id: str, *, project_id: str, flow_run_id: str) -> None:
    ExecutionHistoryDocument(
        project_id=project_id,
        username="tester",
        name="flow",
        execution_id=execution_id,
        calib_data_path="/tmp/calib",
        note={"flow_run_id": flow_run_id},
        status="running",
        tags=[],
        chip_id="chip-1",
        message="",
        system_info=SystemInfoModel(),
    ).save()


class TestTaskResultsByExecution:
    def test_find_by_task_id_is_scoped_to_the_project(self, init_db) -> None:
        _task("task-1", project_id="proj-1")
        repo = MongoTaskResultHistoryRepository()

        found = repo.find_by_task_id(project_id="proj-1", task_id="task-1")

        assert found is not None
        assert found.task_id == "task-1"
        assert repo.find_by_task_id(project_id="proj-2", task_id="task-1") is None

    def test_list_by_execution_orders_by_start_and_limits(self, init_db) -> None:
        _task("late", start_minute=5)
        _task("early", start_minute=1)
        _task("middle", start_minute=3)
        _task("other-execution", execution_id="exec-2")
        repo = MongoTaskResultHistoryRepository()

        listed = repo.list_by_execution(project_id="proj-1", execution_id="exec-1")
        limited = repo.list_by_execution(project_id="proj-1", execution_id="exec-1", limit=2)

        assert [doc.task_id for doc in listed] == ["early", "middle", "late"]
        assert [doc.task_id for doc in limited] == ["early", "middle"]

    def test_list_by_execution_keeps_completed_results_by_end(self, init_db) -> None:
        _task("second", end_minute=9)
        _task("first", end_minute=2)
        _task("failed", status="failed", end_minute=1)
        repo = MongoTaskResultHistoryRepository()

        listed = repo.list_by_execution(
            project_id="proj-1", execution_id="exec-1", order_by="end_at", completed_only=True
        )

        assert [doc.task_id for doc in listed] == ["first", "second"]


def test_project_ids_by_flow_run_id_skips_other_runs_and_empty_projects(init_db) -> None:
    _execution("exec-1", project_id="proj-1", flow_run_id="run-1")
    _execution("exec-2", project_id="proj-1", flow_run_id="run-1")
    _execution("exec-3", project_id="", flow_run_id="run-1")
    _execution("exec-4", project_id="proj-2", flow_run_id="run-2")

    projects = MongoExecutionHistoryRepository().list_project_ids_by_flow_run_id("run-1")

    assert projects == {"proj-1"}


def test_parameter_version_entity_id_names_the_producing_task() -> None:
    assert (
        parameter_version_entity_id(
            parameter_name="qubit_frequency", qid="0", execution_id="exec-1", task_id="task-1"
        )
        == "qubit_frequency:0:exec-1:task-1"
    )


class TestAgentContextRepository:
    def test_mongo_implementation_satisfies_the_protocol(self) -> None:
        assert isinstance(MongoAgentContextRepository(10), AgentContextRepository)

    def test_load_task_results_applies_only_given_filters(self, init_db) -> None:
        _task("old", start_minute=1)
        _task("new", start_minute=2)
        _task("failed", status="failed", start_minute=3)
        _task("elsewhere", project_id="proj-2", start_minute=4)
        repo = MongoAgentContextRepository(10)

        every = repo.load_task_results("proj-1", "chip-1", None, "", None, None, last_n=10)
        completed = repo.load_task_results(
            "proj-1", "chip-1", "CheckRabi", "0", "completed", "", last_n=1
        )

        assert [doc.task_id for doc in every] == ["failed", "new", "old"]
        assert [doc.task_id for doc in completed] == ["new"]

    def test_output_parameter_names_read_completed_results(self, init_db) -> None:
        _task("a", output_parameter_names=["t1"])
        _task("b", qid="1", output_parameter_names=["t2"])
        _task("c", status="failed", output_parameter_names=["ignored"])
        _task("d", project_id="proj-2", output_parameter_names=["other_project"])
        repo = MongoAgentContextRepository(1)

        names = repo.load_distinct_output_parameter_names("proj-1", "chip-1", "0")
        fallback = repo.load_output_parameter_name_fallback_docs("proj-1", "chip-1", None)

        assert names == ["t1"]
        assert len(fallback) == 1


def test_candidate_commit_update_is_fenced_by_its_query(init_db) -> None:
    AgentCandidateCommitDocument(
        commit_id="commit-1",
        session_id="session-1",
        action_id="action-1",
        project_id="proj-1",
        idempotency_key="key",
        request_hash="hash",
        execution_id="exec-1",
        task_id="task-1",
        task_name="CheckRabi",
        qid="0",
        parameter_name="drive_amplitude",
        value=0.1,
        status="committed",
        committed_by="tester",
        state_version_before=1,
        state_version_after=2,
        backend_status="queued",
        backend_dispatch_token="token-1",
    ).insert()
    repo = MongoAgentCandidateApplyRepository()
    fence = {"project_id": "proj-1", "commit_id": "commit-1"}

    stale = repo.update_commit(
        {**fence, "backend_dispatch_token": "token-0"}, {"backend_status": "applying"}
    )
    current = repo.update_commit(
        {**fence, "backend_dispatch_token": "token-1"}, {"backend_status": "applying"}
    )

    commit = repo.find_commit(fence)
    assert (stale, current) == (0, 1)
    assert commit is not None
    assert commit.backend_status == "applying"
    assert repo.find_session_chip_id("proj-1", "missing-session") is None
