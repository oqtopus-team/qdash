"""Chunked ``parallel_by_mux`` execution: several MUXes in one worker session."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.task_call import StepCalls, TaskCall, normalize_calls
from qdash.workflow.service._internal import mux_execution, one_qubit_stage_runner
from qdash.workflow.service._internal.call_runner import run_batch_calls
from qdash.workflow.service._internal.mux_execution import (
    execute_mux_chunk_with_session,
    execute_mux_qubits_with_session,
)
from qdash.workflow.service._internal.one_qubit_stage_runner import (
    OneQubitStageRunner,
    chunk_mux_groups,
)
from qdash.workflow.service._internal.strategy import OneQubitConfig, validate_mux_chunk_size
from qdash.workflow.service.steps.bringup import BringUp

if TYPE_CHECKING:
    from qdash.workflow.service._internal.runtime import ExecutionRuntime
    from qdash.workflow.service._internal.settings import WorkerSpec
    from qdash.workflow.service._internal.types import TargetCallSummaryDict

RESO = "CheckResonatorSpectroscopy"
MAPPING = "CheckResonatorQubitMapping"
QSPEC = "CheckQubitSpectroscopy"
CHEVRON = "CheckAdaptiveChevron"
MUX0 = ["0", "1", "2", "3"]
MUX1 = ["4", "5", "6", "7"]
MUX2 = ["8", "9", "10", "11"]


class FakeLogger:
    def __getattr__(self, _name: str) -> Any:
        return lambda *_args, **_kwargs: None


@dataclass
class Distributed:
    task_id: str
    failed: bool
    error: str = ""


class FakeSession:
    """Session double that fans a MUX-level result out the way the engine does."""

    backend_name = "qubex"

    def __init__(
        self,
        *,
        fail_on: set[tuple[str, str]] | None = None,
        batch_status: dict[str, str] | None = None,
        task_parameters: dict[str, Any] | None = None,
    ) -> None:
        self.fail_on = fail_on or set()
        self.batch_status = batch_status or {}
        self.task_parameters = task_parameters or {}
        self.mux_mapping = MuxMapping.legacy()
        self.events: list[tuple[str, str, Any]] = []
        self.distributed: dict[tuple[str, str], Distributed] = {}
        self.fanouts: list[dict[str, list[str]] | None] = []

    def _distribute(
        self,
        task_name: str,
        rep: str,
        call_id: str,
        failed: bool,
        members: list[str] | None = None,
    ) -> None:
        if task_name not in {RESO, MAPPING}:
            return
        mux_id = self.mux_mapping.mux_of(rep)
        for member in self.mux_mapping.qids_of(mux_id):
            if member != rep and (members is None or member in members):
                self.distributed[(task_name, member)] = Distributed(
                    f"{call_id}-{member}", failed, "member rejected" if failed else ""
                )

    def execute_task(
        self, task_name: str, qid: str, *, parameters: Any = None, invocation: Any = None
    ) -> dict[str, Any]:
        self.events.append(("task", task_name, qid))
        if (task_name, qid) in self.fail_on:
            raise ValueError(f"{task_name} failed on {qid}")
        self._distribute(task_name, qid, invocation.call_id, failed=False)
        return {"task_id": f"{invocation.call_id}-{qid}", "value": 1.0}

    def execute_task_batch(
        self,
        task_name: str,
        qids: list[str],
        *,
        parameters: Any = None,
        invocation: Any = None,
        mux_fanout: dict[str, list[str]] | None = None,
    ) -> dict[str, dict[str, Any]]:
        # Like the engine, a batch fans out only to the members ``mux_fanout`` lists.
        self.events.append(("batch", task_name, list(qids)))
        self.fanouts.append(mux_fanout)
        results: dict[str, dict[str, Any]] = {}
        for qid in qids:
            status = self.batch_status.get(qid, "success")
            result: dict[str, Any] = {"task_id": f"{invocation.call_id}-{qid}", "status": status}
            if status == "success":
                result["value"] = 1.0
                if mux_fanout is not None and qid in mux_fanout:
                    self._distribute(
                        task_name, qid, invocation.call_id, failed=False, members=mux_fanout[qid]
                    )
            else:
                result["error"] = f"{task_name} failed"
            results[qid] = result
        return results

    def distributed_task_run(
        self, task_name: str, qid: str, _invocation: Any = None
    ) -> Distributed | None:
        return self.distributed.get((task_name, qid))


@pytest.fixture(autouse=True)
def _batch_capability(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resonator spectroscopy batches; the mapping task does not (as in qdash-qubex)."""
    monkeypatch.setattr(
        mux_execution,
        "batch_capable_tasks",
        lambda _backend: {RESO: True, MAPPING: False, QSPEC: True, CHEVRON: True},
    )


