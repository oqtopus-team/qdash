"""A calibration spec lowered into V2 segments, and those segments run across steps."""

from __future__ import annotations

import itertools
import time
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.datamodel.calibration_spec import CalibrationSpec, step_calls
from qdash.workflow.engine.v2_graph import (
    BarrierSegment,
    CalibrationSegment,
    StepExecution,
    lower_calibration_spec,
    lower_logical_graph,
)
from qdash.workflow.v2 import (
    BatchPolicy,
    HardwareProfile,
    StepPlanInput,
    TaskCall,
    plan_from_steps,
)

from ..v2.fakes import FREQ, REGISTRY, CheckCR, CheckFreq, FakeBackend
from .test_v2_bridge import (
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
    from pathlib import Path

    from qdash.plugin_sdk import BaseBackend, RunResult

QUBITS = ["0", "1", "2", "3"]


def parse(*steps: dict[str, Any]) -> CalibrationSpec:
    return CalibrationSpec.model_validate(
        {"spec_version": 3, "targets": {"qids": QUBITS}, "steps": list(steps)}
    )


def one_qubit(step_id: str, task: str, **run: Any) -> dict[str, Any]:
    return {"type": "OneQubit", "step_id": step_id, "tasks": [{"name": task, "run": run}]}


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


def test_barriers_split_a_spec_and_calibration_steps_share_one_plan() -> None:
    segments = lower_calibration_spec(
        PIPELINE, step_targets=PIPELINE_TARGETS, task_registry=REGISTRY, backend=FakeBackend()
    )

    configure, first, metric_filter, second = segments
    assert isinstance(configure, BarrierSegment) and configure.reason == "hardware_mode"
    assert configure.node.key == "configure_all"
    assert isinstance(first, CalibrationSegment) and first.segment_id == "segment-1"
    assert [node.key for node in first.steps] == ["freq", "amp", "cr"]
    assert isinstance(metric_filter, BarrierSegment) and metric_filter.reason == "transform"
    assert metric_filter.node.type == "FilterByMetric"
    assert isinstance(second, CalibrationSegment) and second.segment_id == "segment-2"
    assert [op.op_id for op in second.plan.ops] == ["cr_again:CheckCR@0-1"]

    plan = first.plan
    assert not any(op.is_barrier for op in plan.ops)
    assert len(plan.ops) == 10
    # Cross-step dependencies come from the data alone: amplitude after its own frequency,
    # a coupling after its control's and target's frequencies.
    assert plan.dependencies["amp:CheckAmplitude@2"] == {"freq:CheckFreq@2"}
    assert plan.dependencies["cr:CheckCR@0-1"] == {"freq:CheckFreq@0", "freq:CheckFreq@1"}
    assert plan.dependencies["cr:CheckCR@2-3"] == {"freq:CheckFreq@2", "freq:CheckFreq@3"}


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
    running, _ = session(
        calibration(q0=5.0, q1=5.0, q2=5.0, q3=5.0),
        tmp_path,
        backend=backend,
        device=disjoint_device(),
        **kwargs,
    )
    summary = running.run(segment.plan, execution_record=execution())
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
    spec = parse(one_qubit("s1", "Timed", step=1), one_qubit("s2", "CheckAmplitude"))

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
    spec = parse(one_qubit("s1", "FailsOnZero"), one_qubit("s2", "CheckAmplitude"), two_qubit("cr"))

    running, backend, summary = _run(
        spec, {"s1": QUBITS, "s2": QUBITS, "cr": ["0-1", "2-3"]}, tmp_path
    )

    engine = running.engine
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
            "spec_version": 3,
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


def _capped(spec: CalibrationSpec) -> list[tuple[list[str], int | None]]:
    segments = lower_calibration_spec(
        spec,
        step_targets={"freq": QUBITS, "c": ["0-1", "2-3"], "amp": QUBITS},
        task_registry=REGISTRY,
    )
    assert all(isinstance(s, CalibrationSegment) for s in segments)
    return [
        ([node.key for node in s.steps], s.max_concurrency)
        for s in segments
        if isinstance(s, CalibrationSegment)
    ]


@pytest.mark.parametrize("cap", [1, 2])
def test_an_explicit_two_qubit_cap_gets_a_segment_of_its_own_after_a_round_trip(
    cap: int,
) -> None:
    spec = parse(
        one_qubit("freq", "CheckFreq"),
        {**two_qubit("c"), "max_parallel_ops": cap},
        one_qubit("amp", "CheckAmplitude"),
    )

    for copy in _round_trips(spec):
        assert _capped(copy) == [(["freq"], None), (["c"], cap), (["amp"], None)]


@pytest.mark.parametrize("cap", [None, 10], ids=["unset", "default"])
def test_the_default_two_qubit_cap_is_no_constraint(cap: int | None) -> None:
    spec = parse(
        one_qubit("freq", "CheckFreq"),
        {**two_qubit("c"), "max_parallel_ops": cap},
        one_qubit("amp", "CheckAmplitude"),
    )

    for copy in _round_trips(spec):
        assert _capped(copy) == [(["freq", "c", "amp"], None)]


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
            "tasks": [{"name": "Timed", "run": {"step": 2}}, {"name": "CheckAmplitude"}],
        },
        one_qubit("after", "Timed", step=3),
    )

    _, backend, summary = _run(
        spec, {"before": ["3"], "seq": order, "after": ["3"]}, tmp_path,
        max_workers=2, session_reuse="safe", policy=BatchPolicy(),
        profile=HardwareProfile("fake", max_batch_size=8),
    )  # fmt: skip

    # Eight ops and four barriers: before the step, between its targets, after it.
    assert summary.status_counts == {"succeeded": 12}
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

    assert summary.status_counts == {"succeeded": 5}  # with the barrier between rounds
    first_done = max(_index(backend, "end", 1, qid) for qid in ("0", "2"))
    assert first_done < min(_index(backend, "start", 1, qid) for qid in ("1", "3"))


