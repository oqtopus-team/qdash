"""``parallel_batch`` through the strategy and BringUp steps, with in-process workers.

The chunk and MUX runners execute in this process against a session double, so
the tests see the real scheduling, batching, rescue and step result code.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest
import yaml

from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.task_call import TaskCall
from qdash.workflow.execution.barriers import (
    mux_execution,
    one_qubit_strategy,
)
from qdash.workflow.execution.barriers import one_qubit_strategy as one_qubit_stage_runner
from qdash.workflow.execution.barriers.mux_execution import (
    execute_mux_chunk_with_session,
    execute_mux_qubits_with_session,
    parallel_batch_target_problems,
)
from qdash.workflow.execution.barriers.one_qubit_strategy import (
    OneQubitConfig,
    OneQubitParallelBatchStrategy,
)
from qdash.workflow.execution.scheduler.one_qubit.scheduler import OneQubitScheduler
from qdash.workflow.service.results import OneQubitResult
from qdash.workflow.service.steps import bringup
from qdash.workflow.service.steps.bringup import BringUp
from qdash.workflow.service.steps.context import StepContext
from qdash.workflow.service.targets import MuxTargets, QubitTargets
from tests.qdash.workflow.service.test_mux_chunk_execution import (
    MAPPING,
    MUX0,
    MUX1,
    MUX2,
    QSPEC,
    RESO,
    FakeLogger,
    FakeSession,
    _plan,
)

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.datamodel.one_qubit_execution_mode import OneQubitExecutionMode
    from qdash.workflow.service.runtime import CalibrationRuntime


def _quel3_mux(mux_id: int, box: str, base: int) -> dict[str, Any]:
    return {
        "mux": mux_id,
        "ctrl": [f"{box}:{base + offset}" for offset in range(4)],
        "read_out": f"{box}:{base + 4}",
        "read_in": f"{box}:{base + 5}",
    }


# MUXes 0 and 1 share QuEL-3 box quel3-b0 on disjoint ports; MUX 2 has quel3-b1 to itself.
WIRING = [
    _quel3_mux(0, "quel3-b0", 0),
    _quel3_mux(1, "quel3-b0", 6),
    _quel3_mux(2, "quel3-b1", 0),
]


class PipelineSession(FakeSession):
    chip_id = "chip-x"
    worker_session_opener = None

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.stage_records: list[str] = []

    def worker_spec(self) -> object:
        return object()

    def record_stage_result(self, key: str, _results: Any) -> None:
        self.stage_records.append(key)


@pytest.fixture
def chunk_calls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[list[list[list[str]]]]:
    """Run chunks and MUX groups in this process; record the chunks of each stage."""
    path = tmp_path / "wiring.yaml"
    path.write_text(yaml.safe_dump({"chip-x": WIRING}))
    sessions: dict[str, PipelineSession] = {}
    calls: list[list[list[list[str]]]] = []

    def scheduler(_self: Any, session: PipelineSession) -> OneQubitScheduler:
        sessions["current"] = session
        return OneQubitScheduler(chip_id="chip-x", wiring_config_path=path)

    def run_chunks(*, mux_chunks: Any, plan: Any, worker: Any, open_session: Any) -> dict[str, Any]:
        calls.append(mux_chunks)
        session = cast("CalibrationRuntime", sessions["current"])
        results: dict[str, Any] = {}
        for chunk in mux_chunks:
            results.update(execute_mux_chunk_with_session(session, chunk, plan, FakeLogger()))
        return results

    def run_muxes(*, mux_groups: Any, plan: Any, worker: Any, open_session: Any) -> dict[str, Any]:
        session = cast("CalibrationRuntime", sessions["current"])
        results: dict[str, Any] = {}
        for group in mux_groups:
            results.update(execute_mux_qubits_with_session(session, group, plan, FakeLogger()))
        return results

    monkeypatch.setattr(one_qubit_strategy.OneQubitStrategy, "_scheduler", scheduler)
    monkeypatch.setattr(one_qubit_stage_runner, "run_mux_chunks_parallel", run_chunks)
    monkeypatch.setattr(one_qubit_stage_runner, "run_mux_calibrations_parallel", run_muxes)
    for module in (one_qubit_strategy, one_qubit_stage_runner, bringup):
        monkeypatch.setattr(module, "get_run_logger", FakeLogger)
    monkeypatch.setattr(
        mux_execution,
        "batch_capable_tasks",
        lambda _backend: {RESO: True, MAPPING: False, QSPEC: True},
    )
    return calls


def _step(monkeypatch: pytest.MonkeyPatch, step: BringUp) -> BringUp:
    monkeypatch.setattr(
        step, "step_calls", lambda _session: _plan(*step.calls(), step_id=step.name)
    )
    return step


def test_a_broken_mux_fails_bringup_batch_alone_and_bringup_mux_still_runs(
    monkeypatch: pytest.MonkeyPatch, chunk_calls: list[Any]
) -> None:
    session = PipelineSession(broken_batch_qids={"4"})
    runtime = cast("CalibrationRuntime", session)
    targets = MuxTargets(mux_ids=[0, 1, 2])
    batch = _step(
        monkeypatch,
        BringUp(
            step_id="bringup_batch",
            execution_mode="parallel_batch",
            max_parallel_workers=1,
            tasks=[TaskCall(name=RESO)],
        ),
    )
    per_mux = _step(
        monkeypatch,
        BringUp(step_id="bringup_mux", tasks=[TaskCall(name=QSPEC)]),
    )

    batch.preflight(runtime)
    per_mux.preflight(runtime)
    ctx = batch.execute(runtime, targets, StepContext())
    ctx = per_mux.execute(runtime, targets, ctx)

    # One stage, one chunk of all three MUXes; the raising batch was retried MUX by MUX.
    assert chunk_calls == [[[MUX0, MUX1, MUX2]]]
    assert [event for event in session.events if event[0] == "batch"] == [
        ("batch", RESO, ["0", "4", "8"]),
        ("batch", RESO, ["0"]),
        ("batch", RESO, ["4"]),
        ("batch", RESO, ["8"]),
    ]
    first = ctx.get_step_result("bringup_batch")
    assert isinstance(first, OneQubitResult)
    assert sorted(first.failed_qids(), key=int) == MUX1
    assert sorted(first.successful_qids(), key=int) == MUX0 + MUX2
    second = ctx.get_step_result("bringup_mux")
    assert isinstance(second, OneQubitResult)
    qspec_targets = [event[2] for event in session.events if event[1] == QSPEC]
    assert set(MUX0 + MUX2) <= set(qspec_targets)
    assert set(MUX0 + MUX2) <= set(second.successful_qids())
    assert session.stage_records == ["1q_parallel_batch", "1q_parallel_by_mux"]


def test_parallel_batch_strategy_checks_the_plan_before_scheduling(
    monkeypatch: pytest.MonkeyPatch, chunk_calls: list[Any]
) -> None:
    session = PipelineSession()
    config = OneQubitConfig(
        mux_ids=[0, 1, 2], exclude_qids=[], plan=_plan(TaskCall(name=RESO), TaskCall(name=MAPPING))
    )

    # MAPPING has no batch execution in this module's capability fixture.
    with pytest.raises(ValueError, match="parallel_batch cannot run this step"):
        OneQubitParallelBatchStrategy().execute(cast("CalibrationRuntime", session), config)
    assert chunk_calls == []
    assert session.events == []


@pytest.mark.parametrize(
    ("requested", "expected_chunks"),
    [(None, [[MUX0, MUX1], [MUX2]]), (1, [[MUX0, MUX1, MUX2]]), (64, [[MUX0, MUX1], [MUX2]])],
)
def test_parallel_batch_strategy_packs_for_the_effective_worker_count(
    monkeypatch: pytest.MonkeyPatch,
    chunk_calls: list[Any],
    requested: int | None,
    expected_chunks: list[list[list[str]]],
) -> None:
    monkeypatch.setenv("QDASH_MAX_PARALLEL_WORKERS", "2")
    session = PipelineSession()
    config = OneQubitConfig(
        mux_ids=[0, 1, 2],
        exclude_qids=[],
        plan=_plan(TaskCall(name=RESO)),
        max_parallel_workers=requested,
    )

    results = OneQubitParallelBatchStrategy().execute(cast("CalibrationRuntime", session), config)

    assert chunk_calls == [expected_chunks]
    assert set(results["Box_MIXED"]) == set(MUX0 + MUX1 + MUX2)


def test_parallel_batch_strategy_skips_a_step_without_candidates(
    monkeypatch: pytest.MonkeyPatch, chunk_calls: list[Any]
) -> None:
    session = PipelineSession()
    config = OneQubitConfig(
        mux_ids=[0, 1, 2], exclude_qids=[], plan=_plan(TaskCall(name=RESO)), qids=["999"]
    )

    assert (
        OneQubitParallelBatchStrategy().execute(cast("CalibrationRuntime", session), config) == {}
    )
    assert chunk_calls == []
    assert session.stage_records == []


def _quel3_mapping() -> MuxMapping:
    """MUXes 9 and 10 of 144Qv3-quel3: qubits 36-39 and 40-43, representatives 36 and 40."""
    return MuxMapping.from_groups({9: ("36", "37", "38", "39"), 10: ("40", "41", "42", "43")})


def test_a_selection_dropping_a_representative_is_rejected_by_mux() -> None:
    mapping = _quel3_mapping()
    qids = mapping.qids_for_muxes([9, 10], exclude_qids=["36"])

    problems = parallel_batch_target_problems(
        _plan(TaskCall(name=RESO), TaskCall(name=QSPEC)), qids, mapping, "qubex"
    )

    assert len(problems) == 1
    assert (
        "MUX 9 keeps qubits ['37', '38', '39'] but excludes its representative 36" in (problems[0])
    )


@pytest.mark.parametrize(
    ("calls", "excluded"),
    [
        # Qubit-level calls need no representative.
        ([TaskCall(name=QSPEC)], ["36"]),
        # A MUX excluded as a whole has no members left to fan out to.
        ([TaskCall(name=RESO)], ["36", "37", "38", "39"]),
        # Dropping a member keeps the representative.
        ([TaskCall(name=RESO)], ["37"]),
    ],
)
def test_selections_that_keep_every_needed_representative_pass(
    calls: list[TaskCall], excluded: list[str]
) -> None:
    mapping = _quel3_mapping()
    qids = mapping.qids_for_muxes([9, 10], exclude_qids=excluded)

    assert parallel_batch_target_problems(_plan(*calls), qids, mapping, "qubex") == []


def test_bringup_preflight_targets_rejects_a_dropped_representative(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = PipelineSession()
    session.mux_mapping = _quel3_mapping()
    monkeypatch.setattr(
        MuxTargets,
        "to_qids",
        lambda self, _chip, **_kwargs: session.mux_mapping.qids_for_muxes(
            self.mux_ids, self.exclude_qids
        ),
    )
    step = _step(monkeypatch, BringUp(execution_mode="parallel_batch", tasks=[TaskCall(name=RESO)]))
    runtime = cast("CalibrationRuntime", session)

    step.preflight_targets(runtime, MuxTargets(mux_ids=[9, 10], exclude_qids=["37"]))
    with pytest.raises(ValueError, match=r"MUX 9 .* excludes its representative 36"):
        step.preflight_targets(runtime, MuxTargets(mux_ids=[9, 10], exclude_qids=["36"]))
    with pytest.raises(ValueError, match="parallel_batch needs MUX targets, got QubitTargets"):
        step.preflight_targets(runtime, QubitTargets(qids=["37"]))


def test_a_filter_that_drops_a_representative_stops_a_mux_level_batch_step(
    monkeypatch: pytest.MonkeyPatch, chunk_calls: list[Any]
) -> None:
    from qdash.workflow.service.steps import filters, one_qubit

    monkeypatch.setattr(one_qubit, "get_run_logger", FakeLogger)
    monkeypatch.setattr(filters, "get_run_logger", FakeLogger)
    # Qubit 0, the representative of MUX 0, fails the first step.
    session = PipelineSession(batch_status={"0": "failed"})
    runtime = cast("CalibrationRuntime", session)
    targets = QubitTargets([str(qid) for qid in range(8)])
    later = one_qubit.OneQubit(
        step_id="later", tasks=[TaskCall(name=RESO)], execution_mode="parallel_batch"
    )
    steps = [
        one_qubit.OneQubit(
            step_id="prior", tasks=[TaskCall(name=QSPEC)], execution_mode="parallel_batch"
        ),
        filters.FilterByStatus(),
    ]
    ctx = StepContext(candidate_qids=targets.qids)
    for step in steps:
        ctx = step.execute(runtime, targets, ctx)
    assert "0" not in ctx.candidate_qids
    events_before = list(session.events)

    with pytest.raises(ValueError, match=r"\[later\] .*MUX 0 .* excludes its representative 0"):
        later.execute(runtime, targets, ctx)

    # No MUX-level batch ran for the orphaned members.
    assert session.events == events_before


@pytest.mark.parametrize("target_kind", ["mux", "qubit"])
@pytest.mark.parametrize(
    ("requested", "expected_chunks"),
    [(None, [[MUX0, MUX1], [MUX2]]), (1, [[MUX0, MUX1, MUX2]])],
)
def test_a_one_qubit_step_caps_its_parallel_batch_workers(
    monkeypatch: pytest.MonkeyPatch,
    chunk_calls: list[Any],
    target_kind: str,
    requested: int | None,
    expected_chunks: list[list[list[str]]],
) -> None:
    from qdash.workflow.service.steps import one_qubit

    monkeypatch.setattr(one_qubit, "get_run_logger", FakeLogger)
    monkeypatch.setenv("QDASH_MAX_PARALLEL_WORKERS", "2")
    session = PipelineSession()
    qids = MUX0 + MUX1 + MUX2
    targets = MuxTargets(mux_ids=[0, 1, 2]) if target_kind == "mux" else QubitTargets(qids)
    step = one_qubit.OneQubit(
        tasks=[TaskCall(name=QSPEC)],
        execution_mode="parallel_batch",
        max_parallel_workers=requested,
    )

    ctx = step.execute(
        cast("CalibrationRuntime", session), targets, StepContext(candidate_qids=qids)
    )

    assert chunk_calls == [expected_chunks]
    result = ctx.get_step_result("one_qubit")
    assert isinstance(result, OneQubitResult)
    assert sorted(result.successful_qids(), key=int) == qids


@pytest.mark.parametrize("mode", ["parallel_by_round", "parallel_by_mux", "sequential"])
def test_a_one_qubit_worker_cap_needs_parallel_batch(mode: OneQubitExecutionMode) -> None:
    from qdash.workflow.service.steps.one_qubit import OneQubit

    with pytest.raises(ValueError, match="applies only to execution_mode 'parallel_batch'"):
        OneQubit(tasks=[TaskCall(name=QSPEC)], execution_mode=mode, max_parallel_workers=2)
    assert OneQubit(tasks=[TaskCall(name=QSPEC)], execution_mode=mode).max_parallel_workers is None


def test_a_one_qubit_spec_step_keeps_its_worker_cap() -> None:
    from qdash.datamodel.calibration_spec import OneQubitStep
    from qdash.workflow.service.spec_conversion import build_barrier_step
    from qdash.workflow.service.steps.one_qubit import OneQubit

    spec = OneQubitStep.model_validate(
        {
            "type": "OneQubit",
            "tasks": [{"name": QSPEC}],
            "execution_mode": "parallel_batch",
            "max_parallel_workers": 3,
        }
    )

    step = build_barrier_step(spec)

    assert isinstance(step, OneQubit)
    assert step.max_parallel_workers == 3
