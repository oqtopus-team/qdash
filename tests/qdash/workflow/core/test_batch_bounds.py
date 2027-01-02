"""The engine bounds each hardware call by its task's ``BatchSpec`` and its backend's capability.

A batch never holds more ops than the backend's profile allows nor more than any of its ops'
own ``max_batch_size``. An op whose runner needs ``disjoint_resources`` (Qubex measures one
qubit per MUX in a call) never shares a call with an op claiming one of its exclusive
resources, while ops without it (a QM program reads several qubits on one feedline) do.
"""

from __future__ import annotations

import pytest

from qdash.plugin_sdk import BatchCapability, WiringIR
from qdash.workflow.core import BatchPolicy, HardwareProfile, Scheduler
from qdash.workflow.core.operation import Device, TaskRun
from qdash.workflow.core.resources import CHIP_SCOPE, Claim
from qdash.workflow.core.scheduler import OpOutcome

from .helpers import op

# MUX 0 holds qubits 0 and 1, MUX 1 qubits 2 and 3.
QID_TO_MUX = {"0": 0, "1": 0, "2": 1, "3": 1}
MUXED = Device.from_wiring_ir(
    WiringIR(
        mux_resources={
            0: {"module:read_out:R0", "module:ctrl:C0"},
            1: {"module:read_out:R1", "module:ctrl:C1"},
        }
    ),
    QID_TO_MUX,
)
# No MUX: each qubit has its own drive port, and qubits 0 and 1 share a feedline input.
FEEDLINE = WiringIR(
    qubit_resources={
        "0": {"con1/1:out", "con1/9:in"},
        "1": {"con1/2:out", "con1/9:in"},
        "2": {"con1/3:out", "con1/8:in"},
    }
)


def _calls(device: Device, ops: list[TaskRun], *, max_batch_size: int = 64) -> list[list[str]]:
    """Run ``ops``; each hardware call's op ids, in dispatch order."""
    engine = Scheduler(device, HardwareProfile("batching", max_batch_size=max_batch_size))
    engine.submit(ops, 0.0)
    calls: list[list[str]] = []
    now, done = 0.0, 0
    while done < len(ops):
        batches = engine.dispatch(BatchPolicy(), now, max_batches=1)
        assert batches, "the engine stalled"
        for batch in batches:
            calls.append(sorted(o.op_id for o in batch.ops))
            now += 1.0
            outcomes = {o.op_id: OpOutcome("succeeded", published={}) for o in batch.ops}
            engine.complete_batch(batch.batch_id, outcomes, now)
            done += len(batch.ops)
    return calls


def test_disjoint_ops_share_a_call_only_across_muxes() -> None:
    ops = [op(f"t@{q}", [q], batch_hint="b", disjoint_resources=True) for q in QID_TO_MUX]

    calls = _calls(MUXED, ops)

    assert calls == [["t@0", "t@2"], ["t@1", "t@3"]]


def test_ops_without_disjoint_resources_share_a_mux_in_one_call() -> None:
    ops = [op(f"t@{q}", [q], batch_hint="b") for q in QID_TO_MUX]

    assert _calls(MUXED, ops) == [["t@0", "t@1", "t@2", "t@3"]]


def test_a_call_holds_no_more_than_its_ops_or_its_profile_allow() -> None:
    bounded = [op(f"t@{q}", [q], batch_hint="b", max_batch_size=3) for q in QID_TO_MUX]
    assert [len(call) for call in _calls(MUXED, bounded)] == [3, 1]

    assert [len(call) for call in _calls(MUXED, bounded, max_batch_size=2)] == [2, 2]

    # The tightest op of a call bounds it, wherever it joins.
    mixed = [
        op(f"t@{q}", [q], batch_hint="b", max_batch_size=bound)
        for q, bound in zip(QID_TO_MUX, (4, 2, 4, 4), strict=True)
    ]
    assert _calls(MUXED, mixed) == [["t@0", "t@1"], ["t@2", "t@3"]]


