"""Tests for per-qid upstream task wiring in ExecutionRunner.

The execution DAG draws an edge from each run's ``upstream_id`` to its
``task_id``, so every qubit must chain to its own previous run through
single-qubit, MUX-distributed, and batch tasks.
"""

from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import pytest

import qdash_qubex.tasks  # noqa: F401 - registers the MUX-level qubex tasks
from qdash.common.mux_mapping import MuxMapping, canonical_qid
from qdash.datamodel.task import CalibDataModel
from qdash.datamodel.task_call import StepCalls, TaskCall, normalize_calls
from qdash.datamodel.task_invocation import TaskInvocation
from qdash.plugin_sdk import TaskTypes
from qdash.workflow.execution.config import ExecutionConfig
from qdash.workflow.execution.runner import DistributedRun, ExecutionRunner
from qdash.workflow.execution.task.state import TaskState

if TYPE_CHECKING:
    from qdash.workflow.execution.task.context import TaskRunContext
    from qdash.workflow.service.runtime import CalibrationRuntime

MUX_MEMBERS = ["0", "1", "2", "3"]


class FakeRun:
    """Stands in for the Prefect task runners and records each run's links."""

    def __init__(self, runner: ExecutionRunner, monkeypatch: pytest.MonkeyPatch) -> None:
        self.runner = runner
        self.task_type = TaskTypes.QUBIT
        self.mux_level = False
        self.skipped: set[str] = set()
        self.failed: set[str] = set()
        # Tasks that distribute like ``mux_level`` whenever they run, with the siblings
        # that fail on each successive run (``failed`` once the queue is empty).
        self.mux_tasks: set[str] = set()
        self.failed_per_run: list[set[str]] = []
        self.rejected_representatives: set[str] = set()
        # (call_id, qid) runs that raise before any work, so nothing is distributed;
        # each fires once. ``rejected`` runs of a batch fail alone after it measured.
        # ``ran`` records the (call_id, qid) runs that reached the task.
        self.crashes: set[tuple[str, str]] = set()
        self.rejected: set[tuple[str, str]] = set()
        self.ran: list[tuple[str, str]] = []
        monkeypatch.setattr(runner, "_plan_task_run", self._plan)
        monkeypatch.setattr(runner, "_run_prefect_task", self._run_single)
        monkeypatch.setattr(runner, "_run_prefect_batch_task", self._run_batch)

    def _plan(self, task_name: str, *_args: Any) -> tuple[Any, str, bool]:
        return SimpleNamespace(name=task_name), self.task_type, False

    def _execute(
        self,
        task_instance: Any,
        context: "TaskRunContext",
        qids: list[str],
        mux_fanout: Any = None,
    ) -> None:
        state = context.state
        mux_level = self.mux_level or task_instance.name in self.mux_tasks
        failed = self.failed_per_run.pop(0) if mux_level and self.failed_per_run else self.failed
        for qid in qids:
            state.start_task(task_instance.name, self.task_type, qid)
            state.update_task_status_to_completed(
                task_instance.name, "Completed", self.task_type, qid
            )
            if mux_level:
                # Mirrors MuxDistributor: siblings are created on the same context.
                for sibling in MUX_MEMBERS:
                    if sibling == canonical_qid(qid) or sibling in self.skipped:
                        continue
                    if mux_fanout is not None and sibling not in mux_fanout.get(qid, ()):
                        continue
                    state.ensure_task_exists(task_instance.name, self.task_type, sibling)
                    if sibling in failed:
                        state.update_task_status_to_failed(
                            task_instance.name, "rejected", self.task_type, sibling
                        )
                    else:
                        state.update_task_status_to_completed(
                            task_instance.name, "MUX", self.task_type, sibling
                        )
        self.last_context = context

    def _start(self, task_instance: Any, context: "TaskRunContext", qids: list[str]) -> str:
        """Record the runs of ``qids``, raise a planned crash, and return their call ID."""
        task = context.state.get_task(task_instance.name, self.task_type, qids[0])
        name = str(task_instance.name)
        call_id = task.invocation.call_id if task.invocation is not None else name
        runs = [(call_id, qid) for qid in qids]
        self.ran.extend(runs)
        if crashed := self.crashes & set(runs):
            self.crashes -= crashed
            raise RuntimeError("specified timecount is too late to schedule")
        return call_id

    def _run_single(
        self, task_instance: Any, context: "TaskRunContext", qid: str
    ) -> "TaskRunContext":
        self._start(task_instance, context, [qid])
        self._execute(task_instance, context, [qid])
        if qid in self.rejected_representatives:
            # Mirrors TaskRunner: the representative's error is raised after fan-out.
            raise RuntimeError(f"Task {task_instance.name} failed: rejected")
        return context

    def _run_batch(
        self,
        task_instance: Any,
        context: "TaskRunContext",
        qids: list[str],
        *,
        mux_fanout: Any = None,
    ) -> "TaskRunContext":
        call_id = self._start(task_instance, context, qids)
        self._execute(task_instance, context, qids, mux_fanout)
        for qid in qids:
            if (call_id, qid) in self.rejected:
                context.state.update_task_status_to_failed(
                    task_instance.name, "rejected", self.task_type, qid
                )
        return context

    def links(self, task_name: str, qids: list[str]) -> dict[str, tuple[str, str]]:
        """Return ``qid -> (upstream_id, task_id)`` for the last run of ``task_name``."""
        state: TaskState = self.last_context.state
        result: dict[str, tuple[str, str]] = {}
        for qid in qids:
            task = state.get_task(task_name, self.task_type, qid)
            result[qid] = (task.upstream_id, task.task_id)
        return result


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeRun:
    config = ExecutionConfig(
        username="alice",
        chip_id="chip-1",
        qids=MUX_MEMBERS,
        execution_id="exec-1",
        project_id="project-1",
        backend_name="qubex_emulator",
    )
    runner = ExecutionRunner(config)
    runner._task_context = cast(
        "TaskRunContext",
        SimpleNamespace(
            calib_dir=str(tmp_path),
            calib_data=CalibDataModel(qubit={q: {} for q in MUX_MEMBERS}, coupling={}),
        ),
    )
    return FakeRun(runner, monkeypatch)