def _plan(*calls: TaskCall, continue_on_failure: bool = False) -> StepCalls:
    return StepCalls(
        step_id="bringup", calls=normalize_calls(calls), continue_on_failure=continue_on_failure
    )


def _chunk(session: FakeSession, groups: list[list[str]], plan: StepCalls) -> dict[str, Any]:
    return execute_mux_chunk_with_session(
        cast("ExecutionRuntime", session), groups, plan, FakeLogger()
    )


def _statuses(result: TargetCallSummaryDict) -> list[tuple[str, str]]:
    return [(call["call_id"], call["status"]) for call in result["calls"]]


def test_mux_task_with_batch_run_runs_once_over_the_chunk_representatives() -> None:
    session = FakeSession()
    plan = _plan(TaskCall(name=RESO), TaskCall(name=QSPEC))

    result = _chunk(session, [MUX0, MUX1], plan)

    assert session.events == [
        ("batch", RESO, ["0", "4"]),
        *(("task", QSPEC, qid) for qid in MUX0),
        *(("task", QSPEC, qid) for qid in MUX1),
    ]
    assert list(result) == MUX0 + MUX1
    assert all(target["status"] == "success" for target in result.values())
    assert result["0"]["calls"][0]["task_id"] == f"{RESO}-0"
    assert result["5"]["calls"][0] == {
        "call_id": RESO,
        "name": RESO,
        "status": "skipped",
        "reason": "not_mux_representative",
    }


def test_chunk_batch_fans_out_only_to_active_members_of_each_group() -> None:
    session = FakeSession(fail_on={(QSPEC, "1")})
    plan = _plan(
        TaskCall(name=QSPEC, call_id="pre"),
        TaskCall(name=RESO),
        TaskCall(name=QSPEC, call_id="post"),
    )

    # Qubit 7 is excluded from the chunk; qubit 1 stops after its failed first call.
    result = _chunk(session, [MUX0, ["4", "5", "6"]], plan)

    assert session.fanouts == [{"0": ["2", "3"], "4": ["5", "6"]}]
    assert set(session.distributed) == {(RESO, qid) for qid in ["2", "3", "5", "6"]}
    assert _statuses(result["1"]) == [("pre", "failed"), (RESO, "skipped"), ("post", "skipped")]
    assert all(result[qid]["status"] == "success" for qid in ["0", "2", "3", "4", "5", "6"])


def test_ordinary_batch_calls_never_request_fanout() -> None:
    """``run_batch_calls`` (simultaneous_spectroscopy) keeps its targets to the batch.

    Regression: qubit 1 fails the first call, so the MUX-level call runs over
    representative 0 alone and must not ask the engine to publish 1, 2 or 3.
    """
    session = FakeSession(batch_status={"1": "failed"})
    plan = _plan(TaskCall(name=QSPEC), TaskCall(name=RESO))

    results = run_batch_calls(cast("ExecutionRuntime", session), ["0", "1"], plan, FakeLogger())

    assert session.events == [("batch", QSPEC, ["0", "1"]), ("batch", RESO, ["0"])]
    assert session.fanouts == [None, None]
    assert session.distributed == {}
    assert _statuses(results["1"]) == [(QSPEC, "failed"), (RESO, "skipped")]


def test_chunk_results_match_per_mux_results_when_nothing_fails() -> None:
    plan = _plan(TaskCall(name=RESO), TaskCall(name=MAPPING), TaskCall(name=QSPEC))
    chunked = _chunk(FakeSession(), [MUX0, MUX1], plan)

    per_mux: dict[str, Any] = {}
    for group in (MUX0, MUX1):
        per_mux.update(
            execute_mux_qubits_with_session(
                cast("ExecutionRuntime", FakeSession()), group, plan, FakeLogger()
            )
        )

    assert chunked == per_mux


def test_failed_representative_stops_its_members_but_not_the_other_mux() -> None:
    session = FakeSession(batch_status={"4": "failed"})
    plan = _plan(TaskCall(name=RESO), TaskCall(name=QSPEC))

    result = _chunk(session, [MUX0, MUX1], plan)

    assert ("task", QSPEC, "0") in session.events
    assert not any(event[2] in MUX1 for event in session.events if event[0] == "task")
    assert _statuses(result["4"]) == [(RESO, "failed"), (QSPEC, "skipped")]
    assert _statuses(result["5"]) == [(RESO, "failed"), (QSPEC, "skipped")]
    assert "MUX representative 4 failed" in result["5"]["calls"][0]["error"]
    assert result["5"]["calls"][1]["reason"] == "stopped_after_failure"
    assert all(result[qid]["status"] == "success" for qid in MUX0)


