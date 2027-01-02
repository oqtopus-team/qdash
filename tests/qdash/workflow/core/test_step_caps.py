"""A step cap is an internal resource, apart from every hardware resource.

Each op of a capped step claims one of its step's internal ``count`` resource. A wiring
resource of the same name stays the hardware resource it is: the op claims both, so the
hardware exclusion and the step cap hold together.
"""

from __future__ import annotations

from qdash.plugin_sdk import WiringIR
from qdash.workflow.core import BatchPolicy, HardwareProfile, Scheduler
from qdash.workflow.core.operation import Device
from qdash.workflow.core.scheduler import OpOutcome

from .helpers import op

# MUX 0 holds qubits 0 and 1, MUX 1 qubits 2 and 3, MUX 2 qubits 4 and 5.
QID_TO_MUX = {str(qid): qid // 2 for qid in range(6)}


def _device(shared: str) -> Device:
    """MUXes 0 and 1 share the exclusive resource ``shared``; MUX 2 has its own."""
    ir = WiringIR(
        mux_resources={0: {shared, "readout:0"}, 1: {shared, "readout:1"}, 2: {"readout:2"}}
    )
    return Device.from_wiring_ir(ir, QID_TO_MUX)


def _claimed(engine: Scheduler, op_id: str) -> set[str]:
    """The resources op ``op_id`` claims."""
    state = engine.state(op_id)
    assert state is not None
    return {claim.resource for claim in state.info.claims}


def _running_at_once(engine: Scheduler, count: int) -> list[set[str]]:
    """Run ``count`` ops, never completing one before the engine stops admitting; each
    dispatch's admitted ops."""
    rounds: list[set[str]] = []
    now, done = 0.0, 0
    while done < count:
        batches = engine.dispatch(BatchPolicy(), now, max_batches=8)
        assert batches, "the engine stalled"
        rounds.append({o.op_id for batch in batches for o in batch.ops})
        for batch in batches:
            now += 1.0
            outcomes = {o.op_id: OpOutcome("succeeded", published={}) for o in batch.ops}
            engine.complete_batch(batch.batch_id, outcomes, now)
            done += len(batch.ops)
    return rounds


def test_a_wiring_resource_named_like_a_step_cap_keeps_its_hardware_exclusion() -> None:
    device = _device("step-cap:cr")
    ops = [op(f"cr@{qid}", [qid], step="cr", fusable=False) for qid in ("0", "2", "4")]
    engine = Scheduler(device, HardwareProfile("fake"), step_caps={"cr": 10})
    engine.submit(ops, 0.0)

    rounds = _running_at_once(engine, 3)

    # 0 and 2 share the exclusive "step-cap:cr" of MUXes 0 and 1: never at once, though
    # the cap of ten would allow it; 4 runs beside either.
    assert all(not {"cr@0", "cr@2"} <= admitted for admitted in rounds)
    assert rounds[0] == {"cr@0", "cr@4"}
    assert engine.tracker.spec("step-cap:cr").kind == "exclusive"
    assert engine.counts() == {"succeeded": 3}


def test_the_step_cap_holds_beside_a_wiring_resource_of_its_name() -> None:
    device = _device("step-cap:cr")
    ops = [op(f"cr@{qid}", [qid], step="cr", fusable=False) for qid in ("0", "4")]
    engine = Scheduler(device, HardwareProfile("fake"), step_caps={"cr": 1})
    engine.submit(ops, 0.0)

    rounds = _running_at_once(engine, 2)

    # 0 and 4 share no hardware, but the step runs one op at a time.
    assert rounds == [{"cr@0"}, {"cr@4"}] or rounds == [{"cr@4"}, {"cr@0"}]
    claimed = _claimed(engine, "cr@0")
    caps = sorted(name for name in claimed if name.startswith("step-cap:cr#"))
    assert "step-cap:cr" in claimed and len(caps) == 1
    assert engine.tracker.spec(caps[0]).kind == "count"


def test_an_uncapped_step_claims_no_step_cap() -> None:
    engine = Scheduler(_device("readout:shared"), HardwareProfile("fake"), step_caps={"cr": 1})
    other = op("amp@0", ["0"], step="amp")
    engine.submit([other], 0.0)

    claimed = _claimed(engine, "amp@0")
    assert not [name for name in claimed if name.startswith("step-cap:")]
