"""The neutral wiring model and the generic scheduler plugins of qdash.plugin_sdk."""

from __future__ import annotations

from types import MappingProxyType

import pytest

from qdash.plugin_sdk import (
    BaseBackend,
    OneQubitScheduleInput,
    OneQubitSchedulerPlugin,
    ResourceConflictOneQubitScheduler,
    ResourceConflictTwoQubitScheduler,
    SchedulePlan,
    TwoQubitScheduleInput,
    TwoQubitSchedulerPlugin,
    WiringIR,
)

# MUX 0 and 1 share a readout module; MUX 2 has its own. Qubits 8 and 9 sit outside every
# MUX and share a drive line.
WIRING = WiringIR(
    qubit_resources={"8": {"drive:line8"}, "9": ["drive:line8"], "10": {"drive:line10"}},
    mux_resources={
        0: {"module:read_out:R0", "module:ctrl:C0"},
        1: {"module:read_out:R0", "module:ctrl:C1"},
        2: {"module:read_out:R2", "module:ctrl:C2"},
    },
    mux_tags={0: {"A"}, 1: {"A"}, 2: {"B"}},
    metadata={"source_format": "test"},
)
QID_TO_MUX = {"0": 0, "1": 0, "4": 1, "5": 1, "6": 2, "7": 2}


def _flatten(rounds: tuple[tuple[str, ...], ...]) -> list[str]:
    return [target for round_ in rounds for target in round_]


def test_wiring_ir_freezes_its_mappings() -> None:
    claims = {"0": {"drive:a"}}
    wiring = WiringIR(qubit_resources=claims)
    claims["0"].add("drive:b")

    assert wiring.qubit_resources == {"0": frozenset({"drive:a"})}
    assert isinstance(wiring.qubit_resources, MappingProxyType)
    assert isinstance(WIRING.mux_tags[0], frozenset)
    with pytest.raises(TypeError):
        wiring.qubit_resources["1"] = frozenset()  # ty: ignore[invalid-assignment]


def test_resources_for_qubit_adds_the_mux_claims() -> None:
    assert WIRING.resources_for_qubit("8") == {"drive:line8"}
    assert WIRING.resources_for_qubit("0") == frozenset()
    assert WIRING.resources_for_qubit("0", 0) == {"module:read_out:R0", "module:ctrl:C0"}
    assert WIRING.resources_for_qubit("8", 99) == {"drive:line8"}


def test_mux_conflict_map_lists_only_muxes_that_share_a_resource() -> None:
    assert WIRING.mux_conflict_map() == {0: {1}, 1: {0}}


def test_qubit_conflict_map_covers_every_requested_qubit() -> None:
    conflicts = WIRING.qubit_conflict_map(["0", "4", "6", "8", "9", "10"], QID_TO_MUX)

    assert conflicts == {
        "0": {"4"},
        "4": {"0"},
        "6": set(),
        "8": {"9"},
        "9": {"8"},
        "10": set(),
    }


def test_qubits_conflict() -> None:
    assert WIRING.qubits_conflict("0", "4", QID_TO_MUX)
    assert not WIRING.qubits_conflict("0", "6", QID_TO_MUX)
    assert not WIRING.qubits_conflict("0", "4")
    assert WIRING.qubits_conflict("8", "9")
    assert not WIRING.qubits_conflict("8", "8")


def test_generic_schedulers_satisfy_the_plugin_protocols() -> None:
    assert isinstance(ResourceConflictOneQubitScheduler(), OneQubitSchedulerPlugin)
    assert isinstance(ResourceConflictTwoQubitScheduler(), TwoQubitSchedulerPlugin)
    assert ResourceConflictOneQubitScheduler.name == "resource-conflict-1q"
    assert ResourceConflictTwoQubitScheduler.name == "resource-conflict-2q"


def test_one_qubit_plan_separates_same_mux_and_shared_resources() -> None:
    request = OneQubitScheduleInput(
        chip_id="chip",
        qids=("0", "1", "4", "5", "6", "7", "8", "9", "10"),
        wiring=WIRING,
        qid_to_mux=QID_TO_MUX,
    )

    plan = ResourceConflictOneQubitScheduler().plan(request)

    assert sorted(_flatten(plan.rounds)) == sorted(request.qids)
    for round_ in plan.rounds:
        for index, left in enumerate(round_):
            for right in round_[index + 1 :]:
                assert left not in QID_TO_MUX or QID_TO_MUX[left] != QID_TO_MUX.get(right)
                assert not WIRING.qubits_conflict(left, right, QID_TO_MUX)
    # MUX 0 and 1 share a module, so their four qubits need four rounds.
    assert len(plan.rounds) == 4
    assert plan.metadata["scheduler"] == "resource-conflict-1q"


