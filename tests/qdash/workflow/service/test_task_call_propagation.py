"""Call identity reaches every scheduling path, and each path keeps its own barriers.

The parallel runners normally fan out to Dask processes. Here they run the same
worker functions (``calibrate_mux_qubits``, ``calibrate_single_qubit``,
``execute_coupling_pair``, ``calibrate_qubit_batch`` paths) in-process, with
the isolated session replaced by a recording fake, so the test sees exactly
which call each target executed, in which order, and with which identity.
"""

from __future__ import annotations

import contextlib
import itertools
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

import qdash_qubex.tasks  # noqa: F401 - registers the qubex tasks
from qdash.common.mux_mapping import MuxMapping, MuxMappingSnapshot
from qdash.datamodel.task_call import TaskCall
from qdash.workflow.engine.runner import DistributedRun
from qdash.workflow.service._internal import scheduling_tasks
from qdash.workflow.service.results import OneQubitResult, QubitCalibData, TwoQubitResult
from qdash.workflow.service.steps import (
    BringUp,
    FilterByStatus,
    OneQubit,
    StepContext,
    TwoQubit,
)
from qdash.workflow.service.targets import MuxTargets, QubitTargets
from tests.qdash.workflow.calibration_session_fake import install_fake_session

if TYPE_CHECKING:
    from collections.abc import Generator

    from qdash.datamodel.one_qubit_execution_mode import OneQubitExecutionMode
    from qdash.workflow.service._internal.runtime import ExecutionRuntime


def _one_qubit(ctx: StepContext, step_id: str) -> OneQubitResult:
    result = ctx.get_step_result(step_id)
    assert isinstance(result, OneQubitResult)
    return result


def _two_qubit(ctx: StepContext, step_id: str) -> TwoQubitResult:
    result = ctx.get_step_result(step_id)
    assert isinstance(result, TwoQubitResult)
    return result


def _qubit(result: OneQubitResult, qid: str) -> QubitCalibData:
    data = result.get_qubit(qid)
    assert data is not None
    return data


REPEATED = [
    TaskCall(name="CheckRamsey", call_id="ramsey_coarse", run={"detuning": 0.001}),
    TaskCall(name="CheckRamsey", call_id="ramsey_fine", run={"detuning": 0.0002}),
]


class RecordingSession:
    """A worker session that records calls and fails where it is told to."""

    backend_name = "qubex"
    mux_mapping = MuxMapping.legacy()

    def __init__(
        self,
        log: list[tuple[str, str, str, str]],
        fail: set[tuple[str, str]],
        distributed_failures: set[tuple[str, str]] | None = None,
        distributed_completions: set[tuple[str, str]] | None = None,
    ) -> None:
        self.log = log
        self.fail = fail
        self.distributed_failures = distributed_failures or set()
        self.distributed_completions = distributed_completions or set()
        self.parameters: dict[str, Any] = {}
        self.ids = itertools.count()

    def execute_task(
        self, task_name: str, qid: str, *, parameters: Any = None, invocation: Any = None
    ) -> dict[str, Any]:
        task_id = f"task-{next(self.ids)}-{qid}-{invocation.call_id}"
        self.log.append((invocation.step_id, invocation.call_id, task_name, qid))
        self.parameters[invocation.call_id] = parameters
        assert invocation.plan_digest == "digest-1"
        if (invocation.call_id, qid) in self.fail:
            error = ValueError("rejected")
            error.qdash_task_ids = {qid: task_id}  # ty: ignore[missing-attribute]
            raise error
        return {"task_id": task_id}

    def execute_task_batch(
        self, task_name: str, qids: list[str], *, parameters: Any = None, invocation: Any = None
    ) -> dict[str, dict[str, Any]]:
        results = {}
        self.parameters[invocation.call_id] = parameters
        for qid in qids:
            self.log.append((invocation.step_id, invocation.call_id, task_name, qid))
            failed = (invocation.call_id, qid) in self.fail
            results[qid] = {
                "task_id": f"task-{next(self.ids)}-{qid}-{invocation.call_id}",
                "status": "failed" if failed else "success",
            }
        return results

    def distributed_task_run(
        self, task_name: str, qid: str, invocation: Any = None
    ) -> DistributedRun | None:
        assert invocation is not None
        assert invocation.call_id == task_name
        if (task_name, qid) in self.distributed_completions:
            return DistributedRun(representative_qid="0", task_id=f"dist-{qid}", failed=False)
        if (task_name, qid) not in self.distributed_failures:
            return None
        return DistributedRun(
            representative_qid="0", task_id=f"dist-{qid}", failed=True, error="no_response"
        )

    def finish_calibration(self, **_: Any) -> None:
        pass