def run_mux(fake: FakeRun, task_name: str, representative: str = "0") -> dict[str, tuple[str, str]]:
    fake.mux_level = True
    fake.runner.run_task(task_name, representative)
    fake.mux_level = False
    siblings = [q for q in MUX_MEMBERS if q not in fake.skipped and q != "0"]
    return fake.links(task_name, [representative, *siblings])


def run_batch(fake: FakeRun, task_name: str, qids: list[str]) -> dict[str, tuple[str, str]]:
    fake.runner.run_task_batch(task_name, qids)
    return fake.links(task_name, qids)


def test_first_mux_task_has_no_upstream_for_any_member(fake: FakeRun) -> None:
    resonator = run_mux(fake, "CheckResonatorSpectroscopy")

    assert {upstream for upstream, _ in resonator.values()} == {""}


def test_sequential_mux_tasks_chain_each_member_to_its_own_run(fake: FakeRun) -> None:
    resonator = run_mux(fake, "CheckResonatorSpectroscopy")
    mapping = run_mux(fake, "CheckResonatorQubitMapping")

    for qid in MUX_MEMBERS:
        assert mapping[qid][0] == resonator[qid][1]


def test_batch_after_mux_task_chains_to_each_distributed_run(fake: FakeRun) -> None:
    mapping = run_mux(fake, "CheckResonatorQubitMapping")
    spectroscopy = run_batch(fake, "CheckQubitSpectroscopy", MUX_MEMBERS)

    for qid in MUX_MEMBERS:
        assert spectroscopy[qid][0] == mapping[qid][1]


