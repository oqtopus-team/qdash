"""A calibration spec lowered into V2 segments, and those segments run across steps."""

from __future__ import annotations

import itertools
import json
import sys
import time
from datetime import UTC, datetime
from types import ModuleType
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.datamodel.calibration_spec import CalibrationSpec, TwoQubitStep, step_calls
from qdash.plugin_sdk import (
    BatchCapability,
    BatchMode,
    ExcludedTarget,
    ParameterModel,
    TargetPlan,
    TargetPlanRequest,
    TopologyView,
)
from qdash.repository.calibration_state import CalibrationTarget
from qdash.workflow.core import BatchPolicy, HardwareProfile, TaskCall
from qdash.workflow.planning import StepPlanInput, plan_from_steps
from qdash.workflow.planning.graph import (
    BarrierSegment,
    CalibrationSegment,
    PlanningContext,
    StepExecution,
    lower_calibration_spec,
    lower_logical_graph,
    plan_spec_targets,
    preview_spec_target_plans,
    target_plan_summary,
)

from ..core.fakes import FREQ, REGISTRY, CheckCR, CheckFreq, FakeBackend
from ..execution.test_session import (
    CHIP,
    PROJECT,
    TASKS,
    Recording,
    Timed,
    calibration,
    disjoint_device,
    execution,
    plan_of,
    session,
    stored,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from qdash.plugin_sdk import BaseBackend, RunResult

QUBITS = ["0", "1", "2", "3"]


def parse(*steps: dict[str, Any]) -> CalibrationSpec:
    return CalibrationSpec.model_validate(
        {"spec_version": 4, "targets": {"qids": QUBITS}, "steps": list(steps)}
    )


def one_qubit(step_id: str, task: str, **run: Any) -> dict[str, Any]:
    """A step on the scheduling policy of the two-qubit steps, so they may share a segment."""
    fields = {"step_id": step_id, "execution_mode": "auto"}
    return {"type": "OneQubit", **fields, "tasks": [{"name": task, "run": run}]}


def two_qubit(step_id: str, task: str = "CheckCR") -> dict[str, Any]:
    return {
        "type": "TwoQubit",
        "step_id": step_id,
        "tasks": [{"name": task, "update_calibration_parameters": False}],
    }


PIPELINE = parse(
    {"type": "ConfigureAll"},
    one_qubit("freq", "CheckFreq"),
    one_qubit("amp", "CheckAmplitude"),
    two_qubit("cr"),
    {
        "type": "FilterByMetric",
        "step": "freq",
        "call_id": "CheckFreq",
        "metric": FREQ,
        "threshold": 0.0,
    },
    two_qubit("cr_again"),
)
PIPELINE_TARGETS = {
    "freq": QUBITS,
    "amp": QUBITS,
    "cr": ["0-1", "2-3"],
    "cr_again": ["0-1"],
}


def test_only_hardware_modes_split_a_spec_and_the_other_steps_share_one_plan() -> None:
    segments = lower_calibration_spec(
        PIPELINE, step_targets=PIPELINE_TARGETS, task_registry=REGISTRY, backend=FakeBackend()
    )

    configure, first = segments
    assert isinstance(configure, BarrierSegment) and configure.reason == "hardware_mode"
    assert configure.node.key == "configure_all"
    assert isinstance(first, CalibrationSegment) and first.segment_id == "segment-1"
    assert [node.type for node in first.steps] == [
        "OneQubit", "OneQubit", "TwoQubit", "FilterByMetric", "TwoQubit",
    ]  # fmt: skip
    assert first.boundary is None
    # A two-qubit step runs at most its cap (the default, ten pairs) at once, as V1
    # grouped its pairs, in the plan it shares with the steps around it.
    assert first.step_caps == {"cr": 10, "cr_again": 10}
    assert first.max_concurrency is None

    plan = first.plan
    assert not any(op.is_barrier for op in plan.ops)
    assert len(plan.ops) == 11
    # Cross-step dependencies come from the data alone: amplitude after its own frequency,
    # a coupling after its control's and target's frequencies.
    assert plan.dependencies["amp:CheckAmplitude@2"] == {"freq:CheckFreq@2"}
    assert plan.dependencies["cr:CheckCR@0-1"] == {"freq:CheckFreq@0", "freq:CheckFreq@1"}
    assert plan.dependencies["cr:CheckCR@2-3"] == {"freq:CheckFreq@2", "freq:CheckFreq@3"}
    # The filter adds no op and no dependency: it gates what follows it, qubit by qubit.
    [again] = [op for op in plan.ops if op.step_id == "cr_again"]
    gates = {gate.gate_id: gate for gate in plan.gates}
    assert [gates[gate_id].target for gate_id in again.gate_ids] == ["0", "1"]
    assert [gates[gate_id].op_ids for gate_id in again.gate_ids] == [
        ("freq:CheckFreq@0",), ("freq:CheckFreq@1",),
    ]  # fmt: skip
    assert not any(op.gate_ids for op in plan.ops if op.step_id != "cr_again")


def test_every_calibration_step_needs_its_targets_and_calls() -> None:
    graph = PIPELINE.logical_graph()

    with pytest.raises(ValueError, match="without targets or calls: \\['cr_again'\\]"):
        lower_calibration_spec(
            PIPELINE,
            step_targets={k: v for k, v in PIPELINE_TARGETS.items() if k != "cr_again"},
            task_registry=REGISTRY,
        )
    with pytest.raises(ValueError, match="'amp'"):
        lower_logical_graph(
            graph,
            step_targets=PIPELINE_TARGETS,
            step_calls={"freq": [], "cr": [], "cr_again": []},
            task_registry=REGISTRY,
        )


def test_a_step_may_be_declared_two_qubit_whatever_its_type() -> None:
    graph = parse(one_qubit("cr", "CheckCR")).logical_graph()
    calls = {"cr": step_calls(PIPELINE.steps[3])}

    with pytest.raises(ValueError, match="'0-1' is not a qubit"):
        lower_logical_graph(
            graph, step_targets={"cr": ["0-1"]}, step_calls=calls, task_registry=REGISTRY
        )
    [segment] = lower_logical_graph(
        graph,
        step_targets={"cr": ["0-1"]},
        step_calls=calls,
        task_registry=REGISTRY,
        step_two_qubit={"cr": True},
    )
    assert isinstance(segment, CalibrationSegment)
    assert [op.op_id for op in segment.plan.ops] == ["cr:CheckCR@0-1"]


def _run(
    spec: CalibrationSpec, targets: dict[str, list[str]], tmp_path: Path, **kwargs: Any
) -> tuple[Any, Recording, Any]:
    backend = Recording()
    [segment] = lower_calibration_spec(
        spec, step_targets=targets, task_registry=TASKS, backend=backend
    )
    assert isinstance(segment, CalibrationSegment)
    store = calibration(coupling=True, q0=5.0, q1=5.0, q2=5.0, q3=5.0)
    # A coupling task publishes on its coupling, which must exist, as in the database.
    store.seed(CalibrationTarget(PROJECT, CHIP, "2-3", "coupling"), {})
    running, _ = session(store, tmp_path, backend=backend, device=disjoint_device(), **kwargs)
    summary = running.run(segment.plan, execution_record=execution(), step_caps=segment.step_caps)
    return running, backend, summary


def _time(backend: Recording, kind: str, step: int, qid: str) -> float:
    return next(e[3] for e in backend.events if e[:3] == (kind, step, qid))


def test_a_fast_qubit_starts_the_next_step_while_a_slow_one_is_still_measuring(
    tmp_path: Path,
) -> None:
    Timed.DELAYS.clear()
    Timed.DELAYS[("0", 1)] = 0.5
    spec = parse(one_qubit("s1", "Timed", step=1), one_qubit("s2", "Timed", step=2))

    _, backend, summary = _run(
        spec, {"s1": ["0", "2"], "s2": ["0", "2"]}, tmp_path,
        max_workers=2, session_reuse="safe",
    )  # fmt: skip

    assert summary.status_counts == {"succeeded": 4}
    # Qubit 2 is in step 2 before qubit 0 finished step 1; qubit 0 still waits for itself.
    assert _time(backend, "start", 2, "2") < _time(backend, "end", 1, "0")
    assert _time(backend, "end", 1, "0") <= _time(backend, "start", 2, "0")


def test_ready_ops_of_the_next_step_regroup_into_new_batches_as_qubits_finish(
    tmp_path: Path,
) -> None:
    Timed.DELAYS.clear()
    Timed.DELAYS.update({("2", 1): 0.4, ("3", 1): 0.4})
    spec = parse(
        one_qubit("s1", "Timed", step=1), {**one_qubit("s2", "CheckAmplitude"), "batch": True}
    )

    _, backend, summary = _run(
        spec, {"s1": QUBITS, "s2": QUBITS}, tmp_path,
        max_workers=2, session_reuse="safe",
        profile=HardwareProfile("fake", max_batch_size=8), policy=BatchPolicy(),
    )  # fmt: skip

    assert summary.status_counts == {"succeeded": 8}
    batches = [e for e in backend.events if e[0] == "batch"]
    # Qubits 0 and 1 finish step 1 first and measure step 2 together, while 2 and 3 are
    # still in step 1; those two then form a batch of their own.
    assert [e[2] for e in batches] == [("0", "1"), ("2", "3")]
    first_batch = backend.events.index(batches[0])
    slow_end = backend.events.index(next(e for e in backend.events if e[:3] == ("end", 1, "2")))
    assert first_batch < slow_end


class FailsOnZero(CheckFreq):
    """A frequency check that fails on qubit 0 only."""

    name = "FailsOnZero"

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        if qid == "0":
            raise ValueError("no resonance found on qubit 0")
        return super().run(backend, qid)


def test_a_failure_in_one_step_holds_back_only_what_depends_on_it(tmp_path: Path) -> None:
    TASKS["FailsOnZero"] = FailsOnZero
    # An automatic two-qubit step, capped by the default cap, shares the plan.
    spec = parse(one_qubit("s1", "FailsOnZero"), one_qubit("s2", "CheckAmplitude"), two_qubit("cr"))

    running, backend, summary = _run(
        spec, {"s1": QUBITS, "s2": QUBITS, "cr": ["0-1", "2-3"]}, tmp_path
    )
    assert isinstance(spec.steps[2], TwoQubitStep)

    engine = running.scheduler
    assert engine is not None
    status = {op.op_id: engine.status(op.op_id) for op in engine.ops()}
    assert status == {
        "s1:FailsOnZero@0": "failed",
        "s1:FailsOnZero@1": "succeeded",
        "s1:FailsOnZero@2": "succeeded",
        "s1:FailsOnZero@3": "succeeded",
        "s2:CheckAmplitude@0": "skipped",
        "s2:CheckAmplitude@1": "succeeded",
        "s2:CheckAmplitude@2": "succeeded",
        "s2:CheckAmplitude@3": "succeeded",
        "cr:CheckCR@0-1": "skipped",
        "cr:CheckCR@2-3": "succeeded",
    }
    assert ("run", "CheckCR", "2-3") in backend.events
    assert ("run", "CheckCR", "0-1") not in backend.events
    assert summary.status_counts == {"succeeded": 7, "failed": 1, "skipped": 2}


def _segment(spec: CalibrationSpec, targets: dict[str, list[str]]) -> CalibrationSegment:
    [segment] = lower_calibration_spec(spec, step_targets=targets, task_registry=TASKS)
    assert isinstance(segment, CalibrationSegment)
    return segment


@pytest.mark.parametrize("first_publishes", [True, False], ids=["publish-first", "measure-first"])
def test_publishing_and_measuring_calls_never_share_a_hardware_call(
    tmp_path: Path, first_publishes: bool
) -> None:
    def amplitude(step_id: str, *, publishes: bool) -> dict[str, Any]:
        call = {"name": "CheckAmplitude", "update_calibration_parameters": publishes}
        return {"type": "OneQubit", "step_id": step_id, "tasks": [call]}

    spec = parse(
        amplitude("s1", publishes=first_publishes), amplitude("s2", publishes=not first_publishes)
    )
    published, measured = ("0", "1") if first_publishes else ("1", "0")
    store = calibration(q0=5.0, q1=5.0)
    backend = Recording()
    running, _ = session(
        store, tmp_path, backend=backend, device=disjoint_device(), policy=BatchPolicy(),
        profile=HardwareProfile("fake", max_batch_size=8),
    )  # fmt: skip

    summary = running.run(
        _segment(spec, {"s1": ["0"], "s2": ["1"]}).plan, execution_record=execution()
    )

    assert summary.status_counts == {"succeeded": 2} and summary.batches_executed == 2
    assert not [e for e in backend.events if e[0] == "batch"]
    assert stored(store, published)["amplitude"]["value"] == 0.5
    assert "amplitude" not in stored(store, measured)
    written = running.store.current((published, "amplitude"))
    assert written is not None and written.value == 0.5
    assert running.store.current((measured, "amplitude")) is None


def test_spec_defaults_task_parameters_and_call_settings_resolve_as_in_v1(
    tmp_path: Path,
) -> None:
    spec = CalibrationSpec.model_validate(
        {
            "spec_version": 4,
            "targets": {"qids": ["0"]},
            "default_run_parameters": {"detuning": 0.25},
            "task_parameters": {
                "CheckFreq": {
                    "run": {"detuning": 1.0},
                    "input": {FREQ: 6.0},
                    "update_calibration_parameters": False,
                }
            },
            "steps": [
                one_qubit("measure", "CheckFreq"),
                {
                    "type": "OneQubit",
                    "step_id": "publish",
                    "execution_mode": "auto",
                    "tasks": [
                        {
                            "name": "CheckFreq",
                            "run": {"detuning": 2.0},
                            "update_calibration_parameters": True,
                        }
                    ],
                },
                one_qubit("shared", "Timed", step=3),
            ],
        }
    )
    targets = {"measure": ["0"], "publish": ["0"], "shared": ["0"]}
    segment = _segment(spec, targets)
    ops = {op.step_id: op for op in segment.plan.ops}

    # The task's entry over the shared default; the call's own settings over the task's.
    assert dict(ops["measure"].run_params) == {"detuning": {"value": 1.0}}
    assert dict(ops["measure"].input_params) == {FREQ: 6.0}
    assert ops["measure"].update_params is False
    assert dict(ops["publish"].run_params) == {"detuning": {"value": 2.0}}
    assert dict(ops["publish"].input_params) == {FREQ: 6.0}
    assert ops["publish"].update_params is True
    # No task entry: only the shared fallback, which never becomes an explicit run value.
    assert dict(ops["shared"].run_params) == {"step": {"value": 3}}
    assert dict(ops["shared"].run_defaults) == {"detuning": {"value": 0.25}}

    store = calibration(q0=5.0)
    running, history = session(store, tmp_path)
    summary = running.run(segment.plan, execution_record=execution())

    assert summary.status_counts == {"succeeded": 3}
    # measure: 6.0 + 1.0, not published; publish: 6.0 + 2.0; shared: stored 8.0 + 0.25.
    assert history.final("CheckFreq", "0").output_parameters[FREQ]["value"] == 8.0
    shared = history.final("Timed", "0")
    assert shared.output_parameters[FREQ]["value"] == 8.25
    assert history.run_parameters[shared.task_id]["detuning"]["value"] == 0.25
    assert stored(store, "0")[FREQ]["value"] == 8.25
    entries = [e for e in history.get_all() if e.name == "CheckFreq"]
    first_call = entries[0].task_id
    measured = [e for e in entries if e.task_id == first_call][-1]
    assert measured.output_parameters[FREQ]["value"] == 7.0


def test_a_steps_continue_on_failure_lets_its_later_calls_run(tmp_path: Path) -> None:
    TASKS["FailsOnZero"] = FailsOnZero
    spec = parse(
        {
            "type": "OneQubit",
            "step_id": "s1",
            "continue_on_failure": True,
            "tasks": [{"name": "FailsOnZero"}, {"name": "CheckAmplitude"}],
        }
    )
    segment = _segment(spec, {"s1": ["0"]})
    assert [op.on_failure for op in segment.plan.ops] == ["continue", "continue"]

    running, _ = session(calibration(q0=5.0), tmp_path)
    summary = running.run(segment.plan, execution_record=execution())

    assert summary.status_counts == {"failed": 1, "succeeded": 1}


def test_an_explicit_on_failure_wins_over_the_steps_default() -> None:
    spec = parse(
        {
            "type": "OneQubit",
            "step_id": "s1",
            "continue_on_failure": True,
            "tasks": [{"name": "CheckFreq", "on_failure": "stop"}, {"name": "CheckAmplitude"}],
        }
    )

    ops = _segment(spec, {"s1": ["0"]}).plan.ops

    assert [op.on_failure for op in ops] == ["stop", "continue"]


@pytest.mark.parametrize(
    ("targets", "calls", "message"),
    [
        ({"freq": []}, None, "without targets or calls: \\['freq'\\]"),
        (None, {"freq": []}, "without targets or calls: \\['freq'\\]"),
        (None, {"freq": [{"name": "CheckAmplitude"}]}, "'freq' runs .*CheckAmplitude.*declares"),
        (None, {"freq": [{"name": "CheckFreq", "call_id": "x"}]}, "'freq' runs .*'x'.*declares"),
    ],
    ids=["empty-targets", "empty-calls", "other-task", "other-call-id"],
)
def test_calls_must_be_the_ones_the_graph_declares(
    targets: dict[str, list[str]] | None,
    calls: dict[str, list[dict[str, Any]]] | None,
    message: str,
) -> None:
    from qdash.datamodel.task_call import TaskCall as SpecCall

    spec = parse(one_qubit("freq", "CheckFreq"))
    given = {
        key: [SpecCall.model_validate(call) for call in value]
        for key, value in (calls or {"freq": [{"name": "CheckFreq"}]}).items()
    }

    with pytest.raises(ValueError, match=message):
        lower_logical_graph(
            spec.logical_graph(),
            step_targets=targets or {"freq": QUBITS},
            step_calls=given,
            task_registry=REGISTRY,
        )


def test_a_positional_measurement_only_call_never_publishes(tmp_path: Path) -> None:
    store = calibration(q0=5.0)
    running, _ = session(store, tmp_path)
    plan = plan_of(("amp", ["0"], [TaskCall("CheckAmplitude", None, None, None, False)]))
    [op] = plan.ops
    assert op.update_params is False and op.writes == frozenset()

    summary = running.run(plan, execution_record=execution())

    assert summary.status_counts == {"succeeded": 1}
    assert "amplitude" not in stored(store, "0")
    assert running.store.current(("0", "amplitude")) is None


@pytest.mark.parametrize("default", [1.0, {"value": 1.0}], ids=["plain", "declared"])
def test_a_direct_run_default_applies_whatever_its_form(tmp_path: Path, default: Any) -> None:
    store = calibration(q0=5.0)
    running, history = session(store, tmp_path)
    plan = plan_of(("f", ["0"], [TaskCall("CheckFreq", run_defaults={"detuning": default})]))

    summary = running.run(plan, execution_record=execution())

    assert summary.status_counts == {"succeeded": 1}
    assert stored(store, "0")[FREQ]["value"] == 6.0
    final = history.final("CheckFreq", "0")
    assert history.run_parameters[final.task_id]["detuning"]["value"] == 1.0


def _lowered(spec: CalibrationSpec) -> list[str]:
    segments = lower_calibration_spec(
        spec, step_targets={"c": ["0-1", "2-3"]}, task_registry=REGISTRY
    )
    return [s.plan.digest for s in segments if isinstance(s, CalibrationSegment)]


def _round_trips(spec: CalibrationSpec) -> list[CalibrationSpec]:
    return [
        spec,
        CalibrationSpec.model_validate_json(spec.model_dump_json()),
        CalibrationSpec.model_validate(spec.model_dump(exclude_none=True)),
    ]


def test_an_automatic_two_qubit_step_lowers_the_same_after_a_round_trip() -> None:
    spec = parse(two_qubit("c"))

    digests = [_lowered(copy) for copy in _round_trips(spec)]

    assert digests[0] == digests[1] == digests[2] and len(digests[0]) == 1
    # A dump writes the cap an unset step runs with, which is no constraint either.
    assert _lowered(parse({**two_qubit("c"), "max_parallel_ops": 10})) == digests[0]


def _capped(spec: CalibrationSpec) -> list[tuple[list[str], dict[str, int]]]:
    segments = lower_calibration_spec(
        spec,
        step_targets={"freq": QUBITS, "c": ["0-1", "2-3"], "amp": QUBITS},
        task_registry=REGISTRY,
    )
    assert all(isinstance(s, CalibrationSegment) for s in segments)
    return [
        ([node.key for node in s.steps], dict(s.step_caps))
        for s in segments
        if isinstance(s, CalibrationSegment)
    ]


@pytest.mark.parametrize("cap", [1, 2])
def test_an_explicit_two_qubit_cap_holds_in_the_shared_plan_after_a_round_trip(
    cap: int,
) -> None:
    spec = parse(
        one_qubit("freq", "CheckFreq"),
        {**two_qubit("c"), "max_parallel_ops": cap},
        one_qubit("amp", "CheckAmplitude"),
    )

    for copy in _round_trips(spec):
        assert _capped(copy) == [(["freq", "c", "amp"], {"c": cap})]


@pytest.mark.parametrize("cap", [None, 10], ids=["unset", "default"])
def test_an_automatic_two_qubit_step_runs_at_most_the_default_cap(cap: int | None) -> None:
    """As V1 grouped them, at most ten pairs run at once whether the cap is unset or the
    default, before and after a serialization round trip (which writes the default)."""
    spec = parse(
        one_qubit("freq", "CheckFreq"),
        {**two_qubit("c"), "max_parallel_ops": cap},
        one_qubit("amp", "CheckAmplitude"),
    )

    for copy in _round_trips(spec):
        assert _capped(copy) == [(["freq", "c", "amp"], {"c": 10})]


def _index(backend: Recording, *event: Any) -> int:
    """Where the first event starting with ``event`` is in the backend's log."""
    return next(i for i, e in enumerate(backend.events) if e[: len(event)] == event)


def test_a_sequential_step_runs_one_target_at_a_time_isolated_from_its_neighbors(
    tmp_path: Path,
) -> None:
    Timed.DELAYS.clear()
    Timed.DELAYS.update({("3", 1): 0.3, ("0", 2): 0.2})
    order = ["0", "2", "1"]
    spec = parse(
        one_qubit("before", "Timed", step=1),
        {
            "type": "OneQubit",
            "step_id": "seq",
            "execution_mode": "sequential",
            # The policy of its neighbors, or it would run in a segment of its own.
            "scheduling_policy": "wavefront",
            "tasks": [{"name": "Timed", "run": {"step": 2}}, {"name": "CheckAmplitude"}],
        },
        one_qubit("after", "Timed", step=3),
    )

    _, backend, summary = _run(
        spec, {"before": ["3"], "seq": order, "after": ["3"]}, tmp_path,
        max_workers=2, session_reuse="safe", policy=BatchPolicy(),
        profile=HardwareProfile("fake", max_batch_size=8),
    )  # fmt: skip

    # The barriers before the step, between its targets and after it count as no work.
    assert summary.status_counts == {"succeeded": 8}
    assert not [e for e in backend.events if e[0] == "batch"]
    # Qubit 0 shares nothing with qubit 3, yet waits for the step before.
    assert _index(backend, "end", 1, "3") < _index(backend, "start", 2, "0")
    for done, following in itertools.pairwise(order):
        assert _index(backend, "run", "CheckAmplitude", done) < _index(
            backend, "start", 2, following
        )
    assert _index(backend, "run", "CheckAmplitude", "1") < _index(backend, "start", 3, "3")


def _manual(task: str, rounds: list[list[Any]], *, two_qubit_step: bool = False) -> Any:
    step = two_qubit("a", task) if two_qubit_step else one_qubit("a", task)
    return parse({**step, "execution_mode": "manual", "rounds": rounds})


def test_manual_qubit_rounds_run_round_after_round(tmp_path: Path) -> None:
    Timed.DELAYS.clear()
    Timed.DELAYS[("0", 1)] = 0.3
    spec = _manual("Timed", [["0", "2"], ["1", "3"]])
    segment = _segment(spec, {"a": QUBITS})
    assert [op.op_id for op in segment.plan.ops] == [
        "a:Timed@0", "a:Timed@2", "barrier:1", "a:Timed@1", "a:Timed@3",
    ]  # fmt: skip

    _, backend, summary = _run(spec, {"a": QUBITS}, tmp_path, max_workers=2, session_reuse="safe")

    assert summary.status_counts == {"succeeded": 4}
    first_done = max(_index(backend, "end", 1, qid) for qid in ("0", "2"))
    assert first_done < min(_index(backend, "start", 1, qid) for qid in ("1", "3"))


def test_a_failure_in_a_manual_round_holds_back_only_what_depends_on_it(tmp_path: Path) -> None:
    TASKS["FailsOnZero"] = FailsOnZero
    spec = parse(
        {**one_qubit("a", "FailsOnZero"), "execution_mode": "manual", "rounds": [["0"], ["1"]]},
        one_qubit("amp", "CheckAmplitude"),
    )

    running, _, summary = _run(spec, {"a": ["0", "1"], "amp": ["0", "1"]}, tmp_path)

    engine = running.scheduler
    assert engine is not None
    status = {op.op_id: engine.status(op.op_id) for op in engine.ops() if not op.is_barrier}
    assert status == {
        "a:FailsOnZero@0": "failed",
        "a:FailsOnZero@1": "succeeded",
        "amp:CheckAmplitude@0": "skipped",
        "amp:CheckAmplitude@1": "succeeded",
    }
    assert summary.status_counts["failed"] == 1


class TimedCR(CheckCR):
    """CheckCR that takes ``DELAYS[coupling]`` seconds and logs when it ran."""

    name = "TimedCR"
    DELAYS: ClassVar[dict[str, float]] = {}

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        assert isinstance(backend, FakeBackend)
        backend.events.append(("start", "cr", qid, time.monotonic()))
        time.sleep(self.DELAYS.get(qid, 0.0))
        backend.events.append(("end", "cr", qid, time.monotonic()))
        return super().run(backend, qid)


def test_manual_coupling_rounds_run_round_after_round(tmp_path: Path) -> None:
    TASKS["TimedCR"] = TimedCR
    TimedCR.DELAYS.clear()
    TimedCR.DELAYS["0-1"] = 0.3
    spec = _manual("TimedCR", [[["0", "1"]], [["2", "3"]]], two_qubit_step=True)
    segment = _segment(spec, {"a": ["0-1", "2-3"]})
    assert [op.op_id for op in segment.plan.ops] == [
        "a:TimedCR@0-1",
        "barrier:1",
        "a:TimedCR@2-3",
    ]

    _, backend, summary = _run(
        spec, {"a": ["0-1", "2-3"]}, tmp_path, max_workers=2, session_reuse="safe"
    )

    assert summary.status_counts == {"succeeded": 2}
    assert _index(backend, "end", "cr", "0-1") < _index(backend, "start", "cr", "2-3")


@pytest.mark.parametrize(
    ("step", "targets", "message"),
    [
        (_manual("CheckFreq", [["0", "2"], ["1", "3"]]), ["0", "1", "2"], "name \\['3'\\]"),
        (_manual("CheckFreq", [["0", "2"], ["1"]]), QUBITS, "targets \\['3'\\] are in no round"),
        (
            _manual("CheckCR", [[["0", "1"]], [["2", "3"]]], two_qubit_step=True),
            ["0-1"],
            "name \\['2-3'\\]",
        ),
    ],
    ids=["unknown-qubit", "unnamed-qubit", "unknown-coupling"],
)
def test_manual_rounds_must_match_the_steps_targets(
    step: CalibrationSpec, targets: list[str], message: str
) -> None:
    with pytest.raises(ValueError, match=f"step 'a': .*{message}"):
        lower_calibration_spec(step, step_targets={"a": targets}, task_registry=REGISTRY)


def test_coupling_rounds_may_run_only_some_of_the_steps_targets() -> None:
    spec = _manual("CheckCR", [[["2", "3"]]], two_qubit_step=True)

    segment = _segment(spec, {"a": ["0-1", "2-3"]})

    assert [op.op_id for op in segment.plan.ops] == ["a:CheckCR@2-3"]


class MuxLevel(CheckFreq):
    """A task that runs once per MUX and fans its results out to the MUX's qubits."""

    name = "MuxLevel"
    is_mux_level = True


@pytest.mark.parametrize(
    "step",
    [
        {**one_qubit("a", "CheckFreq"), "execution_mode": "simultaneous_spectroscopy"},
        {
            **one_qubit("a", "CheckFreq"),
            "execution_mode": "parallel_batch",
            "max_parallel_workers": 2,
        },
        {
            "type": "BringUp",
            "step_id": "a",
            "execution_mode": "parallel_batch",
            "max_parallel_workers": 2,
            "tasks": [{"name": "CheckAmplitude"}],
        },
        {
            "type": "BringUp",
            "step_id": "a",
            "execution_mode": "simultaneous_spectroscopy",
            "tasks": [{"name": "CheckAmplitude"}],
        },
    ],
    ids=["simultaneous", "parallel-batch-workers", "bring-up-batch", "bring-up-simultaneous"],
)
def test_a_step_in_a_hardware_mode_is_left_to_the_step_runtime(step: dict[str, Any]) -> None:
    spec = parse(one_qubit("freq", "CheckFreq"), step, one_qubit("amp", "CheckAmplitude"))

    first, hardware, last = lower_calibration_spec(
        spec,
        step_targets={"freq": QUBITS, "amp": QUBITS},
        task_registry=REGISTRY,
    )

    assert isinstance(hardware, BarrierSegment)
    assert (hardware.node.key, hardware.reason) == ("a", "hardware_mode")
    assert isinstance(first, CalibrationSegment) and [n.key for n in first.steps] == ["freq"]
    assert isinstance(last, CalibrationSegment) and [n.key for n in last.steps] == ["amp"]


def test_a_qubit_level_bring_up_is_scheduled_by_the_engine() -> None:
    spec = parse({"type": "BringUp", "step_id": "a", "tasks": [{"name": "CheckFreq"}]})

    segment = _segment(spec, {"a": ["0", "1"]})

    assert [op.op_id for op in segment.plan.ops] == ["a:CheckFreq@0", "a:CheckFreq@1"]


def test_a_mixed_pipeline_runs_its_hardware_mode_step_apart() -> None:
    spec = parse(
        {
            "type": "BringUp",
            "step_id": "bring_up",
            "execution_mode": "parallel_batch",
            "tasks": [{"name": "MuxLevel"}],
        },
        one_qubit("freq", "CheckFreq"),
        {"type": "FilterByStatus", "step": "freq"},
        two_qubit("cr"),
    )

    segments = lower_calibration_spec(
        spec,
        step_targets={"freq": QUBITS, "cr": ["0-1", "2-3"]},
        task_registry={**REGISTRY, "MuxLevel": MuxLevel},
    )

    assert [
        (type(s).__name__, s.reason if isinstance(s, BarrierSegment) else s.segment_id)
        for s in segments
    ] == [
        ("BarrierSegment", "hardware_mode"),
        ("CalibrationSegment", "segment-1"),
    ]
    assert isinstance(segments[1], CalibrationSegment)
    assert [node.key for node in segments[1].steps] == ["freq", "filter_by_status", "cr"]


@pytest.mark.parametrize(
    ("task", "ended"),
    [("Rejecting", "failed"), ("LosesTheDevice", "ambiguous")],
    ids=["failed", "ambiguous"],
)
def test_nothing_after_a_stopping_barrier_runs_when_a_step_before_it_did_not_succeed(
    tmp_path: Path, task: str, ended: str
) -> None:
    backend = Recording()
    plan = plan_from_steps(
        [
            StepPlanInput("a", ("0",), (TaskCall(task),), barrier_after=True),
            StepPlanInput("r", ("1", "2"), (TaskCall("CheckFreq"),), rounds=(("1",), ("2",))),
            StepPlanInput("t", ("3",), (TaskCall("CheckFreq"),)),
        ],
        TASKS,
        backend=backend,
    )
    running, _ = session(
        calibration(q0=5.0, q1=5.0, q2=5.0, q3=5.0), tmp_path, backend=backend,
        device=disjoint_device(), max_workers=2, session_reuse="safe",
    )  # fmt: skip

    running.run(plan, execution_record=execution())

    engine = running.scheduler
    assert engine is not None
    assert {op.op_id: engine.status(op.op_id) for op in engine.ops()} == {
        f"a:{task}@0": ended,
        "barrier:1": "skipped",
        "r:CheckFreq@1": "skipped",
        "barrier:2": "skipped",
        "r:CheckFreq@2": "skipped",
        "barrier:3": "skipped",
        "t:CheckFreq@3": "skipped",
    }
    assert not [e for e in backend.events if e[:2] == ("run", "CheckFreq")]


@pytest.mark.parametrize(
    ("rounds", "targets", "message"),
    [
        ((), ["0"], "rounds must be non-empty"),
        (((),), ["0"], "rounds must be non-empty"),
        ((("0",), ()), ["0"], "rounds must be non-empty"),
        ((("0",),), ["0", "0"], "targets repeat: \\['0'\\]"),
    ],
    ids=["no-rounds", "one-empty-round", "a-later-empty-round", "repeated-target"],
)
def test_rounds_and_their_targets_are_checked_before_planning(
    rounds: tuple[tuple[str, ...], ...], targets: list[str], message: str
) -> None:
    spec = parse(one_qubit("a", "CheckFreq"))

    with pytest.raises(ValueError, match=f"step 'a': {message}"):
        lower_logical_graph(
            spec.logical_graph(),
            step_targets={"a": targets},
            step_calls={"a": step_calls(spec.steps[0])},
            task_registry=REGISTRY,
            step_execution={"a": StepExecution(rounds=rounds)},
        )


def _with_cap(spec: CalibrationSpec, cap: int) -> CalibrationSpec:
    """``spec`` with its step's cap set after validation, as a mutated model would have it."""
    step = spec.steps[0].model_copy(update={"max_parallel_ops": cap})
    return spec.model_copy(update={"steps": [step]})


@pytest.mark.parametrize("cap", [0, 3, 10])
def test_a_manual_coupling_step_with_a_cap_set_after_validation_is_refused(cap: int) -> None:
    capped = _with_cap(_manual("CheckCR", [[["0", "1"]]], two_qubit_step=True), cap)

    with pytest.raises(ValueError, match=f"'a': manual rounds take no max_parallel_ops={cap}"):
        lower_calibration_spec(capped, step_targets={"a": ["0-1"]}, task_registry=REGISTRY)


@pytest.mark.parametrize("cap", [0, -1])
def test_an_automatic_coupling_cap_below_one_is_refused(cap: int) -> None:
    capped = _with_cap(parse(two_qubit("a")), cap)

    with pytest.raises(ValueError, match=f"'a': max_parallel_ops must be >= 1, got {cap}"):
        lower_calibration_spec(capped, step_targets={"a": ["0-1"]}, task_registry=REGISTRY)


# --- Target planners, batching and reused plans ----------------------------------------------

SIX = tuple(str(q) for q in range(6))
LINE_TOPOLOGY = TopologyView(
    qubits=SIX,
    couplings=tuple(
        pair for i in range(5) for pair in ((str(i), str(i + 1)), (str(i + 1), str(i)))
    ),
)
# MUXes of two qubits; the frequency rises with the qubit ID, so a CR runs i -> i + 1.
PAIRED_MUXES = {qid: int(qid) // 2 for qid in SIX}


def six_qubit_planning(**overrides: Any) -> PlanningContext:
    fields: dict[str, Any] = {
        "chip_id": "chip",
        "candidate_qids": frozenset(SIX),
        "topology": LINE_TOPOLOGY,
        "qid_to_mux": PAIRED_MUXES,
        "calibration_state": {
            qid: {FREQ: {"value": 5.0 + int(qid) / 10, "unit": "GHz"}} for qid in SIX
        },
    }
    return PlanningContext(**{**fields, **overrides})


def six_qubits_spec(*steps: dict[str, Any]) -> CalibrationSpec:
    return CalibrationSpec.model_validate(
        {"spec_version": 4, "targets": {"qids": list(SIX)}, "steps": list(steps)}
    )


def cr(step_id: str, **fields: Any) -> dict[str, Any]:
    call = {"name": "CheckCR", "call_id": step_id, "update_calibration_parameters": False}
    return {"type": "TwoQubit", "step_id": step_id, "tasks": [call], **fields}


def scheduled_segment(spec: CalibrationSpec, **kwargs: Any) -> CalibrationSegment:
    [segment] = lower_calibration_spec(spec, task_registry=TASKS, **kwargs)
    assert isinstance(segment, CalibrationSegment)
    return segment


def step_ops(segment: CalibrationSegment, step_id: str) -> list[Any]:
    return [op for op in segment.plan.ops if op.step_id == step_id]


class CountedState(dict[str, Any]):
    """A calibration state that counts how often it is read through."""

    reads = 0

    @override
    def items(self) -> Any:
        self.reads += 1
        return super().items()


class Recorder:
    """Selects every candidate qubit, keeping each request it was asked with."""

    name, supported_kinds = "recorder", frozenset({"one_qubit"})

    def __init__(self) -> None:
        self.requests: list[TargetPlanRequest] = []

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        self.requests.append(request)
        return TargetPlan(tuple(sorted(request.candidate_qids)))


def recorded_requests(state: Mapping[str, Any]) -> list[TargetPlanRequest]:
    """The requests the planner of three steps planned on ``state`` is asked with."""
    steps = [
        {
            "type": "OneQubit",
            "step_id": f"s{index}",
            "scheduler": "recorder",
            "tasks": [{"name": "CheckFreq", "call_id": f"c{index}"}],
        }
        for index in range(3)
    ]
    recorder = Recorder()
    planning = six_qubit_planning(calibration_state=state, planners={"recorder": recorder})
    plan_spec_targets(six_qubits_spec(*steps), planning=planning)
    assert len(recorder.requests) == 3
    return recorder.requests


def test_the_calibration_state_is_copied_once_for_every_planned_step() -> None:
    measured = datetime(2027, 1, 2, tzinfo=UTC)
    fit = {"r2": 0.9}
    value = {"value": 5.0, "unit": "GHz", "calibrated_at": measured, "fit": [1, fit]}
    state = CountedState({"0": {FREQ: value}})

    first, *others = (request.calibration_state for request in recorded_requests(state))

    assert state.reads == 1
    assert all(other is first for other in others)
    # Neither the caller nor a planner can change what the planners see.
    value["value"], fit["r2"], state["1"] = 6.0, 0.1, {}
    assert first == {"0": {FREQ: {**value, "value": 5.0, "fit": (1, {"r2": 0.9})}}}
    seen: Any = first
    for frozen in (seen, seen["0"], seen["0"][FREQ], seen["0"][FREQ]["fit"][1]):
        with pytest.raises(TypeError):
            frozen["value"] = 7.0


def test_an_sdk_without_snapshots_copies_the_calibration_state_for_each_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    older = ModuleType("qdash.plugin_sdk._freeze")
    monkeypatch.setitem(sys.modules, older.__name__, older)
    values = {"value": 5.0}
    state = CountedState({"0": {FREQ: values}})

    first, *others = (request.calibration_state for request in recorded_requests(state))

    values["value"] = 6.0
    assert all(other == first == {"0": {FREQ: {"value": 5.0}}} for other in others)
    assert all(other is not first for other in others)


def test_a_parameter_model_in_the_calibration_state_is_copied_for_each_step() -> None:
    frequency = ParameterModel(value=5.0, unit="GHz")

    seen = [
        request.calibration_state["0"][FREQ]
        for request in recorded_requests({"0": {FREQ: frequency}})
    ]

    seen[0].value = 7.0
    frequency.value = 6.0
    assert [model.value for model in seen] == [7.0, 5.0, 5.0]


def test_a_two_qubit_step_runs_the_couplings_its_cr_planner_selects() -> None:
    spec = six_qubits_spec(cr("cr", execution_mode="auto", scheduler="qubex-cr"))

    segment = scheduled_segment(spec, step_targets={}, planning=six_qubit_planning())

    ops = {op.sites[0]: op for op in step_ops(segment, "cr")}
    assert set(ops) == {"0-1", "1-2", "2-3", "3-4", "4-5"}
    # Intra-MUX couplings rank first, with no barrier between them and the others.
    assert {site for site, op in ops.items() if op.priority == 10} == {"0-1", "2-3", "4-5"}
    assert not any(op.op_id.startswith("barrier") for op in segment.plan.ops)


def test_a_planner_s_strict_rounds_become_the_step_s_rounds() -> None:
    options = {"strict_rounds": True}
    step = {
        "type": "OneQubit",
        "step_id": "rabi",
        "tasks": [{"name": "CheckFreq"}],
        "scheduler": "qubex-local-slot",
        "scheduler_options": options,
    }

    segment = scheduled_segment(
        six_qubits_spec(step), step_targets={"rabi": SIX}, planning=six_qubit_planning()
    )

    # Slot 0 of every MUX, then slot 1, each round after the one before.
    assert [op.op_id for op in segment.plan.ops] == [
        "rabi:CheckFreq@0", "rabi:CheckFreq@2", "rabi:CheckFreq@4", "barrier:1",
        "rabi:CheckFreq@1", "rabi:CheckFreq@3", "rabi:CheckFreq@5",
    ]  # fmt: skip
    hints = {op.sites[0]: op.batch_hint for op in segment.plan.ops if op.sites}
    assert hints == {q: f"slot-{int(q) % 2}" for q in SIX}


def test_a_sequential_step_runs_its_plan_one_target_at_a_time() -> None:
    step = {
        "type": "OneQubit",
        "step_id": "t1",
        "tasks": [{"name": "CheckFreq"}],
        "execution_mode": "sequential",
        "scheduler": "qubex-local-slot",
    }

    segment = scheduled_segment(
        six_qubits_spec(step), step_targets={"t1": SIX[:3]}, planning=six_qubit_planning()
    )

    assert [op.op_id for op in segment.plan.ops] == [
        "t1:CheckFreq@0", "barrier:1", "t1:CheckFreq@2", "barrier:2", "t1:CheckFreq@1",
    ]  # fmt: skip


def test_the_preview_lists_each_step_s_plan_and_why_targets_are_left_out() -> None:
    spec = six_qubits_spec(
        {"type": "OneQubit", "step_id": "freq", "tasks": [{"name": "CheckFreq"}]},
        cr("cr", scheduler="qubex-cr", scheduler_options={"strict_phase_order": True}),
    )
    planning = six_qubit_planning(candidate_qids=frozenset(SIX) - {"5"})

    plans = preview_spec_target_plans(spec, planning=planning, step_targets={"freq": SIX})

    assert list(plans) == ["freq", "cr"]
    # The given qubit that is no longer a candidate is left out, and said so.
    assert plans["freq"].selected_targets == SIX[:5]
    assert plans["freq"].excluded == (ExcludedTarget("5", "qubits ['5'] are no longer candidates"),)
    summary = target_plan_summary(plans["cr"])
    assert summary["selected_targets"] == ["0-1", "2-3", "1-2", "3-4"]
    assert summary["ordering_groups"] == [["0-1", "2-3"], ["1-2", "3-4"]]
    reasons = {entry["target"]: entry["reason"] for entry in summary["excluded"]}
    assert reasons["4-5"] == "qubits ['5'] are not candidate qubits"
    assert reasons["1-0"] == "by measured qubit_frequency, 1-0 runs forward only as 0-1"
    assert summary["metadata"]["planner_name"] == "qubex-cr"
    assert json.loads(json.dumps(summary)) == summary


def test_a_step_reusing_targets_from_runs_its_source_s_couplings() -> None:
    spec = six_qubits_spec(cr("cr", scheduler="qubex-cr"), cr("zx", targets_from="cr"))

    segment = scheduled_segment(spec, step_targets={}, planning=six_qubit_planning())

    sites = [op.sites[0] for op in step_ops(segment, "cr")]
    assert sites and [op.sites[0] for op in step_ops(segment, "zx")] == sites


def test_a_reused_plan_leaves_out_couplings_on_qubits_dropped_since() -> None:
    spec = six_qubits_spec(cr("cr", scheduler="qubex-cr"), cr("zx", targets_from="cr"))
    first = plan_spec_targets(spec, planning=six_qubit_planning())

    later = plan_spec_targets(
        spec,
        planning=six_qubit_planning(candidate_qids=frozenset(SIX) - {"2"}),
        fixed={"cr": first["cr"]},
    )

    assert later["cr"] is first["cr"]
    assert later["zx"].selected_targets == ("0-1", "4-5", "3-4")
    dropped = {e.target: e.reason for e in later["zx"].excluded if "dropped" in e.reason}
    assert dropped == {
        "2-3": "qubits ['2'] were dropped after step 'cr' planned it",
        "1-2": "qubits ['2'] were dropped after step 'cr' planned it",
    }
    assert later["zx"].metadata["targets_from"] == "cr"


class _Batching(FakeBackend):
    """Measures up to ``bound`` qubits in one call; batches the ``auto`` modes unasked."""

    def __init__(self, bound: int, auto: frozenset[BatchMode]) -> None:
        super().__init__()
        self.capability = BatchCapability(
            max_one_qubit_batch=bound, max_two_qubit_batch=1, auto_batch_modes=auto
        )

    @override
    def get_capabilities(self) -> tuple[Any, ...]:
        return (self.capability,)


SIMULTANEOUS: frozenset[BatchMode] = frozenset({"simultaneous"})


@pytest.mark.parametrize(
    ("batch", "backend", "fusable"),
    [
        # Unset: only what the backend batches unasked.
        (None, None, False),
        (None, _Batching(16, frozenset()), False),
        (None, _Batching(1, SIMULTANEOUS), False),
        (None, _Batching(16, frozenset({"session_sequential"})), False),
        (None, _Batching(16, SIMULTANEOUS), True),
        # Never, whatever the backend batches.
        (False, _Batching(16, SIMULTANEOUS), False),
        # Always, up to the bounds.
        (True, None, True),
        (True, _Batching(16, frozenset()), True),
    ],
    ids=[
        "unset-no-capability",
        "unset-nothing-unasked",
        "unset-bound-one",
        "unset-other-mode",
        "unset-auto",
        "false",
        "true-no-capability",
        "true",
    ],
)
def test_a_step_batches_a_call_as_its_batch_field_and_the_backend_say(
    batch: bool | None, backend: FakeBackend | None, fusable: bool
) -> None:
    step: dict[str, Any] = {
        "type": "OneQubit",
        "step_id": "amp",
        "tasks": [{"name": "CheckAmplitude"}],
    }
    if batch is not None:
        step["batch"] = batch

    segment = scheduled_segment(six_qubits_spec(step), step_targets={"amp": SIX}, backend=backend)

    assert {op.fusable for op in segment.plan.ops} == {fusable}


def test_a_call_that_overrides_inputs_never_batches_unasked() -> None:
    call = {"name": "CheckAmplitude", "input": {"qubit_frequency": 5.0}}
    step = {"type": "OneQubit", "step_id": "amp", "tasks": [call]}

    segment = scheduled_segment(
        six_qubits_spec(step), step_targets={"amp": SIX}, backend=_Batching(16, SIMULTANEOUS)
    )

    assert {op.fusable for op in segment.plan.ops} == {False}


def test_a_call_that_refuses_fusion_is_never_batched_unasked() -> None:
    # The backend batches simultaneous runners unasked; the call's own fusable=False holds.
    step = StepPlanInput("amp", ("0", "1"), (TaskCall("CheckAmplitude", fusable=False),))
    plan = plan_from_steps([step], REGISTRY, backend=_Batching(16, SIMULTANEOUS))

    assert {op.fusable for op in plan.ops} == {False}


def test_an_op_s_batch_bound_is_its_task_s_and_its_backend_s() -> None:
    step = {
        "type": "OneQubit",
        "step_id": "amp",
        "tasks": [{"name": "CheckAmplitude"}],
        "batch": True,
    }

    # CheckAmplitude's runner takes up to 64 qubits; the backend allows 16, or none says.
    capped = scheduled_segment(
        six_qubits_spec(step), step_targets={"amp": SIX}, backend=_Batching(16, frozenset())
    )
    free = scheduled_segment(six_qubits_spec(step), step_targets={"amp": SIX})

    assert {op.max_batch_size for op in capped.plan.ops} == {16}
    assert {op.max_batch_size for op in free.plan.ops} == {64}
    assert {op.disjoint_resources for op in capped.plan.ops} == {False}


def test_batch_true_hints_the_targets_into_one_call_and_needs_a_batched_task() -> None:
    batched = {"type": "OneQubit", "step_id": "amp", "tasks": [{"name": "CheckAmplitude"}],
               "batch": True}  # fmt: skip

    segment = scheduled_segment(six_qubits_spec(batched), step_targets={"amp": SIX})

    assert {op.batch_hint for op in segment.plan.ops} == {"batch:amp"}
    single = {**batched, "step_id": "freq", "tasks": [{"name": "CheckFreq"}]}
    with pytest.raises(ValueError, match="batch=true, but CheckFreq has no batch execution"):
        scheduled_segment(six_qubits_spec(single), step_targets={"freq": SIX})


def test_a_step_cap_is_carried_by_its_segment() -> None:
    step = {"type": "OneQubit", "step_id": "amp", "tasks": [{"name": "CheckAmplitude"}],
            "max_parallel_ops": 2}  # fmt: skip

    segment = scheduled_segment(six_qubits_spec(step), step_targets={"amp": SIX})

    assert segment.step_caps == {"amp": 2} and segment.max_concurrency is None


def test_a_scheduled_step_needs_a_planning_context() -> None:
    spec = six_qubits_spec(cr("cr", scheduler="qubex-cr"))

    with pytest.raises(ValueError, match="needs a planning context"):
        lower_calibration_spec(spec, step_targets={"cr": ["0-1"]}, task_registry=TASKS)


# --- No candidate left, manual rounds after a filter, and given targets of a reused plan --


def test_with_no_candidate_left_no_step_runs_any_target() -> None:
    spec = six_qubits_spec(
        {"type": "OneQubit", "step_id": "freq", "tasks": [{"name": "CheckFreq"}]},
        cr("cr", scheduler="qubex-cr"),
        cr("zx", targets_from="cr"),
        cr("ww", targets_from="zx"),
    )
    first = plan_spec_targets(spec, planning=six_qubit_planning(), step_targets={"freq": SIX})
    nobody = six_qubit_planning(candidate_qids=frozenset())

    plans = plan_spec_targets(
        spec, planning=nobody, step_targets={"freq": SIX}, fixed={"cr": first["cr"]}
    )
    fresh = plan_spec_targets(spec, planning=nobody, step_targets={"freq": SIX})

    # The step already committed keeps its plan; nothing else runs a target.
    assert plans["cr"] is first["cr"]
    assert all(plan.selected_targets == () for key, plan in plans.items() if key != "cr")
    assert {e.reason for e in plans["freq"].excluded} == {
        f"qubits ['{q}'] are no longer candidates" for q in SIX
    }
    # A reused plan, and one reused from it, keep none of their source's couplings.
    assert {e.target for e in plans["zx"].excluded} >= set(first["cr"].selected_targets)
    assert {e.target for e in plans["ww"].excluded} >= set(first["cr"].selected_targets)
    # A planner left with no candidate is not asked: every coupling is left out, and why.
    assert fresh["cr"].selected_targets == ()
    assert {e.reason for e in fresh["cr"].excluded} == {"no candidate qubit is left"}
    assert len(fresh["cr"].excluded) == len(LINE_TOPOLOGY.couplings)
    segments = lower_calibration_spec(
        spec, step_targets={"freq": SIX}, planning=nobody, plans=plans, task_registry=REGISTRY
    )
    # The frequency step has no target, and the pairs planned after it a segment of their own.
    assert [s.boundary for s in segments if isinstance(s, CalibrationSegment)] == [
        None, "planning",
    ]  # fmt: skip
    assert [
        {op.step_id for op in s.plan.ops} for s in segments if isinstance(s, CalibrationSegment)
    ] == [set(), {"cr"}]


def test_no_candidate_bound_leaves_every_target_to_the_planner() -> None:
    spec = six_qubits_spec(
        {"type": "OneQubit", "step_id": "freq", "tasks": [{"name": "CheckFreq"}]},
        cr("cr", scheduler="qubex-cr"),
    )

    plans = plan_spec_targets(
        spec, planning=six_qubit_planning(candidate_qids=None), step_targets={"freq": SIX}
    )

    assert plans["freq"].selected_targets == SIX
    assert set(plans["cr"].selected_targets) == {"0-1", "1-2", "2-3", "3-4", "4-5"}


@pytest.mark.parametrize(
    ("step", "dropped"),
    [
        (
            {
                "type": "OneQubit",
                "step_id": "man",
                "tasks": [{"name": "CheckFreq"}],
                "rounds": [["0", "2"], ["4"]],
            },
            "['2', '4']",
        ),
        (cr("man", rounds=[[["0", "1"]], [["2", "3"]]]), "['2']"),
    ],
)
def test_manual_rounds_may_not_run_a_qubit_no_longer_a_candidate(
    step: dict[str, Any], dropped: str
) -> None:
    survivors = frozenset(SIX) - {"2", "4"}
    spec = six_qubits_spec(step)
    targets = {"man": ["0-1", "2-3"] if step["type"] == "TwoQubit" else ["0", "2", "4"]}

    with pytest.raises(ValueError, match=rf"its manual rounds run qubits \{dropped}"):
        lower_calibration_spec(
            spec,
            step_targets=targets,
            task_registry=TASKS,
            planning=six_qubit_planning(candidate_qids=survivors),
        )
    # A step that already ran is not checked again, nor are rounds without a bound.
    lower_calibration_spec(
        spec,
        step_targets=targets,
        task_registry=TASKS,
        planning=six_qubit_planning(candidate_qids=survivors),
        ran=("man",),
    )
    lower_calibration_spec(
        spec,
        step_targets=targets,
        task_registry=TASKS,
        planning=six_qubit_planning(candidate_qids=None),
    )


def test_a_reused_plan_runs_only_the_couplings_its_step_is_given() -> None:
    spec = six_qubits_spec(cr("cr", scheduler="qubex-cr"), cr("zx", targets_from="cr"))
    targets = {"zx": ["0-1", "2-3", "5-4"]}

    plans = preview_spec_target_plans(spec, planning=six_qubit_planning(), step_targets=targets)
    segment = scheduled_segment(spec, step_targets=targets, planning=six_qubit_planning())

    assert plans["zx"].selected_targets == ("0-1", "2-3")
    reasons = {e.target: e.reason for e in plans["zx"].excluded}
    assert reasons["4-5"] == "step 'cr' planned it, but it is not among the step's targets"
    # The preview is what runs.
    assert [op.sites[0] for op in step_ops(segment, "zx")] == ["0-1", "2-3"]


def test_stale_graph_for_mutated_spec_is_not_reused_by_planning_or_lowering() -> None:
    """Passing a stale ``LogicalWorkflowGraph`` for a mutated ``spec`` never trusts the stale
    graph: valid mutations plan/lower with the updated spec, and invalid mutations fail."""
    spec = six_qubits_spec(one_qubit("freq", "CheckFreq"), cr("cr"))
    stale_graph = spec.logical_graph()
    planning = six_qubit_planning()

    # Valid mutation: rename step_id and update targets lookup.
    second = spec.steps[1]
    assert isinstance(second, TwoQubitStep)
    second.step_id = "cr_renamed"
    targets = {"freq": list(SIX), "cr": ["0-1"], "cr_renamed": ["4-5"]}

    plans = plan_spec_targets(spec, planning=planning, step_targets=targets, graph=stale_graph)
    assert set(plans) == {"freq", "cr_renamed"}
    assert plans["cr_renamed"].selected_targets == ("4-5",)

    [segment] = lower_calibration_spec(
        spec,
        step_targets=targets,
        task_registry=TASKS,
        planning=planning,
        graph=stale_graph,
    )
    assert isinstance(segment, CalibrationSegment)
    assert [node.key for node in segment.steps] == ["freq", "cr_renamed"]
    assert [op.sites[0] for op in step_ops(segment, "cr_renamed")] == ["4-5"]

    # Invalid mutation: duplicate step_id must be rejected even with the stale graph passed.
    second.step_id = "freq"
    with pytest.raises(ValueError, match="reuses step_id 'freq'"):
        plan_spec_targets(spec, planning=planning, step_targets=targets, graph=stale_graph)
    with pytest.raises(ValueError, match="reuses step_id 'freq'"):
        lower_calibration_spec(
            spec,
            step_targets=targets,
            task_registry=TASKS,
            planning=planning,
            graph=stale_graph,
        )