def test_one_qubit_plan_is_deterministic() -> None:
    request = OneQubitScheduleInput(
        chip_id="chip", qids=("0", "1", "6", "7"), wiring=WIRING, qid_to_mux=QID_TO_MUX
    )
    scheduler = ResourceConflictOneQubitScheduler()

    assert scheduler.plan(request) == scheduler.plan(request)
    assert scheduler.plan(request).rounds == (("0", "6"), ("1", "7"))


def test_one_qubit_plan_without_wiring_still_serializes_a_mux() -> None:
    request = OneQubitScheduleInput(
        chip_id="chip", qids=("0", "1", "4", "x"), qid_to_mux={"0": 0, "1": 0, "4": 1}
    )

    plan = ResourceConflictOneQubitScheduler().plan(request)

    assert plan.rounds == (("0", "4", "x"), ("1",))


def test_one_qubit_plan_runs_standalone_qubits_alone_and_last() -> None:
    request = OneQubitScheduleInput(
        chip_id="chip",
        qids=("s1", "0", "s2", "6", "0"),
        qid_to_mux=QID_TO_MUX,
        standalone_qids=frozenset({"s1", "s2"}),
    )

    plan = ResourceConflictOneQubitScheduler().plan(request)

    assert plan.rounds == (("0", "6"), ("s1",), ("s2",))
    assert plan.metadata["standalone_qids"] == ("s1", "s2")


def test_one_qubit_plan_of_nothing_is_empty() -> None:
    plan = ResourceConflictOneQubitScheduler().plan(OneQubitScheduleInput(chip_id="c", qids=()))

    assert plan == SchedulePlan(rounds=(), metadata=plan.metadata)


def test_two_qubit_plan_separates_shared_qubits_muxes_and_resources() -> None:
    request = TwoQubitScheduleInput(
        chip_id="chip",
        pairs=("0-6", "6-1", "4-7", "8-10", "9-11"),
        wiring=WIRING,
        qid_to_mux=QID_TO_MUX,
    )

    plan = ResourceConflictTwoQubitScheduler().plan(request)

    assert sorted(_flatten(plan.rounds)) == sorted(request.pairs)
    round_of = {pair: index for index, round_ in enumerate(plan.rounds) for pair in round_}
    # 0-6 and 6-1 share qubit 6; 0-6 and 4-7 sit on MUXes 0 and 1, which share a module and
    # both touch MUX 2; 8-10 and 9-11 share qubit 8's and 9's drive line.
    assert round_of["0-6"] != round_of["6-1"]
    assert round_of["0-6"] != round_of["4-7"]
    assert round_of["8-10"] != round_of["9-11"]
    assert round_of["8-10"] == round_of["0-6"]


def test_two_qubit_plan_without_wiring_parallelizes_disjoint_pairs() -> None:
    request = TwoQubitScheduleInput(
        chip_id="chip", pairs=("0-1", "2-3", "1-2"), standalone_qids=frozenset({"9"})
    )

    plan = ResourceConflictTwoQubitScheduler().plan(request)

    assert plan.rounds == (("0-1", "2-3"), ("1-2",))


def test_two_qubit_plan_runs_pairs_on_standalone_qubits_alone() -> None:
    request = TwoQubitScheduleInput(
        chip_id="chip", pairs=("0-1", "9-2", "3-4"), standalone_qids=frozenset({"9"})
    )

    plan = ResourceConflictTwoQubitScheduler().plan(request)

    assert plan.rounds == (("0-1", "3-4"), ("9-2",))
    assert plan.metadata["standalone_pairs"] == ("9-2",)


@pytest.mark.parametrize("pair", ["0", "0-", "-1", "0-1-2"])
def test_two_qubit_plan_rejects_malformed_coupling_ids(pair: str) -> None:
    request = TwoQubitScheduleInput(chip_id="chip", pairs=(pair,))

    with pytest.raises(ValueError, match="is not of the form"):
        ResourceConflictTwoQubitScheduler().plan(request)


def test_base_backend_describes_no_wiring_ir_or_scheduler_plugins() -> None:
    assert BaseBackend.load_wiring_ir("chip") is None
    assert BaseBackend.default_one_qubit_scheduler_plugin() is None
    assert BaseBackend.default_two_qubit_scheduler_plugin() is None