def test_continue_on_failure_lets_members_run_after_their_representative_failed() -> None:
    session = FakeSession(batch_status={"4": "failed"})
    plan = _plan(TaskCall(name=RESO), TaskCall(name=QSPEC), continue_on_failure=True)

    result = _chunk(session, [MUX0, MUX1], plan)

    assert _statuses(result["5"]) == [(RESO, "skipped"), (QSPEC, "success")]
    assert _statuses(result["4"]) == [(RESO, "failed"), (QSPEC, "success")]


def test_representative_stopped_earlier_leaves_the_later_batch() -> None:
    session = FakeSession(fail_on={(QSPEC, "0")})
    plan = _plan(TaskCall(name=QSPEC, call_id="pre"), TaskCall(name=RESO))

    result = _chunk(session, [MUX0, MUX1, MUX2], plan)

    assert ("batch", RESO, ["4", "8"]) in session.events
    assert _statuses(result["0"]) == [("pre", "failed"), (RESO, "skipped")]
    member = result["1"]["calls"][1]
    assert member["status"] == "failed"
    assert "MUX representative 0 skipped after failure of pre" in member["error"]


def test_single_remaining_representative_fans_out_only_to_active_members() -> None:
    """One representative left still fans out only to the chunk's running members.

    Regression: representative 0 and member 5 fail the first call and qubit 7 is
    excluded from the chunk. The MUX-level call then runs for representative 4
    alone; a single-target run would publish to 5, 6 and 7, so it must stay a
    batch whose fan-out lists only 6.
    """
    session = FakeSession(fail_on={(QSPEC, "0"), (QSPEC, "5")})
    plan = _plan(TaskCall(name=QSPEC, call_id="pre"), TaskCall(name=RESO))

    result = _chunk(session, [MUX0, ["4", "5", "6"]], plan)

    assert [event for event in session.events if event[1] == RESO] == [("batch", RESO, ["4"])]
    assert session.fanouts == [{"4": ["6"]}]
    assert set(session.distributed) == {(RESO, "6")}
    assert _statuses(result["4"]) == [("pre", "success"), (RESO, "success")]
    assert _statuses(result["6"]) == [("pre", "success"), (RESO, "skipped")]
    assert result["6"]["calls"][1]["reason"] == "not_mux_representative"
    assert _statuses(result["5"]) == [("pre", "failed"), (RESO, "skipped")]
    assert result["5"]["calls"][1]["reason"] == "stopped_after_failure"
    # MUX 0's members fail with their stopped representative, as in a per-MUX run.
    assert result["1"]["calls"][1]["status"] == "failed"


def test_no_remaining_representative_runs_no_mux_task() -> None:
    session = FakeSession(fail_on={(QSPEC, "0"), (QSPEC, "4")})
    plan = _plan(TaskCall(name=QSPEC, call_id="pre"), TaskCall(name=RESO))

    result = _chunk(session, [MUX0, MUX1], plan)

    assert not any(event[1] == RESO for event in session.events)
    assert session.fanouts == []
    assert session.distributed == {}
    assert result["5"]["calls"][1]["status"] == "failed"


def test_multiplexed_calls_still_batch_each_mux_separately() -> None:
    session = FakeSession()
    plan = _plan(TaskCall(name=RESO), TaskCall(name=CHEVRON, run={"multiplex_qubits": True}))

    _chunk(session, [MUX0, MUX1], plan)

    assert session.events == [
        ("batch", RESO, ["0", "4"]),
        ("batch", CHEVRON, MUX0),
        ("batch", CHEVRON, MUX1),
    ]


def test_calibration_input_overrides_keep_the_mux_task_per_mux() -> None:
    session = FakeSession(task_parameters={RESO: {"input": {"readout_frequency": {"value": 10.0}}}})
    plan = _plan(TaskCall(name=RESO))

    _chunk(session, [MUX0, MUX1], plan)

    assert [event for event in session.events if event[1] == RESO] == [
        ("task", RESO, "0"),
        ("task", RESO, "4"),
    ]


@pytest.mark.parametrize("groups", [[MUX0], [MUX0, MUX1]])
def test_without_a_batch_mux_task_each_mux_runs_as_before(groups: list[list[str]]) -> None:
    plan = _plan(TaskCall(name=MAPPING), TaskCall(name=QSPEC))
    session = FakeSession()

    result = _chunk(session, groups, plan)

    expected = FakeSession()
    for group in groups:
        execute_mux_qubits_with_session(
            cast("ExecutionRuntime", expected), group, plan, FakeLogger()
        )
    assert session.events == expected.events
    assert list(result) == [qid for group in groups for qid in group]


def test_chunk_keeps_member_order_of_each_group() -> None:
    session = FakeSession()
    plan = _plan(TaskCall(name=RESO))

    result = _chunk(session, [["2", "0", "1"], ["6", "4"]], plan)

    assert list(result) == ["2", "0", "1", "6", "4"]
    assert session.events == [("batch", RESO, ["0", "4"])]


