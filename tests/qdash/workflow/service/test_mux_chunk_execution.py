"""``parallel_batch`` chunk execution: several MUXes in one worker session."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.task_call import StepCalls, TaskCall, normalize_calls
from qdash.workflow.execution.barriers import (
    mux_execution,
    parallel_tasks,
)
from qdash.workflow.execution.barriers import one_qubit_strategy as one_qubit_stage_runner
from qdash.workflow.execution.barriers.call_runner import run_batch_calls
from qdash.workflow.execution.barriers.mux_execution import (
    check_parallel_batch_plan,
    execute_mux_chunk_with_session,
    execute_mux_qubits_with_session,
)
from qdash.workflow.execution.barriers.one_qubit_strategy import OneQubitConfig, OneQubitStageRunner
from qdash.workflow.execution.task.errors import aborts_batch_retry
from qdash.workflow.execution.task.types import TaskExecutionError
from qdash.workflow.service.barriers.bringup import BringUp

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.workflow.execution.call_types import TargetCallSummaryDict
    from qdash.workflow.execution.settings import WorkerSpec
    from qdash.workflow.service.runtime import CalibrationRuntime

RESO = "CheckResonatorSpectroscopy"
MAPPING = "CheckResonatorQubitMapping"
QSPEC = "CheckQubitSpectroscopy"
CHEVRON = "CheckAdaptiveChevron"
# CheckRabi supports batch_run in the Qubex plugin; the fixture below deliberately
# marks it unavailable so it stands in for a qubit-level task on the per-qubit path.
RABI = "CheckRabi"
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
        broken_batch_qids: set[str] | None = None,
        batch_error: Callable[[list[str]], Exception] | None = None,
    ) -> None:
        self.fail_on = fail_on or set()
        self.batch_status = batch_status or {}
        # A batch containing one of these qids raises, as a dropped hardware unit would.
        self.broken_batch_qids = broken_batch_qids or set()
        self.batch_error = batch_error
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
        if broken := sorted(self.broken_batch_qids & set(qids)):
            if self.batch_error is not None:
                raise self.batch_error(list(qids))
            raise TimeoutError(f"readout unit of {broken} timed out")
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
    """Batch capability per task.

    The mapping task and CheckRabi are deliberately marked unavailable so they stand in
    for tasks without batch_run, whatever the Qubex plugin implements.
    """
    monkeypatch.setattr(
        mux_execution,
        "batch_capable_tasks",
        lambda _backend: {RESO: True, MAPPING: False, QSPEC: True, CHEVRON: True, RABI: False},
    )


def _plan(
    *calls: TaskCall, continue_on_failure: bool = False, step_id: str = "bringup"
) -> StepCalls:
    return StepCalls(
        step_id=step_id, calls=normalize_calls(calls), continue_on_failure=continue_on_failure
    )


def _chunk(session: FakeSession, groups: list[list[str]], plan: StepCalls) -> dict[str, Any]:
    return execute_mux_chunk_with_session(
        cast("CalibrationRuntime", session), groups, plan, FakeLogger()
    )


def _statuses(result: TargetCallSummaryDict) -> list[tuple[str, str]]:
    return [(call["call_id"], call["status"]) for call in result["calls"]]


def test_mux_task_with_batch_run_runs_once_over_the_chunk_representatives() -> None:
    session = FakeSession()
    plan = _plan(TaskCall(name=RESO), TaskCall(name=RABI))

    result = _chunk(session, [MUX0, MUX1], plan)

    assert session.events == [
        ("batch", RESO, ["0", "4"]),
        *(("task", RABI, qid) for qid in MUX0),
        *(("task", RABI, qid) for qid in MUX1),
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
    session = FakeSession(fail_on={(RABI, "1")})
    plan = _plan(
        TaskCall(name=RABI, call_id="pre"),
        TaskCall(name=RESO),
        TaskCall(name=RABI, call_id="post"),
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

    results = run_batch_calls(cast("CalibrationRuntime", session), ["0", "1"], plan, FakeLogger())

    assert session.events == [("batch", QSPEC, ["0", "1"]), ("batch", RESO, ["0"])]
    assert session.fanouts == [None, None]
    assert session.distributed == {}
    assert _statuses(results["1"]) == [(QSPEC, "failed"), (RESO, "skipped")]


def test_chunk_results_match_per_mux_results_when_nothing_fails() -> None:
    plan = _plan(TaskCall(name=RESO), TaskCall(name=MAPPING), TaskCall(name=RABI))
    chunked = _chunk(FakeSession(), [MUX0, MUX1], plan)

    per_mux: dict[str, Any] = {}
    for group in (MUX0, MUX1):
        per_mux.update(
            execute_mux_qubits_with_session(
                cast("CalibrationRuntime", FakeSession()), group, plan, FakeLogger()
            )
        )

    assert chunked == per_mux


def test_failed_representative_stops_its_members_but_not_the_other_mux() -> None:
    session = FakeSession(batch_status={"4": "failed"})
    plan = _plan(TaskCall(name=RESO), TaskCall(name=RABI))

    result = _chunk(session, [MUX0, MUX1], plan)

    assert ("task", RABI, "0") in session.events
    assert not any(event[2] in MUX1 for event in session.events if event[0] == "task")
    assert _statuses(result["4"]) == [(RESO, "failed"), (RABI, "skipped")]
    assert _statuses(result["5"]) == [(RESO, "failed"), (RABI, "skipped")]
    assert "MUX representative 4 failed" in result["5"]["calls"][0]["error"]
    assert result["5"]["calls"][1]["reason"] == "stopped_after_failure"
    assert all(result[qid]["status"] == "success" for qid in MUX0)


def test_continue_on_failure_lets_members_run_after_their_representative_failed() -> None:
    session = FakeSession(batch_status={"4": "failed"})
    plan = _plan(TaskCall(name=RESO), TaskCall(name=RABI), continue_on_failure=True)

    result = _chunk(session, [MUX0, MUX1], plan)

    assert _statuses(result["5"]) == [(RESO, "skipped"), (RABI, "success")]
    assert _statuses(result["4"]) == [(RESO, "failed"), (RABI, "success")]


def test_representative_stopped_earlier_leaves_the_later_batch() -> None:
    session = FakeSession(fail_on={(RABI, "0")})
    plan = _plan(TaskCall(name=RABI, call_id="pre"), TaskCall(name=RESO))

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
    session = FakeSession(fail_on={(RABI, "0"), (RABI, "5")})
    plan = _plan(TaskCall(name=RABI, call_id="pre"), TaskCall(name=RESO))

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
    session = FakeSession(fail_on={(RABI, "0"), (RABI, "4")})
    plan = _plan(TaskCall(name=RABI, call_id="pre"), TaskCall(name=RESO))

    result = _chunk(session, [MUX0, MUX1], plan)

    assert not any(event[1] == RESO for event in session.events)
    assert session.fanouts == []
    assert session.distributed == {}
    assert result["5"]["calls"][1]["status"] == "failed"


def test_multiplexed_calls_without_batch_run_still_batch_each_mux_separately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        mux_execution, "batch_capable_tasks", lambda _backend: {RESO: True, CHEVRON: False}
    )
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
    plan = _plan(TaskCall(name=MAPPING), TaskCall(name=RABI))
    session = FakeSession()

    result = _chunk(session, groups, plan)

    expected = FakeSession()
    for group in groups:
        execute_mux_qubits_with_session(
            cast("CalibrationRuntime", expected), group, plan, FakeLogger()
        )
    assert session.events == expected.events
    assert list(result) == [qid for group in groups for qid in group]


def test_chunk_keeps_member_order_of_each_group() -> None:
    session = FakeSession()
    plan = _plan(TaskCall(name=RESO))

    result = _chunk(session, [["2", "0", "1"], ["6", "4"]], plan)

    assert list(result) == ["2", "0", "1", "6", "4"]
    assert session.events == [("batch", RESO, ["0", "4"])]


def test_a_single_mux_chunk_still_runs_the_mux_task_as_a_batch() -> None:
    session = FakeSession()
    plan = _plan(TaskCall(name=RESO))

    result = _chunk(session, [["4", "5", "6"]], plan)

    assert session.events == [("batch", RESO, ["4"])]
    assert session.fanouts == [{"4": ["5", "6"]}]
    assert all(target["status"] == "success" for target in result.values())


def test_a_raising_batch_retries_each_mux_and_fails_only_the_broken_one() -> None:
    """One broken MUX in a 3-MUX batch must not fail the two healthy MUXes."""
    session = FakeSession(broken_batch_qids={"4"})
    plan = _plan(TaskCall(name=RESO))

    # Qubit 11 is excluded from the chunk, so MUX 2 fans out to 9 and 10 only.
    result = _chunk(session, [MUX0, MUX1, ["8", "9", "10"]], plan)

    assert session.events == [
        ("batch", RESO, ["0", "4", "8"]),
        ("batch", RESO, ["0"]),
        ("batch", RESO, ["4"]),
        ("batch", RESO, ["8"]),
    ]
    assert session.fanouts == [
        {"0": ["1", "2", "3"], "4": ["5", "6", "7"], "8": ["9", "10"]},
        {"0": ["1", "2", "3"]},
        {"4": ["5", "6", "7"]},
        {"8": ["9", "10"]},
    ]
    assert set(session.distributed) == {(RESO, qid) for qid in ["1", "2", "3", "9", "10"]}
    assert all(result[qid]["status"] == "success" for qid in [*MUX0, "8", "9", "10"])
    assert all(result[qid]["status"] == "failed" for qid in MUX1)
    assert "timed out" in result["4"]["calls"][0]["error"]
    assert "MUX representative 4 failed" in result["5"]["calls"][0]["error"]


def test_a_raising_batch_keeps_stopped_members_out_of_the_retry() -> None:
    session = FakeSession(fail_on={(RABI, "1")}, broken_batch_qids={"4"})
    plan = _plan(TaskCall(name=RABI, call_id="pre"), TaskCall(name=RESO))

    result = _chunk(session, [MUX0, MUX1], plan)

    assert session.fanouts == [
        {"0": ["2", "3"], "4": ["5", "6", "7"]},
        {"0": ["2", "3"]},
        {"4": ["5", "6", "7"]},
    ]
    assert (RESO, "1") not in session.distributed
    assert _statuses(result["1"]) == [("pre", "failed"), (RESO, "skipped")]
    assert result["0"]["status"] == "success"


def _wrapped_port_restore_error(broken: list[str]) -> Exception:
    """A QuEL-3 port restore failure as the engine raises it: inside ``TaskExecutionError``."""
    from qdash_qubex.tasks._runtime.quel3_workarounds import Quel3PortRestoreError

    wrapped = TaskExecutionError(f"Task {RESO} batch failed: restoring the readout port failed")
    wrapped.__cause__ = Quel3PortRestoreError(f"restoring the readout port of {broken} failed")
    return wrapped


def test_a_batch_error_that_leaves_hardware_unknown_is_raised_not_retried() -> None:
    session = FakeSession(broken_batch_qids={"4"}, batch_error=_wrapped_port_restore_error)

    with pytest.raises(TaskExecutionError, match="restoring the readout port") as caught:
        _chunk(session, [MUX0, MUX1], _plan(TaskCall(name=RESO)))

    assert session.events == [("batch", RESO, ["0", "4"])]
    assert session.distributed == {}
    assert type(caught.value.__cause__).__name__ == "Quel3PortRestoreError"


def test_a_fatal_error_during_the_retry_stops_the_remaining_muxes() -> None:
    """``[0, 4]`` times out, the ``[0]`` retry leaves its port unknown: ``[4]`` never runs."""

    def timeout_then_fatal(qids: list[str]) -> Exception:
        if len(qids) > 1:
            return TimeoutError(f"readout unit of {qids} timed out")
        return _wrapped_port_restore_error(qids)

    session = FakeSession(broken_batch_qids={"0"}, batch_error=timeout_then_fatal)

    with pytest.raises(TaskExecutionError, match="restoring the readout port"):
        _chunk(session, [MUX0, MUX1], _plan(TaskCall(name=RESO), TaskCall(name=RABI)))

    assert session.events == [("batch", RESO, ["0", "4"]), ("batch", RESO, ["0"])]
    assert session.distributed == {}


def test_a_fatal_error_of_a_single_representative_batch_propagates() -> None:
    session = FakeSession(broken_batch_qids={"0"}, batch_error=_wrapped_port_restore_error)

    with pytest.raises(TaskExecutionError, match="restoring the readout port") as caught:
        _chunk(session, [MUX0], _plan(TaskCall(name=RESO), TaskCall(name=RABI)))

    assert session.events == [("batch", RESO, ["0"])]
    assert type(caught.value.__cause__).__name__ == "Quel3PortRestoreError"


def test_abort_batch_retry_is_found_anywhere_in_the_exception_chain() -> None:
    class Fatal(RuntimeError):
        abort_batch_retry = True

    caused = RuntimeError("wrapped")
    caused.__cause__ = Fatal("port state unknown")
    during = RuntimeError("raised while handling")
    during.__context__ = caused
    looped = RuntimeError("cycle")
    looped.__context__ = looped
    not_true = RuntimeError("flag must be exactly True")
    not_true.abort_batch_retry = "yes"  # ty: ignore[missing-attribute]

    assert aborts_batch_retry(Fatal())
    assert aborts_batch_retry(caused)
    assert aborts_batch_retry(during)
    assert not aborts_batch_retry(TimeoutError("unit timed out"))
    assert not aborts_batch_retry(looped)
    assert not aborts_batch_retry(not_true)


def test_a_single_representative_batch_that_raises_is_not_retried() -> None:
    session = FakeSession(broken_batch_qids={"4"})

    result = _chunk(session, [MUX1], _plan(TaskCall(name=RESO)))

    assert session.events == [("batch", RESO, ["4"])]
    assert all(result[qid]["status"] == "failed" for qid in MUX1)


def test_cancellation_is_never_rescued(monkeypatch: pytest.MonkeyPatch) -> None:
    from qdash.workflow.execution.barriers import mux_calls

    session = FakeSession(broken_batch_qids={"4"})
    monkeypatch.setattr(mux_calls, "is_run_ending", lambda _exc: True)

    with pytest.raises(TimeoutError):
        _chunk(session, [MUX0, MUX1], _plan(TaskCall(name=RESO)))
    assert len(session.events) == 1


class _Future:
    def __init__(self, result: Any = None, error: BaseException | None = None) -> None:
        self._result = result
        self._error = error

    def result(self) -> Any:
        if self._error is not None:
            raise self._error
        return self._result


def test_a_chunk_whose_process_fails_fails_only_its_own_qubits() -> None:
    plan = _plan(TaskCall(name=RESO), TaskCall(name=QSPEC))
    healthy = {qid: {"status": "success", "calls": []} for qid in MUX0}

    good = parallel_tasks._chunk_result(FakeLogger(), [MUX0], _Future(healthy), plan)
    bad = parallel_tasks._chunk_result(
        FakeLogger(), [MUX1, MUX2], _Future(error=RuntimeError("worker died")), plan
    )

    assert good == healthy
    assert list(bad) == MUX1 + MUX2
    for target in bad.values():
        assert target["status"] == "failed"
        assert [(call["call_id"], call["status"]) for call in target["calls"]] == [
            (RESO, "failed"),
            (QSPEC, "failed"),
        ]
        assert "worker died" in target["error"]


def test_a_chunk_cancellation_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(parallel_tasks, "is_run_ending", lambda _exc: True)

    with pytest.raises(RuntimeError, match="cancelled"):
        parallel_tasks._chunk_result(
            FakeLogger(), [MUX0], _Future(error=RuntimeError("cancelled")), _plan()
        )


def test_parallel_batch_preflight_accepts_mux_and_qubit_level_batch_tasks() -> None:
    session = cast("CalibrationRuntime", FakeSession())
    check_parallel_batch_plan(
        session, _plan(TaskCall(name=RESO), TaskCall(name=QSPEC), TaskCall(name=CHEVRON))
    )

    with pytest.raises(ValueError, match="parallel_batch cannot run this step") as caught:
        check_parallel_batch_plan(
            session,
            _plan(
                TaskCall(name=RESO),
                TaskCall(name=MAPPING),
                TaskCall(name=QSPEC),
                TaskCall(name=RABI),
            ),
        )
    message = str(caught.value)
    assert f"bringup.{MAPPING} ({MAPPING}): task does not support batch execution" in message
    assert f"bringup.{RABI} ({RABI}): task does not support batch execution" in message
    assert f"({QSPEC})" not in message
    assert f"({RESO})" not in message


def test_parallel_batch_preflight_rejects_qubit_level_input_overrides() -> None:
    session = FakeSession(task_parameters={QSPEC: {"input": {"qubit_frequency": {"value": 5.0}}}})

    with pytest.raises(ValueError, match=rf"{QSPEC} \({QSPEC}\).*calibration input overrides"):
        check_parallel_batch_plan(cast("CalibrationRuntime", session), _plan(TaskCall(name=QSPEC)))


def test_parallel_batch_preflight_rejects_input_overrides() -> None:
    session = FakeSession(task_parameters={RESO: {"input": {"readout_frequency": {"value": 10.0}}}})

    with pytest.raises(ValueError, match="calibration input overrides"):
        check_parallel_batch_plan(cast("CalibrationRuntime", session), _plan(TaskCall(name=RESO)))


def test_parallel_batch_stage_runner_runs_each_stage_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qdash.workflow.execution.barriers.one_qubit_layout.types import (
        ParallelBatchChunk,
        ParallelBatchScheduleResult,
        ParallelBatchStage,
    )

    chunk_calls: list[list[list[list[str]]]] = []
    openers: list[Any] = []
    opener = object()

    def fake_chunks(
        *, mux_chunks: Any, plan: Any, worker: Any, open_session: Any
    ) -> dict[str, Any]:
        openers.append(open_session)
        chunk_calls.append(mux_chunks)
        return {qid: {} for chunk in mux_chunks for group in chunk for qid in group}

    monkeypatch.setattr(one_qubit_stage_runner, "run_mux_chunks_parallel", fake_chunks)
    monkeypatch.setattr(one_qubit_stage_runner, "get_run_logger", FakeLogger)
    schedule = ParallelBatchScheduleResult(
        stages=[
            ParallelBatchStage(
                box_type="MIXED",
                chunks=[
                    ParallelBatchChunk(mux_ids=[0, 1], boxes=["b0"], parallel_groups=[MUX0, MUX1]),
                    ParallelBatchChunk(mux_ids=[2], boxes=["b1"], parallel_groups=[MUX2]),
                ],
            ),
            ParallelBatchStage(
                box_type="B",
                chunks=[ParallelBatchChunk(mux_ids=[3], boxes=["b0"], parallel_groups=[["12"]])],
            ),
        ],
        max_workers=2,
        metadata={},
        qid_to_mux={},
    )

    results = OneQubitStageRunner(
        cast("CalibrationRuntime", SimpleNamespace(worker_session_opener=opener))
    ).execute_parallel_batch_schedule(
        schedule, plan=_plan(TaskCall(name=RESO)), worker=cast("WorkerSpec", object())
    )

    assert chunk_calls == [[[MUX0, MUX1], [MUX2]], [[["12"]]]]
    assert openers == [opener, opener]
    assert set(results) == {"Box_MIXED", "Box_B"}


@pytest.mark.parametrize("value", [0, -1, True, 1.5, "3"])
def test_max_parallel_workers_must_be_a_positive_integer(value: Any) -> None:
    with pytest.raises(ValueError, match="max_parallel_workers"):
        BringUp(execution_mode="parallel_batch", max_parallel_workers=value)
    with pytest.raises(ValueError, match="max_parallel_workers"):
        OneQubitConfig(mux_ids=[0], exclude_qids=[], plan=_plan(), max_parallel_workers=value)


def test_max_parallel_workers_applies_only_to_parallel_batch() -> None:
    assert BringUp().max_parallel_workers is None
    assert BringUp(execution_mode="parallel_batch").max_parallel_workers is None
    assert (
        BringUp(execution_mode="parallel_batch", max_parallel_workers=3).max_parallel_workers == 3
    )
    with pytest.raises(ValueError, match="only to execution_mode 'parallel_batch'"):
        BringUp(max_parallel_workers=3)


def test_bringup_passes_max_parallel_workers_to_the_strategy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qdash.datamodel.calibration_spec import CalibrationSpecTargets
    from qdash.workflow.execution.barriers import one_qubit_strategy
    from qdash.workflow.service.barriers import StepContext, bringup

    configs: list[OneQubitConfig] = []
    modes: list[str] = []

    class RecordingStrategy:
        def execute(self, _session: Any, config: OneQubitConfig) -> dict[str, Any]:
            configs.append(config)
            return {}

    def get_strategy(mode: str) -> RecordingStrategy:
        modes.append(mode)
        return RecordingStrategy()

    monkeypatch.setattr(one_qubit_strategy, "get_one_qubit_strategy", get_strategy)
    monkeypatch.setattr(bringup, "get_run_logger", FakeLogger)
    step = BringUp(
        tasks=[TaskCall(name=RESO)], execution_mode="parallel_batch", max_parallel_workers=4
    )
    monkeypatch.setattr(step, "step_calls", lambda _session: _plan(TaskCall(name=RESO)))

    step.execute(
        cast("CalibrationRuntime", object()), CalibrationSpecTargets(mux_ids=[0, 1]), StepContext()
    )

    assert modes == ["parallel_batch"]
    assert [config.max_parallel_workers for config in configs] == [4]


def test_bringup_parallel_batch_needs_mux_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    from qdash.datamodel.calibration_spec import CalibrationSpecTargets
    from qdash.workflow.service.barriers import StepContext, bringup

    monkeypatch.setattr(bringup, "get_run_logger", FakeLogger)
    step = BringUp(tasks=[TaskCall(name=RESO)], execution_mode="parallel_batch")
    monkeypatch.setattr(step, "step_calls", lambda _session: _plan(TaskCall(name=RESO)))

    with pytest.raises(ValueError, match="parallel_batch needs MUX targets"):
        step.execute(
            cast("CalibrationRuntime", object()), CalibrationSpecTargets(qids=["0"]), StepContext()
        )


def test_bringup_preflight_rejects_a_parallel_batch_plan_before_hardware(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = cast("CalibrationRuntime", FakeSession())
    ok = BringUp(tasks=[TaskCall(name=RESO)], execution_mode="parallel_batch")
    bad = BringUp(
        tasks=[TaskCall(name=RESO), TaskCall(name=MAPPING)], execution_mode="parallel_batch"
    )
    by_mux = BringUp(tasks=[TaskCall(name=RESO), TaskCall(name=MAPPING)])
    for step in (ok, bad, by_mux):
        monkeypatch.setattr(step, "step_calls", lambda _session, step=step: _plan(*step.tasks))

    ok.preflight(session)
    by_mux.preflight(session)
    with pytest.raises(ValueError, match="does not support batch execution"):
        bad.preflight(session)


def test_qubit_level_batch_call_runs_once_over_every_mux_without_fanout() -> None:
    session = FakeSession()
    plan = _plan(TaskCall(name=RESO), TaskCall(name=QSPEC))

    result = _chunk(session, [MUX0, MUX1], plan)

    assert session.events == [("batch", RESO, ["0", "4"]), ("batch", QSPEC, MUX0 + MUX1)]
    assert session.fanouts == [{"0": ["1", "2", "3"], "4": ["5", "6", "7"]}, None]
    assert all(target["status"] == "success" for target in result.values())
    assert result["5"]["calls"][1]["task_id"] == f"{QSPEC}-5"


def test_qubit_level_batch_leaves_out_only_qubits_stopped_by_an_earlier_call() -> None:
    session = FakeSession(fail_on={(RABI, "1")})
    plan = _plan(
        TaskCall(name=RABI, call_id="pre"),
        TaskCall(name=QSPEC),
        TaskCall(name=RABI, call_id="post"),
    )

    result = _chunk(session, [MUX0, MUX1], plan)

    assert ("batch", QSPEC, ["0", "2", "3", *MUX1]) in session.events
    assert _statuses(result["1"]) == [("pre", "failed"), (QSPEC, "skipped"), ("post", "skipped")]
    assert all(result[qid]["status"] == "success" for qid in ["0", "2", "3", *MUX1])


def test_a_qubit_failing_the_qubit_level_batch_stops_only_itself() -> None:
    session = FakeSession(batch_status={"5": "failed"})
    plan = _plan(TaskCall(name=QSPEC), TaskCall(name=RABI))

    result = _chunk(session, [MUX0, MUX1], plan)

    assert _statuses(result["5"]) == [(QSPEC, "failed"), (RABI, "skipped")]
    assert _statuses(result["4"]) == [(QSPEC, "success"), (RABI, "success")]
    assert ("task", RABI, "5") not in session.events


def test_a_raising_qubit_level_batch_retries_each_mux_and_fails_only_the_broken_one() -> None:
    session = FakeSession(fail_on={(RABI, "2")}, broken_batch_qids={"5"})
    plan = _plan(TaskCall(name=RABI), TaskCall(name=QSPEC))

    result = _chunk(session, [MUX0, MUX1, MUX2], plan)

    batches = [event for event in session.events if event[0] == "batch"]
    assert batches == [
        ("batch", QSPEC, ["0", "1", "3", *MUX1, *MUX2]),
        ("batch", QSPEC, ["0", "1", "3"]),
        ("batch", QSPEC, MUX1),
        ("batch", QSPEC, MUX2),
    ]
    assert session.fanouts == [None, None, None, None]
    assert all(result[qid]["status"] == "success" for qid in ["0", "1", "3", *MUX2])
    assert all(result[qid]["status"] == "failed" for qid in MUX1)
    assert "timed out" in result["4"]["calls"][1]["error"]


@pytest.mark.parametrize("during_retry", [False, True])
def test_a_hardware_unknown_error_in_a_qubit_level_batch_is_raised_not_retried(
    during_retry: bool,
) -> None:
    def error(qids: list[str]) -> Exception:
        if during_retry and len(qids) > 4:
            return TimeoutError(f"readout unit of {qids} timed out")
        return _wrapped_port_restore_error(qids)

    session = FakeSession(broken_batch_qids={"0"}, batch_error=error)
    plan = _plan(TaskCall(name=QSPEC), TaskCall(name=RABI))

    with pytest.raises(TaskExecutionError, match="restoring the readout port"):
        _chunk(session, [MUX0, MUX1], plan)

    expected = [("batch", QSPEC, MUX0 + MUX1)]
    if during_retry:
        expected.append(("batch", QSPEC, MUX0))
    # MUX 1 is never retried and the later call never runs.
    assert session.events == expected


def test_a_single_mux_qubit_level_batch_is_one_batch_without_retry() -> None:
    session = FakeSession(broken_batch_qids={"1"})
    plan = _plan(TaskCall(name=QSPEC))

    result = _chunk(session, [MUX0], plan)

    assert session.events == [("batch", QSPEC, MUX0)]
    assert all(result[qid]["status"] == "failed" for qid in MUX0)


def test_a_chunk_of_slot_zero_qubits_still_runs_mux_level_calls_with_fanout() -> None:
    """Every qubit runs the MUX-level call, so it must not be mistaken for qubit-level."""
    session = FakeSession()
    plan = _plan(TaskCall(name=RESO), TaskCall(name=QSPEC))

    _chunk(session, [["0"], ["4"]], plan)

    assert session.events == [("batch", RESO, ["0", "4"]), ("batch", QSPEC, ["0", "4"])]
    assert session.fanouts == [{"0": [], "4": []}, None]


class CancelledRun(Exception):
    """Stands in for ``prefect.exceptions.CancelledRun``; cancellation is matched by name."""


def _cleanup_failed_during_cancellation(qids: list[str]) -> Exception:
    """Cleanup that failed inside ``except CancelledRun:``: only ``__context__`` links them."""
    cleanup = RuntimeError("cleanup")
    cleanup.__context__ = CancelledRun(f"the run was cancelled while measuring {qids}")
    return cleanup


def test_a_cleanup_error_raised_while_cancelling_is_never_retried() -> None:
    session = FakeSession(broken_batch_qids={"4"}, batch_error=_cleanup_failed_during_cancellation)

    with pytest.raises(RuntimeError, match="cleanup") as caught:
        _chunk(session, [MUX0, MUX1], _plan(TaskCall(name=RESO)))

    assert session.events == [("batch", RESO, ["0", "4"])]
    assert type(caught.value.__context__).__name__ == "CancelledRun"