def test_batch_after_batch_chains_each_qubit_to_its_own_run(fake: FakeRun) -> None:
    spectroscopy = run_batch(fake, "CheckQubitSpectroscopy", MUX_MEMBERS)
    amplitude = run_batch(fake, "CheckControlAmplitude", MUX_MEMBERS)

    for qid in MUX_MEMBERS:
        assert amplitude[qid][0] == spectroscopy[qid][1]


def test_single_qubit_task_after_mux_task_chains_to_distributed_run(fake: FakeRun) -> None:
    resonator = run_mux(fake, "CheckResonatorSpectroscopy")
    fake.runner.run_task("CheckQubitSpectroscopy", "2")

    upstream, _ = fake.links("CheckQubitSpectroscopy", ["2"])["2"]
    assert upstream == resonator["2"][1]


def test_qubit_without_history_gets_no_upstream_in_batch(fake: FakeRun) -> None:
    first = run_batch(fake, "CheckQubitSpectroscopy", ["0"])
    second = run_batch(fake, "CheckControlAmplitude", ["0", "1"])

    assert second["0"][0] == first["0"][1]
    assert second["1"][0] == ""


def test_mux_member_without_history_gets_no_upstream(fake: FakeRun) -> None:
    fake.skipped = {"3"}
    resonator = run_mux(fake, "CheckResonatorSpectroscopy")
    fake.skipped = set()
    mapping = run_mux(fake, "CheckResonatorQubitMapping")

    assert mapping["3"][0] == ""
    for qid in ["0", "1", "2"]:
        assert mapping[qid][0] == resonator[qid][1]


@pytest.mark.parametrize("alias", ["Q1", "Q01"])
def test_qubit_alias_chains_to_canonical_mux_sibling(fake: FakeRun, alias: str) -> None:
    resonator = run_mux(fake, "CheckResonatorSpectroscopy")
    fake.runner.run_task("CheckQubitSpectroscopy", alias)

    upstream, _ = fake.links("CheckQubitSpectroscopy", [alias])[alias]
    assert upstream == resonator["1"][1]


def test_alias_history_flows_through_mux_to_another_alias(fake: FakeRun) -> None:
    fake.runner.run_task("CheckQubitFrequency", "Q01")
    (_, first_id) = fake.links("CheckQubitFrequency", ["Q01"])["Q01"]
    resonator = run_mux(fake, "CheckResonatorSpectroscopy", representative="Q00")
    fake.runner.run_task("CheckQubitSpectroscopy", "Q1")

    upstream, _ = fake.links("CheckQubitSpectroscopy", ["Q1"])["Q1"]
    assert resonator["1"][0] == first_id
    assert upstream == resonator["1"][1]


def test_mux_distribution_from_batch_invocation_is_tracked(fake: FakeRun) -> None:
    fake.mux_level = True
    fake.runner.run_task_batch("CheckResonatorSpectroscopy", ["0"])
    fake.mux_level = False
    resonator = fake.links("CheckResonatorSpectroscopy", MUX_MEMBERS)
    spectroscopy = run_batch(fake, "CheckQubitSpectroscopy", MUX_MEMBERS)

    for qid in MUX_MEMBERS:
        assert spectroscopy[qid][0] == resonator[qid][1]


def test_failed_distributed_sibling_is_still_upstream_of_next_task(fake: FakeRun) -> None:
    fake.failed = {"2"}
    resonator = run_mux(fake, "CheckResonatorSpectroscopy")
    fake.failed = set()
    mapping = run_mux(fake, "CheckResonatorQubitMapping")

    assert mapping["2"][0] == resonator["2"][1]


def test_failed_distributed_sibling_is_reported_until_the_task_reruns(fake: FakeRun) -> None:
    fake.failed = {"2"}
    resonator = run_mux(fake, "CheckResonatorQubitMapping")
    runner = fake.runner

    failure = runner.distributed_failure("CheckResonatorQubitMapping", "Q02")
    assert failure is not None
    assert (failure.representative_qid, failure.task_id, failure.error) == (
        "0",
        resonator["2"][1],
        "rejected",
    )
    assert runner.distributed_failure("CheckResonatorQubitMapping", "1") is None
    assert runner.distributed_failure("CheckResonatorSpectroscopy", "2") is None

    fake.failed = set()
    run_mux(fake, "CheckResonatorQubitMapping")
    assert runner.distributed_failure("CheckResonatorQubitMapping", "2") is None


