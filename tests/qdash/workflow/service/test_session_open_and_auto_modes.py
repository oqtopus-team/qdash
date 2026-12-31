"""``CalibrationSession.open``, targets taken from the first step's rounds, and which steps
get a runtime step."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any

import pytest

from qdash.calibration import (
    CouplingTargets,
    MuxTargets,
    OneQubit,
    QubitTargets,
    TaskCall,
    TwoQubit,
    calibration_spec,
    resolve_targets,
    targets_from_rounds,
)
from qdash.datamodel.calibration_spec import CalibrationSpec, TwoQubitStep, step_manual_rounds
from qdash.datamodel.task_call import TaskCall as WorkerTaskCall
from qdash.workflow.execution import dask_cluster as dask_runner
from qdash.workflow.service import calibration_session as session_module
from qdash.workflow.service import runs
from qdash.workflow.service.calibration_session import CalibrationSession
from qdash.workflow.service.spec_conversion import build_barrier_step, validated_steps
from qdash.workflow.service.steps import BringUp
from qdash.workflow.service.steps import OneQubit as RuntimeOneQubit
from tests.qdash.workflow.context_helpers import grant_all_contexts

T1 = [TaskCall(name="CheckT1")]
CR = [TaskCall(name="CheckCrossResonance")]
# A runtime step takes the worker's task calls.
WORKER_T1 = [WorkerTaskCall(name="CheckT1")]


def test_open_resolves_the_context_and_binds_to_it(monkeypatch: pytest.MonkeyPatch) -> None:
    directory = grant_all_contexts(monkeypatch)

    session = CalibrationSession.open("alice", "chip-1", project_id="project-1")

    assert (session.context.username, session.chip_id) == ("alice", "chip-1")
    assert session.context.project_id == "project-1"
    assert directory.checked == [("alice", "project-1")]


def test_a_run_without_targets_takes_them_from_the_first_step_s_rounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    grant_all_contexts(monkeypatch)
    ran: dict[str, Any] = {}

    def run_calibration(settings: Any, spec: Any, targets: Any) -> tuple[dict[str, Any], Any]:
        ran.update(targets=targets, steps=spec.steps)
        return {}, SimpleNamespace(run_identity={}, run_execution_ids=[])

    monkeypatch.setattr("qdash.repository.initialize.initialize_repository", lambda: None)
    monkeypatch.setattr(runs, "resolve_launch_names", lambda name: (name, None))
    monkeypatch.setattr(runs, "workflow_settings", lambda *args, **kwargs: {})
    monkeypatch.setattr(runs, "run_spec_calibration_with_runtime", run_calibration)
    monkeypatch.setattr(dask_runner, "persistent_dask_cluster", nullcontext)
    session = CalibrationSession.open("alice", "chip-1", project_id="project-1")

    session.run(steps=[OneQubit(tasks=T1, rounds=[["0", "8"], ["1"]])])

    assert ran["targets"].qids == ["0", "8", "1"]
    assert ran["steps"][0].execution_mode == "manual"


@pytest.mark.parametrize(
    ("first", "expected"),
    [
        (OneQubit(tasks=T1, rounds=[["0", "8"], ["1"]]), QubitTargets(["0", "8", "1"])),
        (
            TwoQubit(tasks=CR, rounds=[[("0", "1"), ("4", "5")], [("8", "9")]]),
            CouplingTargets([("0", "1"), ("4", "5"), ("8", "9")]),
        ),
    ],
)
def test_targets_come_from_the_first_step_s_rounds(first: Any, expected: Any) -> None:
    assert session_module._targets_or_rounds(None, validated_steps([first])) == expected


def test_a_first_step_without_rounds_needs_targets() -> None:
    with pytest.raises(ValueError, match="the first step must list rounds"):
        session_module._targets_or_rounds(None, validated_steps([OneQubit(tasks=T1)]))
    with pytest.raises(ValueError, match="no step to take them from"):
        session_module._targets_or_rounds(None, [])
    given = QubitTargets(["5"])
    assert session_module._targets_or_rounds(given, validated_steps([OneQubit(tasks=T1)])) is given


def test_a_spec_without_targets_takes_them_from_the_first_step_s_rounds() -> None:
    written = calibration_spec(steps=[TwoQubit(tasks=CR, rounds=[[("0", "1")], [("4", "5")]])])

    assert written["targets"] == {"pairs": [["0", "1"], ["4", "5"]]}
    [step] = CalibrationSpec.model_validate(written).steps
    assert isinstance(step, TwoQubitStep) and step.execution_mode == "manual"
    with pytest.raises(ValueError, match="lists none"):
        calibration_spec(steps=[OneQubit(tasks=T1)])
    repeated = {"type": "OneQubit", "rounds": [["3", "8"], ["1", "8"]]}
    assert targets_from_rounds(repeated) == QubitTargets(["3", "8", "1"])


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({"mux_ids": [0, 1]}, MuxTargets([0, 1])),
        ({"mux_ids": [0], "exclude_qids": ["2"]}, MuxTargets([0], ["2"])),
        ({"qids": ["0", "1", "2"], "exclude_qids": ["1"]}, QubitTargets(["0", "2"])),
        ({"default": QubitTargets(["4", "5"]), "exclude_qids": ["5"]}, QubitTargets(["4"])),
        ({"default": MuxTargets([3])}, MuxTargets([3])),
        (
            {"default": CouplingTargets([("0", "1"), ("2", "3")]), "exclude_qids": ["2"]},
            CouplingTargets([("0", "1")]),
        ),
    ],
)
def test_resolve_targets_selects_what_the_flow_parameters_say(
    arguments: dict[str, Any], expected: Any
) -> None:
    assert resolve_targets(**arguments) == expected


@pytest.mark.parametrize(
    ("arguments", "problem"),
    [
        ({"mux_ids": [0], "qids": ["0"]}, "not both"),
        ({}, "or a default selection"),
        ({"exclude_qids": ["0"]}, "or a default selection"),
        ({"qids": ["0"], "exclude_qids": ["0"]}, "leaves no qubit"),
    ],
)
def test_resolve_targets_refuses_an_unclear_selection(
    arguments: dict[str, Any], problem: str
) -> None:
    with pytest.raises(ValueError, match=problem):
        resolve_targets(**arguments)


def _spec(*steps: dict[str, Any]) -> CalibrationSpec:
    return CalibrationSpec.model_validate(
        {"spec_version": 3, "targets": {"qids": ["0", "1"]}, "steps": list(steps)}
    )


def test_bring_up_runs_auto_as_its_mux_parallel_default() -> None:
    assert BringUp(execution_mode="auto").execution_mode == "parallel_by_mux"


@pytest.mark.parametrize("mode", ["auto", "manual"])
def test_the_runtime_one_qubit_step_refuses_the_modes_the_scheduler_runs(mode: Any) -> None:
    with pytest.raises(ValueError, match="execution_mode"):
        RuntimeOneQubit(tasks=WORKER_T1, execution_mode=mode)


def test_engine_scheduling_fields_reach_only_the_steps_that_run_as_barriers() -> None:
    one_qubit = {"type": "OneQubit", "tasks": [{"name": "CheckT1"}]}
    two_qubit = {"type": "TwoQubit", "tasks": [{"name": "CheckCrossResonance"}]}
    spec = _spec(
        {"type": "BringUp", "execution_mode": "auto", "batch": True},
        {**one_qubit, "step_id": "batch", "execution_mode": "parallel_batch"},
        {**one_qubit, "execution_mode": "auto", "scheduler": "qubex-local-slot"},
        {**one_qubit, "step_id": "manual", "rounds": [["0"], ["1"]]},
        {**two_qubit, "step_id": "cr", "execution_mode": "auto", "scheduler": "qubex-cr"},
        {**two_qubit, "step_id": "zx", "targets_from": "cr"},
    )
    bring_up, batch, *scheduled = spec.steps

    barrier = build_barrier_step(bring_up)
    assert isinstance(barrier, BringUp) and barrier.execution_mode == "parallel_by_mux"
    barrier = build_barrier_step(batch)
    assert isinstance(barrier, RuntimeOneQubit) and barrier.execution_mode == "parallel_batch"
    for step in scheduled:
        with pytest.raises(ValueError, match="the scheduler runs this step itself"):
            build_barrier_step(step)


def bound_session(monkeypatch: pytest.MonkeyPatch) -> CalibrationSession:
    grant_all_contexts(monkeypatch)
    return CalibrationSession.open("alice", "chip-1", project_id="project-1")


@pytest.mark.parametrize(
    ("steps", "problem"),
    [
        (
            [TwoQubit(step_id="zx", tasks=CR, targets_from="cr")],
            "targets_from 'cr', which is not an earlier step",
        ),
        (
            [
                TwoQubit(step_id="cr", tasks=CR, rounds=[[("0", "1")]]),
                TwoQubit(step_id="zx", tasks=CR, targets_from="cr"),
            ],
            "runs manual rounds and so plans no couplings",
        ),
    ],
)
def test_validate_checks_targets_from_as_the_server_does(
    monkeypatch: pytest.MonkeyPatch, steps: list[Any], problem: str
) -> None:
    session = bound_session(monkeypatch)

    found = session.validate(QubitTargets(["0", "1"]), steps)

    assert not found.valid
    assert problem in found.problems[0]


def test_a_valid_targets_from_passes_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    session = bound_session(monkeypatch)
    steps = [
        TwoQubit(step_id="cr", tasks=CR, scheduler="qubex-cr"),
        TwoQubit(step_id="zx", tasks=CR, targets_from="cr"),
    ]

    assert session.validate(QubitTargets(["0", "1"]), steps).valid


@pytest.mark.parametrize("steps", [{"a": 1}, "OneQubit", b"steps", None, 3])
def test_validate_refuses_steps_that_are_not_a_list(
    monkeypatch: pytest.MonkeyPatch, steps: Any
) -> None:
    session = bound_session(monkeypatch)

    found = session.validate(steps=steps)

    assert not found.valid and "steps must be a list of steps" in found.problems[0]
    with pytest.raises(TypeError, match="steps must be a list of steps"):
        session.run(steps=steps)


@pytest.mark.parametrize("excluded", [[0], [True], ["0", 1]])
def test_resolve_targets_refuses_qubit_ids_that_are_not_strings(excluded: list[Any]) -> None:
    with pytest.raises(TypeError, match="exclude_qids must be qubit IDs"):
        resolve_targets(qids=["0", "1"], exclude_qids=excluded)


@pytest.mark.parametrize(
    "step",
    [
        {"type": "OneQubit", "rounds": ["10"]},
        {"type": "OneQubit", "rounds": "10"},
        {"type": "OneQubit", "rounds": [[0, 1]]},
        {"type": "TwoQubit", "rounds": [["01"]]},
        {"type": "TwoQubit", "rounds": [[("0", "1", "2")]]},
        {"type": "TwoQubit", "rounds": [[("0", 1)]]},
    ],
)
def test_rounds_must_be_lists_of_qubit_ids_or_pairs(step: dict[str, Any]) -> None:
    with pytest.raises(TypeError):
        targets_from_rounds(step)


@pytest.mark.parametrize("position", [0, 1])
def test_a_runtime_step_is_refused_wherever_it_stands(
    monkeypatch: pytest.MonkeyPatch, position: int
) -> None:
    session = bound_session(monkeypatch)
    steps: list[Any] = [TwoQubit(step_id="zx", tasks=CR, targets_from="nowhere")]
    steps.insert(position, RuntimeOneQubit(tasks=WORKER_T1))

    found = session.validate(QubitTargets(["0", "1"]), steps)

    assert not found.valid
    assert "runtime steps ['OneQubit'] have no spec to lower" in found.problems[0]
    # A run refuses the same steps before it connects to anything.
    with pytest.raises(ValueError, match="have no spec to lower"):
        session.run(QubitTargets(["0", "1"]), steps)


def test_a_definition_may_reuse_another_step_s_planned_couplings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = bound_session(monkeypatch)
    steps = [
        TwoQubit(step_id="cr", tasks=CR),
        TwoQubit(step_id="zx", tasks=CR, targets_from="cr"),
    ]

    assert session.validate(QubitTargets(["0", "1"]), steps).valid


@pytest.mark.parametrize(
    "step",
    [
        {"type": "TwoQubit", "rounds": [[{"0", "1"}]]},
        {"type": "TwoQubit", "rounds": [[frozenset({"0", "1"})]]},
        {"type": "TwoQubit", "rounds": [{("0", "1")}]},
        {"type": "OneQubit", "rounds": [{"0", "1"}]},
        {"type": "OneQubit", "rounds": frozenset({("0",)})},
    ],
)
def test_rounds_and_pairs_must_be_ordered(step: dict[str, Any]) -> None:
    # A set's order, and so a pair's direction, would follow the hash seed.
    with pytest.raises(TypeError):
        targets_from_rounds(step)


@pytest.mark.parametrize(
    "build",
    [
        lambda: TwoQubit(tasks=CR, rounds=[[{"0", "1"}]]),
        lambda: TwoQubit(tasks=CR, rounds=[[frozenset({"0", "1"})]]),
        lambda: TwoQubit(tasks=CR, rounds=[{("0", "1")}]),
        lambda: OneQubit(tasks=T1, rounds=[{"0", "1"}]),
        lambda: OneQubit(tasks=T1, rounds={("0",)}),
        lambda: CouplingTargets([{"0", "1"}]),
        lambda: CouplingTargets({("0", "1")}),
    ],
)
def test_definitions_refuse_unordered_rounds_and_pairs(build: Any) -> None:
    # Refused as they are built, before a set could become a pair in hash order.
    with pytest.raises(TypeError, match="must be an ordered list"):
        build()


def test_definitions_keep_ordered_rounds_and_pairs() -> None:
    assert TwoQubit(tasks=CR, rounds=[[("0", "1")], [["4", "5"]]]).to_spec()["rounds"] == [
        [["0", "1"]],
        [["4", "5"]],
    ]
    assert OneQubit(tasks=T1, rounds=(("0",), ["1"])).to_spec()["rounds"] == [["0"], ["1"]]
    assert CouplingTargets([["1", "0"]]).pairs == [("1", "0")]


@pytest.mark.parametrize("pairs", [[{"0", "1"}], {("0", "1")}])
def test_runtime_coupling_targets_refuse_unordered_pairs(pairs: Any) -> None:
    from qdash.workflow.service.targets import CouplingTargets as RuntimeCouplingTargets

    with pytest.raises(TypeError, match="must be an ordered list"):
        RuntimeCouplingTargets(pairs=pairs)


@pytest.mark.parametrize(
    "pairs",
    [
        lambda: zip(["1", "2"], ["0", "3"], strict=True),
        lambda: ((control, target) for control, target in [("1", "0"), ("2", "3")]),
        lambda: [iter(["1", "0"]), iter(["2", "3"])],
    ],
)
def test_coupling_targets_take_ordered_iterators_once(pairs: Any) -> None:
    from qdash.workflow.service.targets import CouplingTargets as RuntimeCouplingTargets

    definition = CouplingTargets(pairs())
    runtime = RuntimeCouplingTargets(pairs=pairs())

    assert definition.pairs == [("1", "0"), ("2", "3")]
    assert [tuple(pair) for pair in runtime.pairs] == [("1", "0"), ("2", "3")]
    # Read once into a list: reading the targets again finds every pair.
    assert runtime.to_qids("chip") == runtime.to_qids("chip") == ["0", "1", "2", "3"]


def test_rounds_take_ordered_iterators_once() -> None:
    pairs = TwoQubit(tasks=CR, rounds=iter([[iter(["1", "0"])], [("4", "5")]]))
    qubits = OneQubit(tasks=T1, rounds=(round_ for round_ in [["0"], ["1"]]))

    assert pairs.to_spec()["rounds"] == [[["1", "0"]], [["4", "5"]]]
    assert qubits.to_spec()["rounds"] == [["0"], ["1"]]


@pytest.mark.parametrize("pair", ["10", b"10"])
def test_a_pair_given_as_a_string_is_not_split_into_its_characters(pair: Any) -> None:
    with pytest.raises(TypeError, match="must be two qubit IDs"):
        TwoQubit(tasks=CR, rounds=[[pair]])


@pytest.mark.parametrize("pairs", [{"a": 1}.keys(), [{"0": 1, "1": 2}.keys()]])
def test_coupling_targets_refuse_dict_views(pairs: Any) -> None:
    from qdash.workflow.service.targets import CouplingTargets as RuntimeCouplingTargets

    with pytest.raises(TypeError, match="must be an ordered list"):
        CouplingTargets(pairs)
    with pytest.raises(TypeError, match="must be an ordered list"):
        RuntimeCouplingTargets(pairs=pairs)


def test_definitions_find_unordered_pairs_inside_other_iterables() -> None:
    with pytest.raises(TypeError, match="must be an ordered list"):
        TwoQubit(tasks=CR, rounds=[{"AB": {"0", "1"}}.values()])
    with pytest.raises(TypeError, match="must be an ordered list"):
        CouplingTargets({"AB": {"0", "1"}}.values())
    assert TwoQubit(tasks=CR, rounds=[{"AB": ("1", "0")}.values()]).to_spec()["rounds"] == [
        [["1", "0"]]
    ]
    assert CouplingTargets({"AB": ("1", "0")}.values()).pairs == [("1", "0")]


class ReadOnce:
    """Rounds that may be read once, as an iterator may."""

    def __init__(self, rounds: list[Any]) -> None:
        self.rounds, self.reads = rounds, 0

    def __iter__(self) -> Any:
        self.reads += 1
        return iter(self.rounds if self.reads == 1 else [])


@pytest.mark.parametrize("targets", [None, CouplingTargets([("1", "0")])])
def test_a_spec_mapping_s_rounds_are_read_once(
    monkeypatch: pytest.MonkeyPatch, targets: Any
) -> None:
    session = bound_session(monkeypatch)
    ran: dict[str, Any] = {}

    def run_calibration(settings: Any, spec: Any, given: Any) -> tuple[dict[str, Any], Any]:
        ran.update(targets=given, steps=spec.steps)
        return {}, SimpleNamespace(run_identity={}, run_execution_ids=[])

    monkeypatch.setattr("qdash.repository.initialize.initialize_repository", lambda: None)
    monkeypatch.setattr(runs, "resolve_launch_names", lambda name: (name, None))
    monkeypatch.setattr(runs, "workflow_settings", lambda *args, **kwargs: {})
    monkeypatch.setattr(runs, "run_spec_calibration_with_runtime", run_calibration)
    monkeypatch.setattr(dask_runner, "persistent_dask_cluster", nullcontext)

    def step(rounds: Any) -> dict[str, Any]:
        return {"type": "TwoQubit", "tasks": [{"name": "CheckCrossResonance"}], "rounds": rounds}

    checked = ReadOnce([[("1", "0")]])
    assert session.validate(targets, [step(checked)]).valid
    assert checked.reads == 1
    for rounds in (ReadOnce([[("1", "0")]]), iter([[("1", "0")]])):
        session.run(targets, [step(rounds)])
        assert step_manual_rounds(ran["steps"][0]) == ("coupling", ((("1", "0"),),))
        assert [tuple(pair) for pair in ran["targets"].pairs] == [("1", "0")]
        if isinstance(rounds, ReadOnce):
            assert rounds.reads == 1


@pytest.mark.parametrize("pair", ["10", b"10"])
def test_runtime_coupling_targets_refuse_a_pair_given_as_a_string(pair: Any) -> None:
    from qdash.workflow.service.targets import CouplingTargets as RuntimeCouplingTargets

    with pytest.raises(TypeError, match="must be two qubit IDs"):
        RuntimeCouplingTargets(pairs=[pair])


@pytest.mark.parametrize(
    "build",
    [
        lambda: TwoQubit(tasks=CR, rounds=[{frozenset({"0", "1"}): 0.9}]),
        lambda: TwoQubit(tasks=CR, rounds=[[{"0": 1, "1": 2}]]),
        lambda: TwoQubit(tasks=CR, rounds={"a": [("0", "1")]}),
        lambda: OneQubit(tasks=T1, rounds=[{"0": 1}]),
        lambda: CouplingTargets({"a": ("0", "1")}),
        lambda: CouplingTargets([{"0": 1, "1": 2}]),
    ],
)
def test_definitions_refuse_mappings_as_rounds_or_pairs(build: Any) -> None:
    # A mapping's keys would be read as the rounds or the qubits of a pair.
    with pytest.raises(TypeError, match="must be an ordered list, not a dict"):
        build()


@pytest.mark.parametrize("pairs", [{"a": ("0", "1")}, [{"0": 1, "1": 2}]])
def test_runtime_coupling_targets_refuse_mappings(pairs: Any) -> None:
    from qdash.workflow.service.targets import CouplingTargets as RuntimeCouplingTargets

    with pytest.raises(TypeError, match="must be an ordered list, not a dict"):
        RuntimeCouplingTargets(pairs=pairs)


def test_a_targets_mapping_of_fields_still_builds() -> None:
    # The model's own fields arrive as a mapping; only the pairs in it must be ordered.
    assert CouplingTargets.model_validate({"pairs": [["1", "0"]]}).pairs == [("1", "0")]
