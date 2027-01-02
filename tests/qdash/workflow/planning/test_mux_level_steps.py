"""MUX-level bring-ups, and calls that measure a MUX's qubits together, in the scheduler's plan."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.calibration_spec import CalibrationSpec
from qdash.plugin_sdk import BatchSpec, RunParameterSpec, TopologyView
from qdash.workflow.core import BatchPolicy, HardwareProfile, OpOutcome, Scheduler, TaskCall
from qdash.workflow.planning import StepPlanInput, plan_from_steps
from qdash.workflow.planning.graph import (
    CalibrationSegment,
    PlanningContext,
    lower_calibration_spec,
)

from ..core.fakes import (
    FREQ,
    REGISTRY,
    AmplitudeRunner,
    CheckAmplitude,
    CheckFreq,
    FakeBackend,
)
from ..core.helpers import line_device

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from qdash.workflow.core import CalibrationPlan

QUBITS = tuple(str(qid) for qid in range(8))
MUXES = MuxMapping.legacy()
DEVICE = line_device(8, mux_size=4)
MUX_LEVEL, MULTIPLEXED = "MuxLevel", "Multiplexed"


class MuxLevel(CheckFreq):
    """Runs once per MUX, on its representative, for every qubit of it."""

    name = MUX_LEVEL
    is_mux_level = True


class MultiplexedRunner(AmplitudeRunner):
    """An amplitude runner whose ``multiplexed`` calls alone gain from a shared one."""

    def __init__(self, *, multiplexed: bool) -> None:
        super().__init__()
        self._multiplexed = multiplexed

    @property
    @override
    def batch_spec(self) -> BatchSpec:
        return BatchSpec(
            max_targets=64,
            mode="simultaneous",
            target_kind="one_qubit",
            grouping="mux" if self._multiplexed else "none",
        )


class Multiplexed(CheckAmplitude):
    """Measures the qubits of a MUX together when ``multiplex_qubits`` asks for it."""

    name = MULTIPLEXED
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "multiplex_qubits": RunParameterSpec(value_type="bool", default=False)
    }

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._runner = MultiplexedRunner(multiplexed=self.run_bool("multiplex_qubits"))


TASKS = {**REGISTRY, MUX_LEVEL: MuxLevel, MULTIPLEXED: Multiplexed}


def bring_up(*names: str, mode: str | None = None, **fields: Any) -> dict[str, Any]:
    step = {"type": "BringUp", "step_id": "bringup", "tasks": [{"name": n} for n in names]}
    return {**step, **({"execution_mode": mode} if mode is not None else {}), **fields}


def lowered(
    *steps: dict[str, Any], qids: Sequence[str] = QUBITS, muxes: MuxMapping = MUXES
) -> list[Any]:
    spec = CalibrationSpec.model_validate(
        {"spec_version": 4, "targets": {"qids": list(qids)}, "steps": list(steps)}
    )
    planning = PlanningContext(
        chip_id="chip",
        candidate_qids=frozenset(qids),
        topology=TopologyView(qubits=QUBITS, couplings=()),
        qid_to_mux=muxes.muxes_of(QUBITS),
        mux_representatives=muxes.representatives_of(QUBITS),
        calibration_state={qid: {FREQ: {"value": 5.0, "unit": "GHz"}} for qid in QUBITS},
    )
    targets = {step["step_id"]: list(qids) for step in steps}
    return list(
        lower_calibration_spec(
            spec,
            step_targets=targets,
            task_registry=TASKS,
            planning=planning,
            backend=FakeBackend(),
        )
    )


def plan_of(*steps: dict[str, Any], **kwargs: Any) -> CalibrationPlan:
    [segment] = lowered(*steps, **kwargs)
    assert isinstance(segment, CalibrationSegment)
    return segment.plan


def measured(plan: CalibrationPlan, *, max_batch_size: int = 1) -> list[list[list[str]]]:
    """Each wave of hardware calls: what every call of it ran, as ``task@sites``."""
    engine = Scheduler(DEVICE, HardwareProfile("p", max_batch_size=max_batch_size))
    engine.submit(plan.ops, gates=plan.gates)
    waves: list[list[list[str]]] = []
    now = 0.0
    while batches := engine.dispatch(BatchPolicy(), now):
        waves.append([[f"{op.task_name}@{op.sites[0]}" for op in b.ops] for b in batches])
        now += 1.0
        for batch in batches:
            outcomes = {
                op.op_id: OpOutcome("succeeded", published=dict.fromkeys(op.writes, 1.0))
                for op in batch.every_op
            }
            engine.complete_batch(batch.batch_id, outcomes, now)
    return waves


@pytest.mark.parametrize("mode", [None, "parallel_by_mux", "parallel_by_round", "auto"])
def test_a_mux_level_bring_up_shares_the_plan_of_the_steps_after_it(mode: str | None) -> None:
    policy = {"scheduling_policy": "wavefront"}
    after = {"type": "OneQubit", "step_id": "amp", "tasks": [{"name": "CheckAmplitude"}], **policy}

    plan = plan_of(bring_up(MUX_LEVEL, "CheckFreq", mode=mode, **policy), after)

    shared = {op.sites[0]: op.measured_by for op in plan.ops if op.task_name == MUX_LEVEL}
    assert shared == {
        qid: None if qid in ("0", "4") else f"bringup:{MUX_LEVEL}@{'0' if int(qid) < 4 else '4'}"
        for qid in QUBITS
    }
    # Every member still has its own share of the call: its writes and its later calls.
    assert [op.sites[0] for op in plan.ops if op.task_name == "CheckFreq"] == list(QUBITS)
    assert measured(plan)[0] == [[f"{MUX_LEVEL}@0"], [f"{MUX_LEVEL}@4"]]


def test_a_sequential_bring_up_measures_one_qubit_at_a_time() -> None:
    waves = measured(plan_of(bring_up(MUX_LEVEL, "CheckFreq", mode="sequential")))

    assert [len(wave) for wave in waves] == [1] * 10
    assert waves[0] == [[f"{MUX_LEVEL}@0"]]
    assert sum(call == [f"{MUX_LEVEL}@4"] for wave in waves for call in wave) == 1


def test_a_sequential_bring_up_goes_qubit_by_qubit_around_each_mux_level_call() -> None:
    step = bring_up("CheckFreq", MUX_LEVEL, "CheckAmplitude", mode="sequential")

    waves = measured(plan_of(step, qids=["1", "0", "4", "5"]), max_batch_size=16)

    assert [call for wave in waves for call in wave] == [
        [op]
        for first, second in (("0", "1"), ("4", "5"))
        for op in (
            f"CheckFreq@{first}",
            f"CheckFreq@{second}",
            f"{MUX_LEVEL}@{first}",
            f"CheckAmplitude@{first}",
            f"CheckAmplitude@{second}",
        )
    ]
    assert {len(wave) for wave in waves} == {1}


def test_rounds_may_not_part_a_mux_from_its_representative() -> None:
    calls = (TaskCall("CheckFreq"), TaskCall(MUX_LEVEL))

    def planned(*rounds: tuple[str, ...]) -> CalibrationPlan:
        qids = tuple(qid for round_ in rounds for qid in round_)
        representatives = MUXES.representatives_of(qids)
        step = StepPlanInput("s", qids, calls, rounds=rounds, representatives=representatives)
        return plan_from_steps([step], TASKS)

    with pytest.raises(ValueError, match=r"runs \['1'\] in another round"):
        planned(("0", "4"), ("1", "5"))
    assert measured(planned(("5", "4"), ("0", "1")))[0] == [["CheckFreq@4"]]


def test_an_explicit_mapping_decides_the_representative() -> None:
    muxes = MuxMapping.from_groups({9: ("3", "1", "0", "2"), 4: ("7", "6", "5", "4")})

    plan = plan_of(bring_up(MUX_LEVEL), muxes=muxes)

    assert [op.sites[0] for op in plan.ops if op.measured_by is None] == ["3", "7"]


def test_without_its_representative_a_mux_skips_the_mux_level_call() -> None:
    plan = plan_of(bring_up(MUX_LEVEL, "CheckFreq"), qids=["1", "2", "4", "5"])

    calls = [call for wave in measured(plan) for call in wave]
    assert [call for call in calls if call[0].startswith(MUX_LEVEL)] == [[f"{MUX_LEVEL}@4"]]
    assert sorted(call for call in calls if not call[0].startswith(MUX_LEVEL)) == [
        [f"CheckFreq@{qid}"] for qid in ("1", "2", "4", "5")
    ]


def test_a_mux_level_call_on_a_qubit_in_no_mux_is_refused() -> None:
    step = StepPlanInput("s", ("0", "20"), (TaskCall(MUX_LEVEL),), representatives={"0": "0"})

    with pytest.raises(ValueError, match=r"MuxLevel cannot run on \['20'\].*in no MUX"):
        plan_from_steps([step], TASKS)


def test_the_resonator_order_of_a_bring_up_reaches_the_representative_s_op() -> None:
    import qdash_qubex.tasks  # noqa: F401 - registers the qubex tasks
    from qdash.workflow.calibtasks.loader import backend_tasks

    call = {
        "name": "CheckResonatorSpectroscopy",
        "run": {"resonator_assignment_order": [0, 3, 1, 2]},
    }
    spec = CalibrationSpec.model_validate(
        {
            "spec_version": 4,
            "targets": {"qids": ["0", "1"]},
            "steps": [bring_up(tasks=[call])],
        }
    )
    [segment] = lower_calibration_spec(
        spec,
        task_registry=backend_tasks("qubex"),
        step_targets={"bringup": ["0", "1"]},
        planning=PlanningContext(
            chip_id="chip",
            candidate_qids=frozenset({"0", "1"}),
            topology=TopologyView(qubits=("0", "1"), couplings=()),
            mux_representatives={"0": "0", "1": "0"},
        ),
    )

    assert isinstance(segment, CalibrationSegment)
    [representative] = [op for op in segment.plan.ops if op.measured_by is None]
    order = representative.run_params["resonator_assignment_order"]
    assert list(order["value"]) == [0, 3, 1, 2]


def multiplexed(
    multiplex: bool | None, *, inputs: Mapping[str, Any] | None = None, **fields: Any
) -> dict[str, Any]:
    run = {} if multiplex is None else {"multiplex_qubits": multiplex}
    call = {"name": MULTIPLEXED, "run": run, **({"input": inputs} if inputs is not None else {})}
    return {**bring_up(**fields), "tasks": [call]}


@pytest.mark.parametrize("mode", [None, "parallel_by_round", "auto"])
def test_a_multiplexed_call_measures_each_mux_in_one_call(mode: str | None) -> None:
    plan = plan_of(multiplexed(True, mode=mode))

    waves = measured(plan, max_batch_size=16)

    assert sorted(call for wave in waves for call in wave) == [
        [f"{MULTIPLEXED}@{qid}" for qid in mux] for mux in (QUBITS[:4], QUBITS[4:])
    ]


@pytest.mark.parametrize(
    "step",
    [
        multiplexed(None),
        multiplexed(False),
        multiplexed(True, inputs={"qubit_frequency": 5.0}),
        multiplexed(True, mode="sequential"),
    ],
    ids=["unset", "off", "overrides-an-input", "sequential"],
)
def test_other_calls_of_the_task_measure_one_qubit_each(step: dict[str, Any]) -> None:
    waves = measured(plan_of(step), max_batch_size=16)

    assert sorted(call for wave in waves for call in wave) == [
        [f"{MULTIPLEXED}@{qid}"] for qid in QUBITS
    ]


@pytest.mark.parametrize(
    ("batch", "multiplex", "calls"),
    [(True, True, 1), (True, False, 8), (False, True, 8), (None, True, 2)],
)
def test_a_step_s_batch_field_decides_how_far_a_multiplexed_call_batches(
    batch: bool | None, multiplex: bool, calls: int
) -> None:
    call = {"name": MULTIPLEXED, "run": {"multiplex_qubits": multiplex}}
    step: dict[str, Any] = {"type": "OneQubit", "step_id": "amp", "tasks": [call]}
    if batch is not None:
        step["batch"] = batch

    waves = measured(plan_of(step), max_batch_size=16)

    assert sum(len(wave) for wave in waves) == calls


def test_the_qubits_of_a_mux_stay_together_through_consecutive_multiplexed_calls() -> None:
    """The shape of bringupv2: the members start together after the MUX-level call."""
    run = {"multiplex_qubits": True}
    calls = [
        {"name": MUX_LEVEL},
        {"name": MULTIPLEXED, "call_id": "coarse", "run": run},
        {"name": MULTIPLEXED, "call_id": "fine", "run": run},
    ]

    waves = measured(plan_of(bring_up(tasks=calls), qids=QUBITS[:4]), max_batch_size=16)

    together = [f"{MULTIPLEXED}@{qid}" for qid in QUBITS[:4]]
    assert waves == [[[f"{MUX_LEVEL}@0"]], [together], [together]]