def test_rerun_that_fails_before_distributing_forgets_stale_failures(
    fake: FakeRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.failed = {"2"}
    run_mux(fake, "CheckResonatorQubitMapping")

    def raise_before_distribution(*_args: Any) -> "TaskRunContext":
        raise RuntimeError("hardware error")

    monkeypatch.setattr(fake.runner, "_run_prefect_task", raise_before_distribution)
    with pytest.raises(RuntimeError):
        fake.runner.run_task("CheckResonatorQubitMapping", "0")

    assert fake.runner.distributed_failure("CheckResonatorQubitMapping", "2") is None


def test_rejected_representative_still_reports_failed_siblings(fake: FakeRun) -> None:
    fake.mux_tasks = {"CheckResonatorQubitMapping"}
    fake.failed = {"2"}
    fake.rejected_representatives = {"0"}

    with pytest.raises(RuntimeError, match="rejected"):
        fake.runner.run_task("CheckResonatorQubitMapping", "0")

    failure = fake.runner.distributed_failure("CheckResonatorQubitMapping", "2")
    assert failure is not None
    sibling = fake.last_context.state.get_task("CheckResonatorQubitMapping", TaskTypes.QUBIT, "2")
    assert failure.task_id == sibling.task_id
    assert fake.runner._last_executed_task_id_by_qid["2"] == sibling.task_id
    assert fake.runner.distributed_failure("CheckResonatorQubitMapping", "1") is None


def test_two_calls_of_one_mux_task_keep_separate_outcomes(fake: FakeRun) -> None:
    fake.mux_tasks = {"CheckResonatorQubitMapping"}
    fake.failed_per_run = [{"2"}, set()]
    first = TaskInvocation(step_id="bringup", call_id="mapping_1")
    second = TaskInvocation(step_id="bringup", call_id="mapping_2")

    fake.runner.run_task("CheckResonatorQubitMapping", "0", invocation=first)
    fake.runner.run_task("CheckResonatorQubitMapping", "0", invocation=second)

    assert fake.runner.distributed_failure("CheckResonatorQubitMapping", "2", first) is not None
    assert fake.runner.distributed_failure("CheckResonatorQubitMapping", "2", second) is None
    assert fake.runner.distributed_failure("CheckResonatorQubitMapping", "2") is None


def test_completed_distribution_is_recorded_and_forgotten_by_a_crashing_rerun(
    fake: FakeRun,
) -> None:
    fake.mux_tasks = {"CheckResonatorQubitMapping"}
    fake.failed = {"2"}
    fake.runner.run_task("CheckResonatorQubitMapping", "0")

    completed = fake.runner.distributed_run("CheckResonatorQubitMapping", "1")
    assert completed is not None
    assert (completed.representative_qid, completed.failed, completed.error) == ("0", False, "")
    assert fake.runner.distributed_failure("CheckResonatorQubitMapping", "1") is None

    fake.crashes = {("CheckResonatorQubitMapping", "0")}
    with pytest.raises(RuntimeError):
        fake.runner.run_task("CheckResonatorQubitMapping", "0")
    assert fake.runner.distributed_run("CheckResonatorQubitMapping", "1") is None
    assert fake.runner.distributed_run("CheckResonatorQubitMapping", "2") is None


def test_a_crash_before_distribution_keeps_another_calls_runs(fake: FakeRun) -> None:
    fake.mux_tasks = {"CheckResonatorQubitMapping"}
    first = TaskInvocation(step_id="bringup", call_id="mapping_1")
    second = TaskInvocation(step_id="bringup", call_id="mapping_2")
    fake.crashes = {("mapping_1", "0")}

    with pytest.raises(RuntimeError):
        fake.runner.run_task("CheckResonatorQubitMapping", "0", invocation=first)
    fake.runner.run_task("CheckResonatorQubitMapping", "0", invocation=second)

    assert fake.runner.distributed_run("CheckResonatorQubitMapping", "2", first) is None
    completed = fake.runner.distributed_run("CheckResonatorQubitMapping", "2", second)
    assert completed is not None
    assert not completed.failed


class _RunnerSession:
    """The slice of CalibrationRuntime that a ``parallel_batch`` chunk uses, over a real runner."""

    backend_name = "qubex"
    mux_mapping = MuxMapping.legacy()

    def __init__(self, runner: ExecutionRunner) -> None:
        self.runner = runner

    def execute_task_batch(
        self,
        task_name: str,
        qids: list[str],
        *,
        parameters: Any = None,
        invocation: Any = None,
        mux_fanout: Any = None,
    ) -> Any:
        return self.runner.run_task_batch(
            task_name, qids, parameters, invocation=invocation, mux_fanout=mux_fanout
        )

    def distributed_task_run(
        self, task_name: str, qid: str, invocation: TaskInvocation | None = None
    ) -> DistributedRun | None:
        return self.runner.distributed_run(task_name, qid, invocation)


def _run_mux_group(
    fake: FakeRun,
    calls: list[TaskCall],
    qids: list[str] | None = None,
    *,
    continue_on_failure: bool = False,
) -> dict[str, Any]:
    from qdash.workflow.execution.barriers.mux_execution import execute_mux_chunk_with_session

    plan = StepCalls(
        step_id="bringup",
        calls=normalize_calls(calls),
        continue_on_failure=continue_on_failure,
    )
    session = cast("CalibrationRuntime", _RunnerSession(fake.runner))
    return dict(execute_mux_chunk_with_session(session, [qids or MUX_MEMBERS], plan, MagicMock()))


def _run_mux_step(
    fake: FakeRun,
    calls: list[TaskCall],
    qids: list[str] | None = None,
    *,
    continue_on_failure: bool = False,
) -> dict[str, list[tuple[str, str]]]:
    results = _run_mux_group(fake, calls, qids, continue_on_failure=continue_on_failure)
    return {
        qid: [(call["call_id"], call["status"]) for call in result["calls"]]
        for qid, result in results.items()
    }


def test_siblings_stop_after_a_failed_mux_call_when_the_representative_fails(
    fake: FakeRun,
) -> None:
    fake.mux_tasks = {"CheckResonatorSpectroscopy"}
    fake.failed = {"1", "2", "3"}
    fake.rejected = {("CheckResonatorSpectroscopy", "0")}

    calls = _run_mux_step(
        fake, [TaskCall(name="CheckResonatorSpectroscopy"), TaskCall(name="CheckT1")]
    )

    for qid in MUX_MEMBERS:
        assert calls[qid] == [("CheckResonatorSpectroscopy", "failed"), ("CheckT1", "skipped")]


def test_siblings_stop_at_the_first_of_two_calls_of_one_mux_task(fake: FakeRun) -> None:
    fake.mux_tasks = {"CheckResonatorSpectroscopy"}
    fake.failed_per_run = [{"2"}, set()]

    calls = _run_mux_step(
        fake,
        [
            TaskCall(name="CheckResonatorSpectroscopy", call_id="reso_1"),
            TaskCall(name="CheckT1"),
            TaskCall(name="CheckResonatorSpectroscopy", call_id="reso_2"),
        ],
    )

    assert calls["2"] == [("reso_1", "failed"), ("CheckT1", "skipped"), ("reso_2", "skipped")]
    assert calls["1"] == [
        ("reso_1", "skipped"),
        ("CheckT1", "success"),
        ("reso_2", "skipped"),
    ]


BRINGUP_CALLS = [
    TaskCall(name="CheckResonatorSpectroscopy"),
    TaskCall(name="CheckResonatorQubitMapping"),
    TaskCall(name="CheckQubitSpectroscopy"),
    TaskCall(name="CheckControlAmplitude"),
    TaskCall(name="CheckAdaptiveChevron"),
]
STOPPED_BRINGUP = [
    ("CheckResonatorSpectroscopy", "failed"),
    ("CheckResonatorQubitMapping", "skipped"),
    ("CheckQubitSpectroscopy", "skipped"),
    ("CheckControlAmplitude", "skipped"),
    ("CheckAdaptiveChevron", "skipped"),
]


def test_siblings_stop_when_the_representative_fails_before_distributing(fake: FakeRun) -> None:
    # The anemone MUX 12 run: the representative's resonator scan raised in run(),
    # so no sibling got a distributed run to fail on.
    fake.mux_tasks = {"CheckResonatorSpectroscopy", "CheckResonatorQubitMapping"}
    fake.crashes = {("CheckResonatorSpectroscopy", "0")}

    results = _run_mux_group(fake, BRINGUP_CALLS)

    for qid in MUX_MEMBERS:
        assert [(c["call_id"], c["status"]) for c in results[qid]["calls"]] == STOPPED_BRINGUP
    for qid in ["1", "2", "3"]:
        failed = results[qid]["calls"][0]
        assert failed["status"] == "failed"
        assert failed["error"] == (
            "MUX representative 0 failed: specified timecount is too late to schedule"
        )
        assert results[qid]["calls"][1] == {
            "call_id": "CheckResonatorQubitMapping",
            "name": "CheckResonatorQubitMapping",
            "status": "skipped",
            "reason": "stopped_after_failure",
            "after_call_id": "CheckResonatorSpectroscopy",
        }
    assert fake.ran == [("CheckResonatorSpectroscopy", "0")]


def test_siblings_with_a_completed_distribution_go_on_when_the_representative_fails(
    fake: FakeRun,
) -> None:
    fake.mux_tasks = {"CheckResonatorQubitMapping"}
    fake.failed = {"2"}
    fake.rejected = {("CheckResonatorQubitMapping", "0")}

    calls = _run_mux_step(
        fake,
        [TaskCall(name="CheckResonatorQubitMapping"), TaskCall(name="CheckQubitSpectroscopy")],
    )

    assert calls["0"] == [
        ("CheckResonatorQubitMapping", "failed"),
        ("CheckQubitSpectroscopy", "skipped"),
    ]
    assert calls["2"] == calls["0"]
    for qid in ["1", "3"]:
        assert calls[qid] == [
            ("CheckResonatorQubitMapping", "skipped"),
            ("CheckQubitSpectroscopy", "success"),
        ]
    assert ("CheckQubitSpectroscopy", "1") in fake.ran


def test_siblings_stop_at_a_mux_call_the_representative_skipped_after_failure(
    fake: FakeRun,
) -> None:
    fake.mux_tasks = {"CheckResonatorSpectroscopy"}
    calls = [
        TaskCall(name="CheckT1"),
        TaskCall(name="CheckResonatorSpectroscopy"),
        TaskCall(name="CheckQubitSpectroscopy"),
    ]
    # A successful earlier run of the step leaves completed distributions on record.
    _run_mux_step(fake, calls)
    fake.rejected = {("CheckT1", "0")}
    fake.ran = []

    results = _run_mux_group(fake, calls)

    assert [c["status"] for c in results["0"]["calls"]] == ["failed", "skipped", "skipped"]
    for qid in ["1", "2", "3"]:
        member = results[qid]["calls"]
        assert [(c["call_id"], c["status"]) for c in member] == [
            ("CheckT1", "success"),
            ("CheckResonatorSpectroscopy", "failed"),
            ("CheckQubitSpectroscopy", "skipped"),
        ]
        assert member[1]["status"] == "failed"
        assert member[1]["error"] == (
            "MUX representative 0 skipped after failure of CheckT1: rejected"
        )
        assert "task_id" not in member[1]
    assert {qid for call_id, qid in fake.ran if call_id == "CheckQubitSpectroscopy"} == set()


def test_siblings_go_on_after_an_undistributed_failure_when_the_step_continues(
    fake: FakeRun,
) -> None:
    fake.mux_tasks = {"CheckResonatorSpectroscopy"}
    fake.crashes = {("CheckResonatorSpectroscopy", "0")}

    calls = _run_mux_step(
        fake,
        [TaskCall(name="CheckResonatorSpectroscopy"), TaskCall(name="CheckT1")],
        continue_on_failure=True,
    )

    assert calls["0"] == [("CheckResonatorSpectroscopy", "failed"), ("CheckT1", "success")]
    for qid in ["1", "2", "3"]:
        assert calls[qid] == [("CheckResonatorSpectroscopy", "skipped"), ("CheckT1", "success")]


def test_a_stopping_mux_call_after_a_continuing_one_stops_the_siblings(fake: FakeRun) -> None:
    fake.mux_tasks = {"CheckResonatorSpectroscopy", "CheckResonatorQubitMapping"}
    fake.crashes = {("CheckResonatorSpectroscopy", "0"), ("CheckResonatorQubitMapping", "0")}

    calls = _run_mux_step(
        fake,
        [
            TaskCall(name="CheckResonatorSpectroscopy", on_failure="continue"),
            TaskCall(name="CheckResonatorQubitMapping"),
            TaskCall(name="CheckQubitSpectroscopy"),
        ],
    )

    for qid in ["1", "2", "3"]:
        assert calls[qid] == [
            ("CheckResonatorSpectroscopy", "skipped"),
            ("CheckResonatorQubitMapping", "failed"),
            ("CheckQubitSpectroscopy", "skipped"),
        ]


def test_a_sibling_run_without_its_representative_skips_mux_calls(
    fake: FakeRun,
) -> None:
    fake.mux_tasks = {"CheckResonatorSpectroscopy"}

    calls = _run_mux_step(
        fake,
        [TaskCall(name="CheckResonatorSpectroscopy"), TaskCall(name="CheckT1")],
        ["1"],
    )

    assert calls == {"1": [("CheckResonatorSpectroscopy", "skipped"), ("CheckT1", "success")]}


def test_siblings_stop_at_the_first_of_two_calls_when_the_representative_fails_before_distributing(
    fake: FakeRun,
) -> None:
    fake.mux_tasks = {"CheckResonatorSpectroscopy"}
    fake.crashes = {("reso_1", "0")}

    calls = _run_mux_step(
        fake,
        [
            TaskCall(name="CheckResonatorSpectroscopy", call_id="reso_1"),
            TaskCall(name="CheckT1"),
            TaskCall(name="CheckResonatorSpectroscopy", call_id="reso_2"),
        ],
    )

    for qid in MUX_MEMBERS:
        assert calls[qid] == [("reso_1", "failed"), ("CheckT1", "skipped"), ("reso_2", "skipped")]
    assert fake.ran == [("reso_1", "0")]


def test_representative_runs_first_in_a_group_that_lists_it_later(fake: FakeRun) -> None:
    # A checkerboard ordering can put other slots ahead of slot 0.
    fake.mux_tasks = {"CheckResonatorSpectroscopy"}
    fake.crashes = {("CheckResonatorSpectroscopy", "0")}

    results = _run_mux_group(
        fake,
        [TaskCall(name="CheckResonatorSpectroscopy"), TaskCall(name="CheckT1")],
        ["1", "0", "2", "3"],
    )

    assert list(results) == ["1", "0", "2", "3"]
    for qid in MUX_MEMBERS:
        calls = [(c["call_id"], c["status"]) for c in results[qid]["calls"]]
        assert calls == [("CheckResonatorSpectroscopy", "failed"), ("CheckT1", "skipped")]
    assert fake.ran == [("CheckResonatorSpectroscopy", "0")]


def test_a_group_without_mux_tasks_keeps_its_order(fake: FakeRun) -> None:
    _run_mux_step(fake, [TaskCall(name="CheckT1")], ["1", "0", "2", "3"])

    assert fake.ran == [("CheckT1", qid) for qid in ["1", "0", "2", "3"]]


def test_siblings_stop_when_a_rerun_fails_while_being_prepared(
    fake: FakeRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.mux_tasks = {"CheckResonatorSpectroscopy"}
    calls = [TaskCall(name="CheckResonatorSpectroscopy"), TaskCall(name="CheckT1")]
    # The first run distributes completed runs to every sibling.
    _run_mux_step(fake, calls)
    fake.ran = []

    def reject_plan(*_args: Any) -> Any:
        raise ValueError("unknown task parameters")

    monkeypatch.setattr(fake.runner, "_plan_task_run", reject_plan)
    results = _run_mux_group(fake, calls)

    for qid in ["1", "2", "3"]:
        member = results[qid]["calls"]
        assert [(c["call_id"], c["status"]) for c in member] == [
            ("CheckResonatorSpectroscopy", "failed"),
            ("CheckT1", "skipped"),
        ]
        assert member[0]["status"] == "failed"
        assert member[0]["error"] == "MUX representative 0 failed: unknown task parameters"
    assert fake.ran == []


def test_task_state_resolves_qubit_aliases_but_keeps_coupling_ids() -> None:
    state = TaskState(qids=["Q01"])
    state.set_upstream_task_ids_by_qid({"1": "task-1", "Q00": "task-0", "0-1": "task-01"})

    assert state.ensure_task_exists("CheckRabi", TaskTypes.QUBIT, "Q01").upstream_id == "task-1"
    assert state.ensure_task_exists("CheckRabi", TaskTypes.QUBIT, "0").upstream_id == "task-0"
    assert state.ensure_task_exists("CheckZX90", TaskTypes.COUPLING, "0-1").upstream_id == (
        "task-01"
    )


def test_explicit_upstream_applies_to_every_target(fake: FakeRun) -> None:
    run_batch(fake, "CheckQubitSpectroscopy", MUX_MEMBERS)
    fake.runner.run_task_batch("CheckControlAmplitude", MUX_MEMBERS, upstream_id="explicit")

    links = fake.links("CheckControlAmplitude", MUX_MEMBERS)
    assert {upstream for upstream, _ in links.values()} == {"explicit"}


def test_coupling_task_chains_to_its_own_previous_run(fake: FakeRun) -> None:
    fake.task_type = TaskTypes.COUPLING
    first = run_batch(fake, "CheckCrossResonance", ["0-1", "2-3"])
    second = run_batch(fake, "CheckZX90", ["0-1", "2-3"])

    assert second["0-1"][0] == first["0-1"][1]
    assert second["2-3"][0] == first["2-3"][1]


def test_global_task_keeps_first_target_upstream(fake: FakeRun) -> None:
    run_batch(fake, "CheckQubitSpectroscopy", ["0"])
    previous = fake.runner._last_executed_task_id_by_qid["0"]
    fake.task_type = TaskTypes.GLOBAL

    fake.runner.run_task("CheckGlobalNoise", "0")

    task = fake.last_context.state.get_task("CheckGlobalNoise", TaskTypes.GLOBAL, "")
    assert task.upstream_id == previous


def test_task_state_explicit_upstream_clears_per_qid_ids() -> None:
    state = TaskState(qids=["0", "1"])
    state.set_upstream_task_ids_by_qid({"0": "task-0"}, fallback_task_id="fallback")
    state.set_upstream_task_id("explicit")

    task = state.ensure_task_exists("CheckRabi", TaskTypes.QUBIT, "1")

    assert task.upstream_id == "explicit"


def test_task_state_per_qid_ids_resolve_by_task_type() -> None:
    state = TaskState(qids=["0", "1"])
    state.set_upstream_task_ids_by_qid({"0": "task-0"}, fallback_task_id="fallback")

    assert state.ensure_task_exists("CheckRabi", TaskTypes.QUBIT, "0").upstream_id == "task-0"
    assert state.ensure_task_exists("CheckRabi", TaskTypes.QUBIT, "1").upstream_id == ""
    assert state.ensure_task_exists("Sys", TaskTypes.SYSTEM, "").upstream_id == "fallback"