def test_chunk_mux_groups_splits_in_schedule_order() -> None:
    groups = [MUX0, MUX1, MUX2, ["12"]]

    assert chunk_mux_groups(groups, 1) == [[g] for g in groups]
    assert chunk_mux_groups(groups, 3) == [[MUX0, MUX1, MUX2], [["12"]]]
    assert chunk_mux_groups(groups, 9) == [groups]
    assert chunk_mux_groups([], 2) == []
    with pytest.raises(ValueError, match="chunk_size"):
        chunk_mux_groups(groups, 0)


def test_stage_runner_chunks_each_stage_when_requested(monkeypatch: pytest.MonkeyPatch) -> None:
    from qdash.workflow.engine.scheduler.one_qubit_types import (
        OneQubitScheduleResult,
        OneQubitStageInfo,
    )

    chunk_calls: list[list[list[list[str]]]] = []
    mux_calls: list[list[list[str]]] = []

    def fake_chunks(*, mux_chunks: Any, plan: Any, worker: Any) -> dict[str, Any]:
        chunk_calls.append(mux_chunks)
        return {qid: {} for chunk in mux_chunks for group in chunk for qid in group}

    def fake_muxes(*, mux_groups: Any, plan: Any, worker: Any) -> dict[str, Any]:
        mux_calls.append(mux_groups)
        return {qid: {} for group in mux_groups for qid in group}

    monkeypatch.setattr(one_qubit_stage_runner, "run_mux_chunks_parallel", fake_chunks)
    monkeypatch.setattr(one_qubit_stage_runner, "run_mux_calibrations_parallel", fake_muxes)
    schedule = OneQubitScheduleResult(
        stages=[
            OneQubitStageInfo(
                box_type="A",
                qids=MUX0 + MUX1 + MUX2,
                parallel_groups=[MUX0, MUX1, MUX2],
                mux_ids={0, 1, 2},
            ),
            OneQubitStageInfo(
                box_type="B", qids=["12", "13"], parallel_groups=[["12", "13"]], mux_ids={3}
            ),
        ],
        metadata={},
        mux_box_map={},
        qid_to_mux={},
    )
    runner = OneQubitStageRunner(cast("ExecutionRuntime", object()))
    worker = cast("WorkerSpec", object())

    results = runner.execute_parallel_by_mux_schedule(
        schedule, plan=_plan(TaskCall(name=RESO)), worker=worker, mux_chunk_size=2
    )

    assert chunk_calls == [[[MUX0, MUX1], [MUX2]], [[["12", "13"]]]]
    assert mux_calls == []
    assert set(results) == {"Box_A", "Box_B"}

    runner.execute_parallel_by_mux_schedule(
        schedule, plan=_plan(TaskCall(name=RESO)), worker=worker
    )
    assert mux_calls == [[MUX0, MUX1, MUX2], [["12", "13"]]]


@pytest.mark.parametrize("value", [0, -1, True, 1.5, "3"])
def test_mux_chunk_size_must_be_a_positive_integer(value: Any) -> None:
    with pytest.raises(ValueError, match="mux_chunk_size"):
        validate_mux_chunk_size(value)
    with pytest.raises(ValueError, match="mux_chunk_size"):
        BringUp(mux_chunk_size=value)
    with pytest.raises(ValueError, match="mux_chunk_size"):
        OneQubitConfig(mux_ids=[0], exclude_qids=[], plan=_plan(), mux_chunk_size=value)


def test_bringup_defaults_to_one_mux_per_process() -> None:
    assert BringUp().mux_chunk_size == 1
    assert OneQubitConfig(mux_ids=[0], exclude_qids=[], plan=_plan()).mux_chunk_size == 1
    assert BringUp(mux_chunk_size=16).mux_chunk_size == 16


def test_bringup_passes_mux_chunk_size_to_the_strategy(monkeypatch: pytest.MonkeyPatch) -> None:
    from qdash.workflow.service._internal import strategy
    from qdash.workflow.service.steps import bringup
    from qdash.workflow.service.steps.pipeline import StepContext
    from qdash.workflow.service.targets import MuxTargets

    configs: list[OneQubitConfig] = []

    class RecordingStrategy:
        def execute(self, _session: Any, config: OneQubitConfig) -> dict[str, Any]:
            configs.append(config)
            return {}

    monkeypatch.setattr(strategy, "get_one_qubit_strategy", lambda _mode: RecordingStrategy())
    monkeypatch.setattr(bringup, "get_run_logger", FakeLogger)
    step = BringUp(tasks=[TaskCall(name=RESO)], mux_chunk_size=4)
    monkeypatch.setattr(step, "step_calls", lambda _session: _plan(TaskCall(name=RESO)))

    step.execute(cast("ExecutionRuntime", object()), MuxTargets(mux_ids=[0, 1]), StepContext())

    assert [config.mux_chunk_size for config in configs] == [4]
