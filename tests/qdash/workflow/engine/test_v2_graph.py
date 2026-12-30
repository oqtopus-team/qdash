"""A calibration spec lowered into V2 segments, and those segments run across steps."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from typing_extensions import override

from qdash.datamodel.calibration_spec import CalibrationSpec, step_calls
from qdash.workflow.engine.v2_graph import (
    BarrierSegment,
    CalibrationSegment,
    lower_calibration_spec,
    lower_logical_graph,
)
from qdash.workflow.v2 import BatchPolicy, HardwareProfile, TaskCall

from ..v2.test_runner import FREQ, REGISTRY, CheckFreq, FakeBackend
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

    assert summary.status_counts == {"committed": 4}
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

    assert summary.status_counts == {"committed": 8}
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
        "s1:FailsOnZero@1": "committed",
        "s1:FailsOnZero@2": "committed",
        "s1:FailsOnZero@3": "committed",
        "s2:CheckAmplitude@0": "blocked",
        "s2:CheckAmplitude@1": "committed",
        "s2:CheckAmplitude@2": "committed",
        "s2:CheckAmplitude@3": "committed",
        "cr:CheckCR@0-1": "blocked",
        "cr:CheckCR@2-3": "committed",
    }
    assert ("run", "CheckCR", "2-3") in backend.events
    assert ("run", "CheckCR", "0-1") not in backend.events
    assert summary.status_counts == {"committed": 7, "failed": 1, "blocked": 2}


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

    assert summary.status_counts == {"committed": 2} and summary.batches_executed == 2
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

    assert summary.status_counts == {"committed": 3}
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


@pytest.mark.parametrize(
    ("step", "fixed"),
    [
        ({**one_qubit("a", "CheckFreq"), "execution_mode": "sequential"}, "'sequential'"),
        (
            {
                **one_qubit("a", "CheckFreq"),
                "execution_mode": "manual",
                "rounds": [["0", "2"], ["1", "3"]],
            },
            "execution_mode='manual', rounds",
        ),
        (
            {
                **one_qubit("a", "CheckFreq"),
                "execution_mode": "parallel_batch",
                "max_parallel_workers": 2,
            },
            "max_parallel_workers=2",
        ),
        (
            {**two_qubit("a"), "execution_mode": "manual", "rounds": [[["0", "1"]], [["2", "3"]]]},
            "execution_mode='manual', rounds",
        ),
        ({**two_qubit("a"), "max_parallel_ops": 2}, "max_parallel_ops=2"),
    ],
    ids=["sequential", "manual-rounds", "batch-workers", "2q-manual-rounds", "2q-max-ops"],
)
def test_a_step_fixing_its_own_execution_is_refused(step: dict[str, Any], fixed: str) -> None:
    targets = ["0-1", "2-3"] if step["type"] == "TwoQubit" else QUBITS

    with pytest.raises(ValueError, match=f"step 'a' sets .*{fixed}.*V2 scheduling does not keep"):
        lower_calibration_spec(parse(step), step_targets={"a": targets}, task_registry=TASKS)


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

    assert summary.status_counts == {"failed": 1, "committed": 1}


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

    assert summary.status_counts == {"committed": 1}
    assert "amplitude" not in stored(store, "0")
    assert running.store.current(("0", "amplitude")) is None


@pytest.mark.parametrize("default", [1.0, {"value": 1.0}], ids=["plain", "declared"])
def test_a_direct_run_default_applies_whatever_its_form(tmp_path: Path, default: Any) -> None:
    store = calibration(q0=5.0)
    running, history = session(store, tmp_path)
    plan = plan_of(("f", ["0"], [TaskCall("CheckFreq", run_defaults={"detuning": default})]))

    summary = running.run(plan, execution_record=execution())

    assert summary.status_counts == {"committed": 1}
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


@pytest.mark.parametrize("cap", [1, 2])
def test_an_explicit_two_qubit_cap_is_refused_after_a_round_trip(cap: int) -> None:
    for copy in _round_trips(parse({**two_qubit("c"), "max_parallel_ops": cap})):
        with pytest.raises(ValueError, match=f"max_parallel_ops={cap}"):
            _lowered(copy)