def test_a_failure_in_a_manual_round_holds_back_only_what_depends_on_it(tmp_path: Path) -> None:
    TASKS["FailsOnZero"] = FailsOnZero
    spec = parse(
        {**one_qubit("a", "FailsOnZero"), "execution_mode": "manual", "rounds": [["0"], ["1"]]},
        one_qubit("amp", "CheckAmplitude"),
    )

    running, _, summary = _run(spec, {"a": ["0", "1"], "amp": ["0", "1"]}, tmp_path)

    engine = running.engine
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

    assert summary.status_counts == {"succeeded": 3}  # with the barrier between rounds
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
        {"type": "BringUp", "step_id": "a", "tasks": [{"name": "CheckFreq"}, {"name": "MuxLevel"}]},
    ],
    ids=["simultaneous", "parallel-batch-workers", "bring-up-batch", "bring-up-mux-level"],
)
def test_a_step_in_a_hardware_mode_is_left_to_the_step_runtime(step: dict[str, Any]) -> None:
    spec = parse(one_qubit("freq", "CheckFreq"), step, one_qubit("amp", "CheckAmplitude"))

    first, hardware, last = lower_calibration_spec(
        spec,
        step_targets={"freq": QUBITS, "amp": QUBITS},
        task_registry={**REGISTRY, "MuxLevel": MuxLevel},
    )

    assert isinstance(hardware, BarrierSegment)
    assert (hardware.node.key, hardware.reason) == ("a", "hardware_mode")
    assert isinstance(first, CalibrationSegment) and [n.key for n in first.steps] == ["freq"]
    assert isinstance(last, CalibrationSegment) and [n.key for n in last.steps] == ["amp"]


def test_a_qubit_level_bring_up_is_scheduled_by_v2() -> None:
    spec = parse({"type": "BringUp", "step_id": "a", "tasks": [{"name": "CheckFreq"}]})

    segment = _segment(spec, {"a": ["0", "1"]})

    assert [op.op_id for op in segment.plan.ops] == ["a:CheckFreq@0", "a:CheckFreq@1"]


def test_a_mixed_pipeline_lowers_without_refusal() -> None:
    spec = parse(
        {"type": "BringUp", "step_id": "bring_up", "tasks": [{"name": "MuxLevel"}]},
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
        ("BarrierSegment", "transform"),
        ("CalibrationSegment", "segment-2"),
    ]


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

    engine = running.engine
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
