"""An engine whose backend session serves one mode for the whole chip at a time."""

from __future__ import annotations

import pytest

from qdash.workflow.v2 import BatchPolicy, Engine
from qdash.workflow.v2.engine import AdmissionError
from qdash.workflow.v2.model import Batch
from qdash.workflow.v2.policy import Context

from .v2_helpers import RandomPolicy, line_device, op, profile


def finish(engine: Engine, batches: list[Batch], t: float) -> None:
    for batch in batches:
        engine.finish_hardware(batch.batch_id, t)
    for started in engine.start_analyses(t):
        outputs = dict.fromkeys(started.writes, 1.0)
        engine.finish_analyze(started.op_id, t, outputs=outputs)
        engine.commit(started.op_id, t)


def dispatch(engine: Engine, t: float) -> list[Batch]:
    return engine.dispatch(BatchPolicy(), t)


def modes(batches: list[Batch]) -> list[str]:
    return sorted({batch.mode for batch in batches})


def engine_of(*, serial: bool, **overrides: object) -> Engine:
    return Engine(line_device(8, mux_size=1), profile(**overrides), serial_modes=serial)


def test_one_dispatch_starts_one_mode_and_holds_the_other_while_it_runs() -> None:
    engine = engine_of(serial=True)
    engine.submit([op("q0", ["0"]), op("cr", ["1"], task="CR", mode="cr"), op("q2", ["2"])], 0.0)

    first = dispatch(engine, 0.0)
    assert modes(first) == ["default"]
    assert sorted(i for b in first for i in b.op_ids) == ["q0", "q2"]
    # The CR op could start next to them, but the session serves the running mode.
    assert dispatch(engine, 0.5) == []

    finish(engine, first, 1.0)
    assert [b.op_ids for b in dispatch(engine, 1.0)] == [("cr",)]


def test_without_serial_modes_modes_run_side_by_side() -> None:
    engine = engine_of(serial=False)
    engine.submit([op("q0", ["0"]), op("cr", ["1"], task="CR", mode="cr")], 0.0)

    assert modes(dispatch(engine, 0.0)) == ["cr", "default"]


def test_a_chain_of_modes_never_waits_on_a_mode_with_nothing_to_run() -> None:
    a, b, c = ("0", "a"), ("0", "b"), ("0", "c")
    engine = engine_of(serial=True)
    engine.submit(
        [
            op("first", ["0"], writes=[a], mode="qubit"),
            op("cr", ["0"], reads=[a], writes=[b], task="CR", mode="cr"),
            op("again", ["0"], reads=[b], writes=[c], task="Again", mode="qubit"),
        ],
        0.0,
    )
    order: list[str] = []
    t = 0.0
    while batches := dispatch(engine, t):
        order += [batch.mode for batch in batches]
        finish(engine, batches, t + 1.0)
        t += 1.0

    assert order == ["qubit", "cr", "qubit"]
    assert engine.is_done


def test_a_slow_qubit_holds_two_qubit_work_until_the_qubit_mode_drains() -> None:
    x = ("1", "x")
    engine = engine_of(serial=True)
    engine.submit(
        [
            op("slow", ["0"]),
            op("fast", ["1"], writes=[x]),
            op("cr", ["2"], task="CR", mode="cr"),
            op("next", ["1"], reads=[x], task="Next"),
        ],
        0.0,
    )
    slow_and_fast = dispatch(engine, 0.0)
    fast = next(b for b in slow_and_fast if "fast" in b.op_ids)
    finish(engine, [fast], 1.0)

    # Qubit mode still runs (the slow op), so its next op starts and the CR op waits.
    next_batch = dispatch(engine, 1.0)
    assert [b.op_ids for b in next_batch] == [("next",)]
    finish(engine, [b for b in slow_and_fast if "slow" in b.op_ids], 2.0)
    assert dispatch(engine, 2.0) == []  # "next" still runs
    assert engine.running_modes() == {"default"}

    finish(engine, next_batch, 3.0)
    assert [b.op_ids for b in dispatch(engine, 3.0)] == [("cr",)]


def test_two_qubit_ops_wait_for_free_capacity_instead_of_starting_half_full() -> None:
    def build(*, serial: bool) -> tuple[Engine, list[Batch]]:
        engine = engine_of(serial=serial, max_batch_size=4, max_acquire_targets=4)
        engine.submit(
            [op("q0", ["0"])] + [op(f"cr{i}", [str(i)], task="CR", mode="cr") for i in range(1, 5)],
            0.0,
        )
        return engine, dispatch(engine, 0.0)

    _, mixed = build(serial=False)
    # Side by side, the CR batch takes only the capacity the qubit op leaves.
    assert sorted(len(b.ops) for b in mixed) == [1, 3]

    engine, first = build(serial=True)
    assert [b.op_ids for b in first] == [("q0",)]
    finish(engine, first, 1.0)
    [full] = dispatch(engine, 1.0)
    assert len(full.ops) == 4 and full.mode == "cr"


@pytest.mark.parametrize("serial", [True, False])
def test_direct_admission_refuses_another_mode_while_one_runs(serial: bool) -> None:
    engine = engine_of(serial=serial)
    qubit, cr = op("q0", ["0"]), op("cr", ["1"], task="CR", mode="cr")
    engine.submit([qubit, cr], 0.0)
    engine.admit(Batch("b1", (qubit,), "default"), 0.0)

    other = Batch("b2", (cr,), "cr")
    assert engine.can_admit(other, 0.0).ok is not serial
    if serial:
        assert engine.can_admit(other, 0.0).reason == "cr: serial_mode"
        with pytest.raises(AdmissionError, match="serial_mode"):
            engine.admit(other, 0.0)
        assert engine.running_modes() == {"default"}


def test_a_selection_cannot_open_a_second_mode_next_to_one_it_placed() -> None:
    engine = engine_of(serial=True)
    qubit, cr = op("q0", ["0"]), op("cr", ["1"], task="CR", mode="cr")
    engine.submit([qubit, cr], 0.0)
    view = Context(engine, 0.0)
    builder = view.begin()

    assert builder.add(qubit)
    assert not builder.add(cr)
    assert not view.can_admit(Batch("b2", (cr,), "cr"))
    engine.rollback()


def test_a_policy_sees_and_places_only_the_modes_on_offer() -> None:
    engine = engine_of(serial=True)
    qubit, cr = op("q0", ["0"]), op("cr", ["1"], task="CR", mode="cr")
    engine.submit([qubit, cr], 0.0)
    view = Context(engine, 0.0, modes=frozenset({"cr"}))

    assert view.ready == (cr,) and view.startable == (cr,)
    assert not view.can_admit(Batch("b1", (qubit,), "default"))
    builder = view.begin()
    assert not builder.add(qubit)
    assert builder.add(cr)
    engine.rollback()


def test_a_random_policy_one_batch_at_a_time_never_stalls_across_modes() -> None:
    engine = engine_of(serial=True)
    engine.submit(
        [op(f"q{i}", [str(i)]) for i in range(4)]
        + [op(f"cr{i}", [str(i)], task="CR", mode="cr") for i in range(4, 8)],
        0.0,
    )
    policy, t = RandomPolicy(1), 0.0
    while not engine.is_done:
        batches = engine.dispatch(policy, t, max_batches=1)
        assert len(batches) == 1
        finish(engine, batches, t + 1.0)
        t += 1.0

    assert engine.counts() == {"committed": 8}