def _worker_spec() -> Any:
    from qdash.workflow.service._internal.settings import (
        RuntimeSettings,
        WorkerLease,
        WorkerSpec,
    )

    return WorkerSpec(
        settings=RuntimeSettings(
            username="alice", chip_id="64Q", project_id="project-1", backend_name="qubex"
        ).for_worker(),
        lease=WorkerLease(execution_id="exec-1"),
        mux_mapping=MuxMappingSnapshot.of(MuxMapping.legacy()),
    )


def _session() -> ExecutionRuntime:
    return cast(
        "ExecutionRuntime",
        SimpleNamespace(
            username="alice",
            chip_id="64Q",
            backend_name="qubex",
            execution_id="exec-1",
            project_id="project-1",
            task_parameters={},
            plan_digest="digest-1",
            mux_mapping=MuxMapping.legacy(),
            worker_spec=_worker_spec,
            record_stage_result=lambda *args: None,
        ),
    )


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Run the Dask fan-out in-process with recording isolated sessions."""
    from qdash.workflow.service._internal import strategy

    log: list[tuple[str, str, str, str]] = []
    fail: set[tuple[str, str]] = set()
    distributed_failures: set[tuple[str, str]] = set()
    distributed_completions: set[tuple[str, str]] = set()
    sessions: list[RecordingSession] = []
    groups: list[list[str]] = []

    specs: list[Any] = []

    @contextlib.contextmanager
    def borrowed(worker: Any, qids: list[str]) -> Generator[RecordingSession]:
        specs.append(worker)
        session = RecordingSession(log, fail, distributed_failures, distributed_completions)
        sessions.append(session)
        yield session

    monkeypatch.setattr(scheduling_tasks, "borrowed_session", borrowed)

    def mux_parallel(*, mux_groups: list[list[str]], plan: Any, worker: Any) -> Any:
        groups.extend(mux_groups)
        results: dict[str, Any] = {}
        for group in mux_groups:
            results.update(scheduling_tasks.calibrate_mux_qubits(group, plan, worker))
        return results

    def qubit_parallel(*, qids: list[str], plan: Any, worker: Any) -> Any:
        groups.append(list(qids))
        return dict(scheduling_tasks.calibrate_single_qubit(qid, plan, worker) for qid in qids)

    def coupling_parallel(*, coupling_qids: list[str], plan: Any, worker: Any) -> Any:
        groups.append(list(coupling_qids))
        return dict(
            scheduling_tasks.execute_coupling_pair(cqid, plan, worker) for cqid in coupling_qids
        )

    monkeypatch.setattr(
        "qdash.workflow.service._internal.one_qubit_stage_runner.run_mux_calibrations_parallel",
        mux_parallel,
    )
    monkeypatch.setattr(strategy, "run_qubit_calibrations_parallel", qubit_parallel)
    monkeypatch.setattr(scheduling_tasks, "run_coupling_calibrations_parallel", coupling_parallel)
    monkeypatch.setattr(
        "qdash.workflow.service._internal.strategy.OneQubitStrategy._get_wiring_config_path",
        lambda self, chip_id: "wiring.yaml",
    )
    return SimpleNamespace(
        log=log,
        fail=fail,
        distributed_failures=distributed_failures,
        distributed_completions=distributed_completions,
        sessions=sessions,
        groups=groups,
        specs=specs,
    )


def _schedule(monkeypatch: pytest.MonkeyPatch) -> None:
    from qdash.workflow.service._internal import strategy

    schedule = SimpleNamespace(
        # MUX groups (parallel_by_mux), rounds (parallel_by_round) and batch steps
        # (simultaneous_spectroscopy) over the same four qubits.
        stages=[SimpleNamespace(box_type="A", parallel_groups=[["0", "1"], ["4", "5"]])],
        rounds=[
            SimpleNamespace(box_type="A", parallel_qids=["0", "4"], round_index=0),
            SimpleNamespace(box_type="A", parallel_qids=["1", "5"], round_index=1),
        ],
        total_rounds=2,
        steps=[
            SimpleNamespace(box_type="A", parallel_qids=["0", "4"], step_index=0),
            SimpleNamespace(box_type="A", parallel_qids=["1", "5"], step_index=1),
        ],
        metadata={},
    )
    scheduler = SimpleNamespace(
        generate_from_mux=lambda **_: schedule,
        generate_rounds_from_mux=lambda **_: schedule,
        generate_simultaneous_spectroscopy_batches_from_mux=lambda **_: schedule,
    )
    monkeypatch.setattr(strategy, "OneQubitScheduler", lambda **_: scheduler)


def _per_target(log: list[tuple[str, str, str, str]], qid: str) -> list[str]:
    return [call_id for _, call_id, _, target in log if target == qid]


@pytest.mark.parametrize("mode", ["parallel_by_round", "parallel_by_mux"])
def test_parallel_modes_run_every_call_per_target_in_order(
    recorder: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, mode: OneQubitExecutionMode
) -> None:
    _schedule(monkeypatch)
    recorder.fail.add(("ramsey_coarse", "4"))
    step = OneQubit(step_id="ramsey", execution_mode=mode, tasks=list(REPEATED))

    ctx = step.execute(_session(), QubitTargets(["0", "1", "4", "5"]), StepContext())

    result = _one_qubit(ctx, "ramsey")
    for qid in ("0", "1", "5"):
        assert _per_target(recorder.log, qid) == ["ramsey_coarse", "ramsey_fine"]
        calls = _qubit(result, qid).calls
        assert [call.status for call in calls] == ["success", "success"]
        assert len({call.task_id for call in calls}) == 2
    # Fail-fast is per target: qubit 4 stops after its coarse call, the others continue.
    assert _per_target(recorder.log, "4") == ["ramsey_coarse"]
    assert [call.status for call in _qubit(result, "4").calls] == ["failed", "skipped"]
    assert {step_id for step_id, *_ in recorder.log} == {"ramsey"}
    # Each call carried its own settings to the worker.
    for session in recorder.sessions:
        for call in REPEATED:
            if call.resolved_call_id in session.parameters:
                assert session.parameters[call.resolved_call_id] == call.settings()
    # 4 targets x 2 calls, minus the call skipped after qubit 4's failure.
    task_ids = {
        call.task_id
        for data in result.qubits.values()
        for call in data.calls
        if call.task_id is not None and call.task_id != ""
    }
    assert len(task_ids) == 7
    if mode == "parallel_by_mux":
        # One worker per MUX group runs its qubits one after another.
        assert recorder.groups == [["0", "1"], ["4", "5"]]
        assert len(recorder.sessions) == 2
    else:
        # One parallel run per round; each qubit has its own worker.
        assert recorder.groups == [["0", "4"], ["1", "5"]]
        assert len(recorder.sessions) == 4


def test_serial_mode_runs_calls_in_the_parent_session(
    recorder: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.workflow.service._internal.session_context import (
        clear_current_session,
        set_current_session,
    )

    _schedule(monkeypatch)
    parent = RecordingSession(recorder.log, recorder.fail)
    set_current_session(cast("ExecutionRuntime", parent))
    try:
        step = OneQubit(step_id="ramsey", execution_mode="sequential", tasks=list(REPEATED))
        ctx = step.execute(_session(), QubitTargets(["0", "1"]), StepContext())
    finally:
        clear_current_session()

    assert recorder.sessions == []
    assert [(call_id, qid) for _, call_id, _, qid in recorder.log] == [
        ("ramsey_coarse", "0"),
        ("ramsey_fine", "0"),
        ("ramsey_coarse", "1"),
        ("ramsey_fine", "1"),
    ]
    fine = _qubit(_one_qubit(ctx, "ramsey"), "1").call("ramsey_fine")
    assert fine is not None
    assert fine.status == "success"


def test_mux_tasks_run_on_representatives_and_are_skipped_on_the_others(
    recorder: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _schedule(monkeypatch)
    step = BringUp(
        execution_mode="parallel_by_mux",
        tasks=[
            TaskCall(name="CheckResonatorSpectroscopy"),
            TaskCall(name="CheckT1"),
        ],
    )

    ctx = step.execute(_session(), MuxTargets(mux_ids=[0, 1]), StepContext())

    result = _one_qubit(ctx, "bringup")
    assert _per_target(recorder.log, "0") == ["CheckResonatorSpectroscopy", "CheckT1"]
    assert _per_target(recorder.log, "1") == ["CheckT1"]
    skipped = _qubit(result, "1").call("CheckResonatorSpectroscopy")
    assert skipped is not None
    assert (skipped.status, skipped.reason, skipped.task_id) == (
        "skipped",
        "not_mux_representative",
        None,
    )
    # 2 representatives x 2 calls + 2 members x 1 call.
    assert len(recorder.log) == 6
    assert _qubit(result, "1").status == "success"


def test_failed_mux_distribution_stops_the_members_later_calls(
    recorder: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _schedule(monkeypatch)
    recorder.distributed_failures.add(("CheckResonatorSpectroscopy", "1"))
    step = BringUp(
        execution_mode="parallel_by_mux",
        tasks=[TaskCall(name="CheckResonatorSpectroscopy"), TaskCall(name="CheckT1")],
    )

    ctx = step.execute(_session(), MuxTargets(mux_ids=[0, 1]), StepContext())
    result = _one_qubit(ctx, "bringup")

    assert _per_target(recorder.log, "0") == ["CheckResonatorSpectroscopy", "CheckT1"]
    assert _per_target(recorder.log, "1") == []
    assert _per_target(recorder.log, "5") == ["CheckT1"]
    member = _qubit(result, "1")
    assert member.status == "failed"
    failed = member.call("CheckResonatorSpectroscopy")
    assert failed is not None
    assert (failed.status, failed.task_id) == ("failed", "dist-1")
    assert "MUX distribution failed: no_response" in (failed.error or "")
    stopped = member.call("CheckT1")
    assert stopped is not None
    assert (stopped.status, stopped.reason) == ("skipped", "stopped_after_failure")


def test_failed_mux_distribution_continues_when_the_step_continues_on_failure(
    recorder: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _schedule(monkeypatch)
    recorder.distributed_failures.add(("CheckResonatorSpectroscopy", "1"))
    step = OneQubit(
        step_id="custom",
        execution_mode="parallel_by_mux",
        tasks=[TaskCall(name="CheckResonatorSpectroscopy"), TaskCall(name="CheckT1")],
        continue_on_failure=True,
    )

    result = _one_qubit(step.execute(_session(), MuxTargets(mux_ids=[0]), StepContext()), "custom")

    assert _per_target(recorder.log, "1") == ["CheckT1"]
    skipped = _qubit(result, "1").call("CheckResonatorSpectroscopy")
    assert skipped is not None
    assert (skipped.status, skipped.reason) == ("skipped", "not_mux_representative")
    assert _qubit(result, "1").status == "success"


def test_representative_failure_before_distribution_stops_its_members(
    recorder: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _schedule(monkeypatch)
    recorder.fail.add(("CheckResonatorSpectroscopy", "0"))
    step = BringUp(
        execution_mode="parallel_by_mux",
        tasks=[
            TaskCall(name="CheckResonatorSpectroscopy"),
            TaskCall(name="CheckResonatorQubitMapping"),
            TaskCall(name="CheckQubitSpectroscopy"),
        ],
    )

    result = _one_qubit(
        step.execute(_session(), MuxTargets(mux_ids=[0, 1]), StepContext()), "bringup"
    )

    assert _per_target(recorder.log, "1") == []
    assert _per_target(recorder.log, "5") == ["CheckQubitSpectroscopy"]
    member = _qubit(result, "1")
    assert member.status == "failed"
    failed = member.call("CheckResonatorSpectroscopy")
    assert failed is not None
    assert failed.status == "failed"
    assert failed.error == "MUX representative 0 failed: rejected"
    representative = _qubit(result, "0").call("CheckResonatorSpectroscopy")
    assert representative is not None
    assert failed.task_id == representative.task_id
    for name in ["CheckResonatorQubitMapping", "CheckQubitSpectroscopy"]:
        stopped = member.call(name)
        assert stopped is not None
        assert (stopped.status, stopped.reason) == ("skipped", "stopped_after_failure")


def test_member_with_a_completed_distribution_goes_on_when_the_representative_fails(
    recorder: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _schedule(monkeypatch)
    recorder.fail.add(("CheckResonatorQubitMapping", "0"))
    recorder.distributed_completions.add(("CheckResonatorQubitMapping", "1"))
    step = BringUp(
        execution_mode="parallel_by_mux",
        tasks=[
            TaskCall(name="CheckResonatorQubitMapping"),
            TaskCall(name="CheckQubitSpectroscopy"),
        ],
    )

    result = _one_qubit(step.execute(_session(), MuxTargets(mux_ids=[0]), StepContext()), "bringup")

    assert _per_target(recorder.log, "0") == ["CheckResonatorQubitMapping"]
    assert _per_target(recorder.log, "1") == ["CheckQubitSpectroscopy"]
    skipped = _qubit(result, "1").call("CheckResonatorQubitMapping")
    assert skipped is not None
    assert (skipped.status, skipped.reason) == ("skipped", "not_mux_representative")
    assert _qubit(result, "1").status == "success"


def test_member_stops_at_a_mux_call_its_representative_skipped_after_failure(
    recorder: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _schedule(monkeypatch)
    recorder.fail.add(("CheckT1", "0"))
    step = OneQubit(
        step_id="custom",
        execution_mode="parallel_by_mux",
        tasks=[
            TaskCall(name="CheckT1"),
            TaskCall(name="CheckResonatorSpectroscopy"),
            TaskCall(name="CheckQubitSpectroscopy"),
        ],
    )

    result = _one_qubit(step.execute(_session(), MuxTargets(mux_ids=[0]), StepContext()), "custom")

    assert _per_target(recorder.log, "1") == ["CheckT1"]
    failed = _qubit(result, "1").call("CheckResonatorSpectroscopy")
    assert failed is not None
    assert failed.status == "failed"
    assert failed.error == "MUX representative 0 skipped after failure of CheckT1: rejected"
    stopped = _qubit(result, "1").call("CheckQubitSpectroscopy")
    assert stopped is not None
    assert (stopped.status, stopped.reason) == ("skipped", "stopped_after_failure")


def test_batch_mode_runs_each_call_once_per_batch(
    recorder: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _schedule(monkeypatch)
    parent = RecordingSession(recorder.log, recorder.fail)
    recorder.fail.add(("spec_coarse", "4"))
    monkeypatch.setattr(
        "qdash.workflow.service._internal.one_qubit_stage_runner.get_session", lambda: parent
    )
    step = OneQubit(
        step_id="spectroscopy",
        execution_mode="simultaneous_spectroscopy",
        tasks=[
            TaskCall(name="CheckQubitSpectroscopy", call_id="spec_coarse"),
            TaskCall(name="CheckQubitSpectroscopy", call_id="spec_fine", run={"shots": 2048}),
        ],
    )
    ctx = step.execute(_session(), QubitTargets(["0", "1", "4", "5"]), StepContext())

    # One batch per schedule round and call; qubit 4 leaves after its failed coarse call.
    assert [(call_id, qid) for _, call_id, _, qid in recorder.log] == [
        ("spec_coarse", "0"),
        ("spec_coarse", "4"),
        ("spec_fine", "0"),
        ("spec_coarse", "1"),
        ("spec_coarse", "5"),
        ("spec_fine", "1"),
        ("spec_fine", "5"),
    ]
    result = _one_qubit(ctx, "spectroscopy")
    assert [c.status for c in _qubit(result, "4").calls] == ["failed", "skipped"]
    assert parent.parameters["spec_fine"]["run"] == {"shots": {"value": 2048}}


@pytest.mark.parametrize("continue_after_missing", [False, True])
def test_batch_missing_target_is_failed_and_obeys_call_policy(
    recorder: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    continue_after_missing: bool,
) -> None:
    _schedule(monkeypatch)
    parent = RecordingSession(recorder.log, recorder.fail)
    execute_batch = parent.execute_task_batch

    def incomplete_batch(*args: Any, **kwargs: Any) -> dict[str, dict[str, Any]]:
        results = execute_batch(*args, **kwargs)
        if kwargs["invocation"].call_id == "spec_coarse":
            results.pop("4", None)
        return results

    monkeypatch.setattr(parent, "execute_task_batch", incomplete_batch)
    monkeypatch.setattr(
        "qdash.workflow.service._internal.one_qubit_stage_runner.get_session", lambda: parent
    )
    step = OneQubit(
        step_id="spectroscopy",
        execution_mode="simultaneous_spectroscopy",
        tasks=[
            TaskCall(
                name="CheckQubitSpectroscopy",
                call_id="spec_coarse",
                on_failure="continue" if continue_after_missing else "stop",
            ),
            TaskCall(name="CheckQubitSpectroscopy", call_id="spec_fine"),
        ],
    )
    ctx = step.execute(_session(), QubitTargets(["0", "4"]), StepContext())
    result = ctx.get_step_result("spectroscopy")
    assert isinstance(result, OneQubitResult)
    missing = result.get_qubit("4")
    assert missing is not None
    assert missing.status == "failed"
    assert missing.calls[0].status == "failed"
    assert missing.calls[0].task_id is None
    assert "returned no result for target 4" in (missing.calls[0].error or "")
    assert missing.calls[1].status == ("success" if continue_after_missing else "skipped")
    assert _per_target(recorder.log, "4") == (
        ["spec_coarse", "spec_fine"] if continue_after_missing else ["spec_coarse"]
    )
    unaffected = result.get_qubit("0")
    assert unaffected is not None
    assert [call.status for call in unaffected.calls] == ["success", "success"]


def test_batch_mode_rejects_input_overrides_before_any_batch(
    recorder: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _schedule(monkeypatch)
    step = OneQubit(
        step_id="spectroscopy",
        execution_mode="simultaneous_spectroscopy",
        tasks=[TaskCall(name="CheckQubitSpectroscopy", input={"qubit_frequency": 5.0})],
    )

    with pytest.raises(ValueError, match="calibration input overrides"):
        step.execute(_session(), QubitTargets(["0", "1"]), StepContext())
    assert recorder.log == []


@pytest.mark.parametrize("mode", ["parallel_by_round", "parallel_by_mux"])
def test_isolated_workers_receive_each_calls_input_and_writeback(
    recorder: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, mode: OneQubitExecutionMode
) -> None:
    """Call settings travel with the plan; workers have no session-wide write-back policy."""
    _schedule(monkeypatch)
    measure = TaskCall(
        name="CheckRabi",
        call_id="rabi_measure",
        input={"control_frequency": 5.0},
        update_calibration_parameters=False,
    )
    calibrate = TaskCall(name="CheckRabi", call_id="rabi_calibrate")
    step = OneQubit(step_id="rabi", execution_mode=mode, tasks=[measure, calibrate])

    step.execute(_session(), QubitTargets(["0", "1", "4", "5"]), StepContext())

    assert recorder.sessions
    for session in recorder.sessions:
        assert session.parameters["rabi_measure"] == {
            "run": {},
            "input": {"control_frequency": 5.0},
            "update_calibration_parameters": False,
        }
        # A call that does not set it leaves the decision to the worker's defaults (True).
        assert "update_calibration_parameters" not in session.parameters["rabi_calibrate"]
    assert recorder.specs
    assert all(spec.settings.github.push.enabled is False for spec in recorder.specs)


def test_stage_runner_batch_carries_measurement_only_calls(
    recorder: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _schedule(monkeypatch)
    parent = RecordingSession(recorder.log, recorder.fail)
    monkeypatch.setattr(
        "qdash.workflow.service._internal.one_qubit_stage_runner.get_session", lambda: parent
    )
    step = OneQubit(
        step_id="spectroscopy",
        execution_mode="simultaneous_spectroscopy",
        tasks=[
            TaskCall(
                name="CheckQubitSpectroscopy",
                call_id="spec_measure",
                update_calibration_parameters=False,
            )
        ],
    )

    step.execute(_session(), QubitTargets(["0", "1"]), StepContext())

    assert parent.parameters["spec_measure"]["update_calibration_parameters"] is False


def test_two_qubit_calls_carry_identity_per_coupling(recorder: SimpleNamespace) -> None:
    recorder.fail.add(("zx90_check_coarse", "0-1"))
    calls = [
        TaskCall(name="CheckZX90", call_id="zx90_check_coarse"),
        TaskCall(name="CheckZX90", call_id="zx90_check_fine", on_failure="continue"),
    ]
    step = TwoQubit(step_id="zx90", tasks=calls)
    ctx = StepContext(candidate_qids=["0", "1", "4", "5"])
    ctx.metadata["cr_schedule"] = [[("0", "1"), ("4", "5")]]

    ctx = step.execute(_session(), QubitTargets([]), ctx)

    result = _two_qubit(ctx, "zx90")
    # on_failure="continue" on the fine call does not rescue the coarse failure's
    # stop: the coarse call inherits the step's fail-fast policy.
    assert _per_target(recorder.log, "0-1") == ["zx90_check_coarse"]
    assert _per_target(recorder.log, "4-5") == ["zx90_check_coarse", "zx90_check_fine"]
    coupling = result.get_coupling("0-1")
    assert coupling is not None
    assert [c.status for c in coupling.calls] == ["failed", "skipped"]
    assert result.successful_couplings() == ["4-5"]


def test_pipeline_filter_reads_the_custom_step_call(
    recorder: SimpleNamespace, monkeypatch: Any
) -> None:
    _schedule(monkeypatch)
    recorder.fail.add(("ramsey_fine", "1"))
    session = _session()
    ctx = StepContext(candidate_qids=["0", "1"])
    step = OneQubit(
        step_id="ramsey",
        execution_mode="parallel_by_mux",
        tasks=list(REPEATED),
        continue_on_failure=True,
    )
    ctx = step.execute(session, QubitTargets(["0", "1"]), ctx)
    ctx = FilterByStatus(step="ramsey", call_id="ramsey_fine").execute(
        session, QubitTargets(["0", "1"]), ctx
    )
    assert ctx.candidate_qids == ["0"]
    ctx.candidate_qids = ["0", "1"]
    ctx = FilterByStatus(step="ramsey", call_id="ramsey_coarse").execute(
        session, QubitTargets(["0", "1"]), ctx
    )
    assert ctx.candidate_qids == ["0", "1"]


@pytest.mark.parametrize(
    ("template_name", "failed_call"),
    [
        ("coherence_check", "rabi_initial"),
        ("qubit_health_check", "rabi_initial"),
        ("qubit_health_check", "ConfigureEF"),
    ],
)
def test_check_templates_run_one_step_with_per_target_fail_fast(
    recorder: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, template_name: str, failed_call: str
) -> None:
    """Each check finishes a round before starting the next round."""
    import importlib

    template = importlib.import_module(f"qdash_qubex.templates.{template_name}")
    captured: dict[str, Any] = {}

    fake = install_fake_session(monkeypatch, template)
    original_run = fake.run

    def capture(self: Any, *args: Any, **kwargs: Any) -> None:
        recorded = original_run(self, *args, **kwargs)
        captured["kwargs"] = recorded["kwargs"]
        captured["targets"] = recorded["targets"]
        captured["steps"] = recorded["steps"]

    monkeypatch.setattr(fake, "run", capture)
    getattr(template, template_name)(username="alice", chip_id="64Q", qids=["0", "1", "4", "5"])
    _schedule(monkeypatch)
    recorder.fail.add((failed_call, "4"))

    (step,) = captured["steps"]
    ctx = step.execute(_session(), captured["targets"], StepContext())

    full_sequence = [
        "configure_initial",
        "CheckChevron",
        "rabi_initial",
        "CheckT1",
        "CheckT2Echo",
        "ramsey_short",
        "configure_long_ramsey",
        "rabi_long_ramsey",
        "ramsey_long",
    ]
    if template_name == "qubit_health_check":
        full_sequence.extend(("ConfigureEF", "CheckEFChevron"))
    assert {step_id for step_id, *_ in recorder.log} == {template_name}
    for qid in ("0", "1", "5"):
        assert _per_target(recorder.log, qid) == full_sequence
    failure_index = full_sequence.index(failed_call)
    assert _per_target(recorder.log, "4") == full_sequence[: failure_index + 1]

    result = ctx.get_step_result(template_name)
    assert isinstance(result, OneQubitResult)
    for qid in ("0", "1", "5"):
        data = result.get_qubit(qid)
        assert data is not None
        assert data.status == "success"
        assert [call.status for call in data.calls] == ["success"] * len(full_sequence)
    failed = result.get_qubit("4")
    assert failed is not None
    assert failed.status == "failed"
    assert [call.status for call in failed.calls] == (
        ["success"] * failure_index
        + ["failed"]
        + ["skipped"] * (len(full_sequence) - failure_index - 1)
    )

    # The first round (qubits 0 and 4) finishes its checks before the second round starts.
    order = [(call_id, qid) for _, call_id, _, qid in recorder.log]
    assert order.index((full_sequence[-1], "0")) < order.index(("configure_initial", "1"))

    # Workers receive call-level settings only, keyed by each call's own id.
    tasks = {call.resolved_call_id: call for call in step.tasks}
    assert "task_parameters" not in captured["kwargs"]
    for session in recorder.sessions:
        for call_id in (
            "ramsey_short",
            "ramsey_long",
            "CheckChevron",
            "ConfigureEF",
            "CheckEFChevron",
        ):
            if call_id in session.parameters:
                assert session.parameters[call_id] == tasks[call_id].settings()
        if "ramsey_long" in session.parameters:
            assert session.parameters["ramsey_long"]["run"] == {
                "time_range": {"value": (0, 50_001, 500), "value_type": "np.arange"},
                "detuning": {"value": 0.0002},
            }