def test_qubits_outside_every_mux_claim_their_own_resources() -> None:
    device = Device.from_wiring_ir(FEEDLINE, {})

    assert device.claims_for("0", "readout") == frozenset({Claim("con1/1:out"), Claim("con1/9:in")})
    assert device.claims_for("2", "drive") == frozenset({Claim("con1/3:out"), Claim("con1/8:in")})
    # A qubit the wiring does not describe still runs alone on the chip.
    unmapped = device.op_claims(op("u", ["5"]))
    assert Claim(CHIP_SCOPE, mode="exclusive:u") in unmapped


def test_a_feedline_s_qubits_share_one_call_and_wait_for_each_other_alone() -> None:
    device = Device.from_wiring_ir(FEEDLINE, {})

    together = [op(f"t@{q}", [q], batch_hint="b") for q in ("0", "1", "2")]
    assert _calls(device, together) == [["t@0", "t@1", "t@2"]]

    alone = [op(f"t@{q}", [q], fusable=False) for q in ("0", "1", "2")]
    engine = Scheduler(device, HardwareProfile("batching", max_batch_size=64))
    engine.submit(alone, 0.0)
    first = engine.dispatch(BatchPolicy(), 0.0, max_batches=8)
    # Qubits 0 and 1 share the feedline input; qubit 2 runs beside qubit 0.
    assert sorted(o.op_id for batch in first for o in batch.ops) == ["t@0", "t@2"]


@pytest.mark.parametrize(
    "disjoint",
    [(True, False, False), (False, True, False), (False, False, True)],
    ids=["q0-disjoint", "q1-disjoint", "q2-disjoint"],
)
def test_a_batch_with_a_disjoint_op_never_holds_ops_sharing_a_resource(
    disjoint: tuple[bool, bool, bool],
) -> None:
    # Qubits 0 and 1 share MUX 0; qubit 2 is on MUX 1. Whatever order the ops join in, a
    # batch holding an op that needs disjoint resources has no two ops on one MUX.
    ops = [
        op(f"t@{q}", [q], batch_hint="b", disjoint_resources=flag)
        for q, flag in zip(("0", "1", "2"), disjoint, strict=True)
    ]
    flags = {o.op_id: o.disjoint_resources for o in ops}

    calls = _calls(MUXED, ops)

    assert sorted(o for call in calls for o in call) == ["t@0", "t@1", "t@2"]
    for call in calls:
        assert not ({"t@0", "t@1"} <= set(call) and any(flags[o] for o in call)), calls
    assert ["t@0", "t@1", "t@2"] not in calls


def test_each_kind_keeps_the_backend_s_own_bound_whatever_the_plan_allows() -> None:
    profile = HardwareProfile.from_capability(
        BatchCapability(max_one_qubit_batch=1, max_two_qubit_batch=8)
    )
    # Lowered without a backend: each op allows a call of 64.
    qubit = op("q@0", ["0"], max_batch_size=64)
    coupling = op("c@0-2", ["0-2"], max_batch_size=64)

    assert profile.max_batch_size == 8
    assert profile.max_batch_for(qubit) == 1
    assert profile.max_batch_for(coupling) == 8
    ops = [op(f"t@{q}", [q], batch_hint="b", max_batch_size=64) for q in ("0", "2")]
    engine = Scheduler(MUXED, profile)
    engine.submit(ops, 0.0)
    batches = engine.dispatch(BatchPolicy(), 0.0, max_batches=8)
    assert [sorted(o.op_id for o in batch.ops) for batch in batches] == [["t@0"], ["t@2"]]


def test_a_profile_built_by_position_keeps_its_memory_bounds() -> None:
    profile = HardwareProfile("limited", 4, 64, 128)

    assert profile.max_batch_size == 4
    assert profile.memory_mib_per_target == 64
    assert profile.memory_budget_mib == 128
    assert profile.max_one_qubit_batch is None and profile.max_two_qubit_batch is None


@pytest.mark.parametrize("bound", [1.5, float("nan"), True, 0, -1, "2"])
@pytest.mark.parametrize("field_name", ["max_one_qubit_batch", "max_two_qubit_batch"])
def test_a_per_kind_bound_must_be_an_int_of_at_least_one(field_name: str, bound: object) -> None:
    with pytest.raises(ValueError, match=f"{field_name} must be an int of at least 1"):
        HardwareProfile("bad", **{field_name: bound})  # ty: ignore[invalid-argument-type]
