"""Calls measured once for a group of targets, on the group's representative."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.workflow.core import (
    BatchPolicy,
    CalibrationPlan,
    HardwareProfile,
    OpOutcome,
    PlanBuilder,
    Scheduler,
    TaskCall,
    TaskSpec,
)
from qdash.workflow.core.policy import PluginPolicy
from qdash.workflow.core.resources import CHIP_SCOPE

from ._sim_crosstalk import DistanceRule
from .helpers import line_device, op

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Mapping, Sequence

    from qdash.plugin_sdk import SchedulingContext, SchedulingOp
    from qdash.workflow.core import Batch
    from qdash.workflow.core.operation import ParamKey

SPECS = {
    "Mux": TaskSpec("Mux", reads=("seed",), writes=("readout",), once_per_group=True),
    "Map": TaskSpec("Map", reads=("readout",), writes=("mapped",), once_per_group=True),
    "Qubit": TaskSpec("Qubit", reads=("readout",), writes=("freq",)),
    "Free": TaskSpec("Free", writes=("free",)),
    "Seed": TaskSpec("Seed", writes=("seed",)),
    "Readout": TaskSpec("Readout", writes=("readout",)),
    "Last": TaskSpec("Last", writes=("last",)),
}
REPRESENTATIVES = {"0": "0", "1": "0", "2": "2", "3": "2"}


def _plan(
    sites: Sequence[str] = ("0", "1"),
    calls: Sequence[TaskCall] = (TaskCall("Mux"), TaskCall("Qubit")),
    *,
    rounds: Sequence[Sequence[str]] | None = None,
) -> CalibrationPlan:
    builder = PlanBuilder("group")
    if rounds is not None:
        builder.add_rounds("s", rounds, calls, representatives=REPRESENTATIVES)
    else:
        builder.add_sites("s", sites, calls, representatives=REPRESENTATIVES)
    return builder.build(SPECS)


class Run:
    """A plan on two groups of two qubits, driven batch by batch."""

    def __init__(
        self, plan: CalibrationPlan, *, failed_inputs: Collection[ParamKey] = (), **options: Any
    ) -> None:
        self.engine = Scheduler(line_device(4), HardwareProfile("p", max_batch_size=2), **options)
        self.now = 0.0
        self.engine.submit(plan.ops, gates=plan.gates, failed_inputs=failed_inputs)

    def start(self) -> list[Batch]:
        return self.engine.dispatch(BatchPolicy(), self.now)

    def end(self, batch: Batch, *, failed: Mapping[str, str] | None = None) -> None:
        """End ``batch``: every op of it succeeds but those ``failed`` names, with why."""
        self.now += 1.0
        bad = failed or {}
        outcomes = {
            o.op_id: OpOutcome("failed", error=bad[o.op_id])
            if o.op_id in bad
            else OpOutcome("succeeded", published=dict.fromkeys(o.writes, 1.0))
            for o in batch.every_op
        }
        self.engine.complete_batch(batch.batch_id, outcomes, self.now)

    def finish(self) -> list[str]:
        """Run the rest, every op succeeding, and return the ops measured, in order."""
        ran: list[str] = []
        while batches := self.start():
            for batch in batches:
                ran.extend(batch.op_ids)
                self.end(batch)
        assert self.engine.is_done
        return ran

    def status(self, *op_ids: str) -> tuple[str, ...]:
        return tuple(self.engine.status(op_id) for op_id in op_ids)


def test_a_group_call_is_one_op_per_target_measured_by_the_representative() -> None:
    plan = _plan()
    assert [(o.op_id, o.measured_by, sorted(o.after)) for o in plan.ops] == [
        ("s:Mux@0", None, []),
        ("s:Mux@1", "s:Mux@0", []),
        ("s:Qubit@0", None, ["s:Mux@0"]),
        ("s:Qubit@1", None, ["s:Mux@1"]),
    ]
    assert plan.ops[1].writes == {("1", "readout")}
    assert plan.ops[0].to_json().get("measured_by") is None


def test_the_representative_goes_first_whatever_the_target_order() -> None:
    plan = _plan(("1", "0"))
    assert [o.op_id for o in plan.ops[:2]] == ["s:Mux@0", "s:Mux@1"]


ALTERNATING = tuple(TaskCall(name) for name in ("Free", "Mux", "Qubit", "Map", "Last"))


def test_each_target_keeps_its_own_order_of_ordinary_and_group_calls() -> None:
    plan = _plan(calls=ALTERNATING)
    for qid in ("0", "1"):
        own = [o for o in plan.ops if o.sites == (qid,)]
        assert [o.task_name for o in own] == [call.name for call in ALTERNATING]
        before = [frozenset[str](), *(frozenset({o.op_id}) for o in own)]
        assert [o.after for o in own] == before[:-1]
    assert Run(plan).finish() == [
        "s:Free@0", "s:Free@1", "s:Mux@0", "s:Qubit@0", "s:Qubit@1", "s:Map@0",
        "s:Last@0", "s:Last@1",
    ]  # fmt: skip


@pytest.mark.parametrize(("failing", "call"), [("s:Free@1", "s:Mux@0"), ("s:Qubit@1", "s:Map@0")])
def test_a_target_stopped_by_an_ordinary_call_takes_no_part_in_the_next_group_call(
    failing: str, call: str
) -> None:
    run = Run(_plan(calls=ALTERNATING))
    measured: dict[str, dict[str, tuple[str, ...]]] = {}
    while batches := run.start():
        for batch in batches:
            measured[batch.op_ids[0]] = dict(batch.fan_out)
            run.end(batch, failed={failing: "no signal"} if failing in batch.op_ids else None)
    assert not any(measured[call].values())
    assert run.status(call.replace("@0", "@1"), "s:Last@1", "s:Last@0") == (
        "skipped", "skipped", "succeeded",
    )  # fmt: skip


def test_one_call_measures_the_group_and_each_target_publishes_its_own() -> None:
    run = Run(_plan())
    (batch,) = run.start()
    assert batch.op_ids == ("s:Mux@0",)
    assert batch.fan_out == {"0": ("1",)}
    assert run.status("s:Mux@0", "s:Mux@1") == ("running", "running")
    # The hardware runs one op, so the in-flight count holds one.
    assert run.engine.in_flight == 1
    run.end(batch)
    assert run.engine.store.value(("1", "readout")) == 1.0
    assert sorted(run.finish()) == ["s:Qubit@0", "s:Qubit@1"]


def test_the_call_claims_every_target_of_its_group() -> None:
    device = line_device(4, mux_size=1)
    engine = Scheduler(device, HardwareProfile("p"))
    engine.submit((*_plan().ops, op("other", ["1"]), op("apart", ["3"])))
    (group,) = engine.dispatch(BatchPolicy(), 0.0, max_batches=1)
    assert group.op_ids == ("s:Mux@0",)
    assert engine.tracker.is_held("qubit:1")
    assert engine.tracker.is_held("drive:1")
    assert [b.op_ids for b in engine.dispatch(BatchPolicy(), 0.0)] == [("apart",)]


def test_an_ambiguous_call_quarantines_the_group_and_ends_every_target_ambiguous() -> None:
    run = Run(_plan())
    (batch,) = run.start()
    run.engine.complete_batch(batch.batch_id, {}, 1.0, ambiguous=True)
    assert run.status("s:Mux@0", "s:Mux@1") == ("ambiguous", "ambiguous")
    assert run.status("s:Qubit@0", "s:Qubit@1") == ("skipped", "skipped")
    assert {"drive:0", "drive:1", "ro:0"} <= run.engine.tracker.quarantined
    assert CHIP_SCOPE not in run.engine.tracker.quarantined


def test_a_target_that_failed_stops_alone() -> None:
    run = Run(_plan())
    (batch,) = run.start()
    run.end(batch, failed={"s:Mux@1": "no fit"})
    assert run.engine.failure_reason("s:Mux@1") == "no fit"
    assert run.finish() == ["s:Qubit@0"]
    assert run.status("s:Qubit@1") == ("skipped",)


def test_a_failed_representative_leaves_the_targets_that_succeeded_running() -> None:
    run = Run(_plan())
    (batch,) = run.start()
    run.end(batch, failed={"s:Mux@0": "no fit"})
    assert run.finish() == ["s:Qubit@1"]


@pytest.mark.parametrize(("on_failure", "ran"), [("stop", []), ("continue", ["s:Free@1"])])
def test_without_an_outcome_of_its_own_a_target_fails_as_the_call_did(
    on_failure: Any, ran: list[str]
) -> None:
    plan = _plan(calls=(TaskCall("Mux", on_failure=on_failure), TaskCall("Free")))
    run = Run(plan)
    (batch,) = run.start()
    run.engine.complete_batch(
        batch.batch_id, {"s:Mux@0": OpOutcome("failed", error="no signal")}, 1.0
    )
    assert run.status("s:Mux@1") == ("failed",)
    assert "no signal" in run.engine.failure_reason("s:Mux@1")
    assert [o for o in run.finish() if o.endswith("@1")] == ran


def test_without_its_representative_the_call_is_left_out_and_later_calls_run() -> None:
    run = Run(_plan(("1",)))
    assert run.status("s:Mux@1") == ("succeeded",)
    assert run.finish() == ["s:Qubit@1"]


def test_the_call_waits_for_the_earlier_ops_of_every_target() -> None:
    builder = PlanBuilder("seeded").add_sites("first", ["1"], [TaskCall("Seed")])
    builder.add_sites("s", ["0", "1"], [TaskCall("Mux")], representatives=REPRESENTATIVES)
    run = Run(builder.build(SPECS))
    (seed,) = run.start()
    assert seed.op_ids == ("first:Seed@1",)
    assert run.engine.unfinished_reason("s:Mux@0") == "waiting for unfinished: s:Mux@1"
    run.end(seed)
    (batch,) = run.start()
    assert batch.fan_out == {"0": ("1",)}


def test_a_target_skipped_before_the_call_is_not_measured_for() -> None:
    builder = PlanBuilder("seeded").add_sites("first", ["1"], [TaskCall("Seed")])
    builder.add_sites("s", ["0", "1"], [TaskCall("Mux")], representatives=REPRESENTATIVES)
    run = Run(builder.build(SPECS))
    (seed,) = run.start()
    run.end(seed, failed={"first:Seed@1": "no signal"})
    assert run.status("s:Mux@1") == ("skipped",)
    (batch,) = run.start()
    assert (batch.op_ids, batch.delegated) == (("s:Mux@0",), ())


def _filtered(
    failing: str,
    *,
    calls: Sequence[TaskCall] = (TaskCall("Mux"), TaskCall("Free")),
    failed_inputs: Collection[ParamKey] = (),
) -> Run:
    builder = PlanBuilder("filtered").add_sites("first", ["0", "1"], [TaskCall("Seed")])
    builder.add_filter("f", kind="status", source_step="first", source_calls=["Seed"])
    builder.add_sites("s", ["0", "1"], calls, representatives=REPRESENTATIVES)
    run = Run(builder.build(SPECS), failed_inputs=failed_inputs)
    for batch in run.start():
        failed = {o: "no signal" for o in batch.op_ids if o.endswith(failing)}
        run.end(batch, failed=failed)
    return run


def test_an_excluded_representative_leaves_the_call_out_without_failing_anyone() -> None:
    run = _filtered("@0")
    assert run.status("s:Mux@0", "s:Mux@1") == ("skipped", "succeeded")
    assert set(run.engine.excluded_ops) == {"s:Mux@0", "s:Free@0"}
    assert run.finish() == ["s:Free@1"]


def test_an_excluded_target_is_not_measured_for() -> None:
    run = _filtered("@1")
    assert set(run.engine.excluded_ops) == {"s:Mux@1", "s:Free@1"}
    (batch,) = run.start()
    assert (batch.op_ids, batch.delegated) == (("s:Mux@0",), ())


def test_canceling_the_batch_keeps_every_target_in_it() -> None:
    run = Run(_plan())
    (batch,) = run.start()
    run.engine.cancel(batch.batch_id, 0.0)
    assert run.status("s:Mux@0", "s:Mux@1") == ("ready", "pending")
    (again,) = run.start()
    assert again.fan_out == {"0": ("1",)}


@pytest.mark.parametrize(("spend_attempt", "attempts"), [(False, 0), (True, 1)])
def test_canceling_the_batch_counts_the_same_attempts_for_every_target(
    attempts: int, *, spend_attempt: bool
) -> None:
    run = Run(_plan())
    (batch,) = run.start()
    run.engine.cancel(batch.batch_id, 0.0, spend_attempt=spend_attempt)
    states = [run.engine.state(op_id) for op_id in ("s:Mux@0", "s:Mux@1")]
    assert [state.attempts for state in states if state is not None] == [attempts, attempts]


def test_a_target_whose_input_is_void_fails_and_the_others_are_measured() -> None:
    run = Run(_plan())
    run.engine.store.commit(("1", "seed"), 1.0, at=0.0)
    run.engine.store.invalidate(("1", "seed"), by="operator")
    (batch,) = run.start()
    assert batch.delegated == ()
    assert run.status("s:Mux@1") == ("failed",)
    assert "no longer valid" in run.engine.failure_reason("s:Mux@1")


def test_an_input_of_the_representative_voided_meanwhile_voids_every_target() -> None:
    run = Run(_plan())
    run.engine.store.commit(("0", "seed"), 1.0, at=0.0)
    (batch,) = run.start()
    run.engine.store.invalidate(("0", "seed"), by="operator")
    run.end(batch)
    assert run.engine.revoked("s:Mux@0")
    assert run.engine.revoked("s:Mux@1")


def test_an_ancestor_of_a_replaced_input_voided_meanwhile_voids_every_target() -> None:
    run = Run(_plan())
    store, origin, seed = run.engine.store, ("0", "origin"), ("0", "seed")
    store.commit(origin, 1.0, at=0.0)
    store.commit(seed, 1.0, at=0.0, dependency_versions={origin: store.version(origin)})
    (batch,) = run.start()
    # The batch is the last to know what its input came from: the store forgot it here.
    store.commit(seed, 2.0, at=0.5)
    store.invalidate(origin, by="operator")
    run.end(batch)
    assert run.status("s:Mux@0", "s:Mux@1") == ("failed", "failed")
    assert run.engine.revoked("s:Mux@0")
    assert run.engine.revoked("s:Mux@1")


def test_an_input_of_another_target_voided_meanwhile_voids_that_target_alone() -> None:
    run = Run(_plan())
    run.engine.store.commit(("1", "seed"), 1.0, at=0.0)
    (batch,) = run.start()
    run.engine.store.invalidate(("1", "seed"), by="operator")
    assert run.engine.batch_inputs_changed(batch.batch_id)
    run.end(batch)
    assert run.status("s:Mux@0", "s:Mux@1") == ("succeeded", "failed")


@pytest.mark.parametrize("rounds", [[["0"], ["1"]], [["1"], ["0"]], [["2", "0"], ["1", "3"]]])
def test_rounds_that_part_a_group_are_refused(rounds: list[list[str]]) -> None:
    with pytest.raises(ValueError, match="in another round than their representative"):
        _plan(rounds=rounds)


def test_rounds_keep_to_their_groups_and_may_part_one_without_a_group_call() -> None:
    plan = _plan(rounds=[["1", "0"], ["2", "3"]])
    assert Run(plan).finish() == [
        "s:Mux@0", "s:Qubit@0", "s:Qubit@1", "s:Mux@2", "s:Qubit@2", "s:Qubit@3",
    ]  # fmt: skip
    plan = _plan(rounds=[["0"], ["1"]], calls=(TaskCall("Free"),))
    assert Run(plan).finish() == ["s:Free@0", "s:Free@1"]


def test_a_group_call_of_two_groups_may_fuse() -> None:
    plan = _plan(("0", "1", "2", "3"), (TaskCall("Mux"),))
    (batch,) = Run(plan).start()
    assert batch.fan_out == {"0": ("1",), "2": ("3",)}


@pytest.mark.parametrize("cap", [{"max_in_flight_ops": 1}, {"step_caps": {"s": 1}}])
def test_caps_count_the_call_once(cap: dict[str, Any]) -> None:
    run = Run(_plan(("0", "1", "2", "3"), (TaskCall("Mux"),)), **cap)
    assert [b.op_ids for b in run.start()] == [("s:Mux@0",)]


@pytest.mark.parametrize(
    ("couplings", "admitted"), [((), False), ((("0", "1"),), True)], ids=["unmeant", "intended"]
)
def test_the_crosstalk_rule_judges_the_targets_of_one_call_against_each_other(
    couplings: tuple[tuple[str, str], ...], *, admitted: bool
) -> None:
    rule = DistanceRule({"Mux": 2}, line_device(4))
    run = Run(_plan(calls=(TaskCall("Mux", intentional_couplings=couplings),)), crosstalk=rule)
    assert [batch.fan_out for batch in run.start()] == ([{"0": ("1",)}] if admitted else [])
    # What was tried leaves nothing behind.
    assert len(list(run.engine.active)) == (2 if admitted else 0)


READS = (TaskCall("Mux"), TaskCall("Qubit"))
FAILED = {("1", "readout")}


def test_a_call_without_its_representative_replaces_no_failed_input() -> None:
    run = Run(_plan(("1",), READS), failed_inputs=FAILED)
    assert run.status("s:Mux@1", "s:Qubit@1") == ("succeeded", "skipped")
    assert run.engine.unmeasured("s:Mux@1")


def test_a_call_whose_representative_a_gate_left_out_replaces_no_failed_input() -> None:
    run = _filtered("@0", calls=READS, failed_inputs=FAILED)
    assert run.status("s:Mux@1", "s:Qubit@1") == ("succeeded", "skipped")


def test_a_later_write_replaces_a_failed_input_nothing_measured() -> None:
    calls = (*READS[:1], TaskCall("Readout"), *READS[1:])
    run = _filtered("@0", calls=calls, failed_inputs=FAILED)
    assert run.finish() == ["s:Readout@1", "s:Qubit@1"]


def _rescanned(*later: TaskCall, excluded: bool, first: TaskCall) -> Run:
    """Target 1's readout is scanned with its representative (``first``), then again without
    it, which a gate excluded or the step leaves out, before the ``later`` calls."""
    builder = PlanBuilder("again").add_sites("test", ["0", "1"], [TaskCall("Free")])
    builder.add_sites("first", ["0", "1"], [first], representatives=REPRESENTATIVES)
    if excluded:
        builder.add_filter("f", kind="status", source_step="test", source_calls=["Free"])
    builder.add_sites(
        "s",
        ["0", "1"] if excluded else ["1"],
        (TaskCall("Mux"), *later),
        representatives=REPRESENTATIVES,
    )
    return Run(builder.build(SPECS))


def _scan_fails_on_1(run: Run, *, refused: bool) -> None:
    """Everything up to the first scan: it fails on target 1, or the store refuses its value,
    and the test call fails on target 0."""
    ended: set[str] = set()
    while "first:Mux@0" not in ended:
        for batch in run.start():
            ended |= set(batch.op_ids)
            failed = {op_id: "no" for op_id in ("test:Free@0",) if op_id in batch.op_ids}
            if "first:Mux@0" not in batch.op_ids:
                run.end(batch, failed=failed)
            elif refused:
                outcomes = {
                    o.op_id: OpOutcome("succeeded", published=dict.fromkeys(o.writes, 1.0))
                    for o in batch.every_op
                }
                commit_many = run.engine.store.commit_many

                def refuse(
                    values: Mapping[Any, Any], commit: Any = commit_many, **kwargs: Any
                ) -> Any:
                    if ("1", "readout") in values:
                        raise ValueError("refused")
                    return commit(values, **kwargs)

                run.engine.store.commit_many = refuse
                run.engine.complete_batch(batch.batch_id, outcomes, run.now)
                run.engine.store.commit_many = commit_many
            else:
                run.end(batch, failed={"first:Mux@1": "no fit"})


@pytest.mark.parametrize("excluded", [True, False], ids=["excluded", "missing"])
@pytest.mark.parametrize("refused", [True, False], ids=["refused", "failed"])
def test_an_unmeasured_call_hides_no_failure_earlier_in_its_plan(
    *, refused: bool, excluded: bool
) -> None:
    # Values the store refused stop the readers whatever the policy.
    first = TaskCall("Mux", on_failure="continue" if refused else "stop")
    run = _rescanned(
        TaskCall("Mux", call_id="third"), TaskCall("Qubit"), excluded=excluded, first=first
    )

    _scan_fails_on_1(run, refused=refused)

    assert run.finish() == []
    assert run.status("s:Mux@1", "s:third@1", "s:Qubit@1") == ("succeeded", "succeeded", "skipped")


@pytest.mark.parametrize("excluded", [True, False], ids=["excluded", "missing"])
@pytest.mark.parametrize("refused", [True, False], ids=["refused", "failed"])
def test_a_write_after_an_unmeasured_call_replaces_the_failure(
    *, refused: bool, excluded: bool
) -> None:
    first = TaskCall("Mux", on_failure="continue" if refused else "stop")
    run = _rescanned(TaskCall("Readout"), TaskCall("Qubit"), excluded=excluded, first=first)

    _scan_fails_on_1(run, refused=refused)

    assert run.finish() == ["s:Readout@1", "s:Qubit@1"]


@pytest.mark.parametrize("excluded", [True, False], ids=["excluded", "missing"])
def test_a_failure_its_call_runs_on_past_stays_passed_after_an_unmeasured_one(
    *, excluded: bool
) -> None:
    first = TaskCall("Mux", on_failure="continue")
    run = _rescanned(TaskCall("Qubit"), excluded=excluded, first=first)

    _scan_fails_on_1(run, refused=False)

    assert run.finish() == ["s:Qubit@1"]


def test_a_measured_share_replaces_a_failed_input() -> None:
    run = Run(_plan(calls=READS), failed_inputs=FAILED)
    assert run.finish() == ["s:Mux@0", "s:Qubit@0", "s:Qubit@1"]


def test_a_group_call_may_only_touch_each_targets_own_parameters() -> None:
    specs = {"Chip": TaskSpec("Chip", writes=("chip.delay",), once_per_group=True)}
    with pytest.raises(ValueError, match="own parameters"):
        PlanBuilder("p").add_sites("s", ["0"], [TaskCall("Chip")]).build(specs)


def test_an_op_measured_by_a_later_one_is_refused() -> None:
    engine = Scheduler(line_device(4), HardwareProfile("p"))
    with pytest.raises(ValueError, match="must come before it"):
        engine.submit((op("b", ["1"], measured_by="a"), op("a", ["0"])))
    with pytest.raises(ValueError, match="cannot be measured by"):
        op("a", ["0"], measured_by="a")


def _read_by(
    kind: str,
    *,
    on_failure: Any = "stop",
    sites: Sequence[str] = ("0", "1"),
    calls: Sequence[TaskCall] | None = None,
) -> Run:
    """A run whose filter ``f`` reads the group call alone, by status or by what it measured."""
    builder = PlanBuilder("read").add_sites(
        "s",
        sites,
        calls or [TaskCall("Mux", on_failure=on_failure)],
        representatives=REPRESENTATIVES,
    )
    metric: dict[str, Any] = {"metric": "readout", "threshold": 6.0} if kind == "metric" else {}
    builder.add_filter(
        "f", kind=cast("Any", kind), source_step="s", source_calls=["Mux"], call_id="Mux", **metric
    )
    return Run(builder.build(SPECS))


def _decided(run: Run) -> dict[str, tuple[str, str]]:
    return {d.target: (d.state, d.reason) for d in run.engine.gate_decisions().values()}


def _measured(batch: Batch, **other: OpOutcome) -> dict[str, OpOutcome]:
    """Every op of ``batch`` measuring a readout of 7.0, but those of the sites ``q<site>``."""
    return {
        o.op_id: other.get(
            f"q{o.sites[0]}",
            OpOutcome("succeeded", dict.fromkeys(o.writes, 7.0), outputs={"readout": 7.0}),
        )
        for o in batch.every_op
    }


BOTH_FILTERS = pytest.mark.parametrize("kind", ["status", "metric"])
KEPT = ("eligible", "")


@BOTH_FILTERS
def test_a_filter_reads_the_result_a_shared_call_found_for_the_target(kind: str) -> None:
    run = _read_by(kind)
    (batch,) = run.start()
    low = OpOutcome("succeeded", {("1", "readout"): 5.0}, outputs={"readout": 5.0})

    run.engine.complete_batch(batch.batch_id, _measured(batch, q1=low), 1.0)

    assert run.status("s:Mux@1") == ("succeeded",) and not run.engine.unmeasured("s:Mux@1")
    # Its own value decides, never its representative's.
    below = ("excluded", "metric readout = 5.0 < threshold 6.0")
    assert _decided(run) == {"0": KEPT, "1": KEPT if kind == "status" else below}


@BOTH_FILTERS
@pytest.mark.parametrize("absent", ["not distributed", "no representative"])
def test_a_filter_finds_no_result_where_a_shared_call_left_none(kind: str, absent: str) -> None:
    run = _read_by(kind, sites=("0", "1") if absent == "not distributed" else ("1",))
    for batch in run.start():
        outcomes = _measured(batch, q1=OpOutcome("delegated"))
        run.engine.complete_batch(batch.batch_id, outcomes, 1.0)

    assert run.status("s:Mux@1") == ("succeeded",) and run.engine.unmeasured("s:Mux@1")
    assert _decided(run)["1"] == ("excluded", "no result for target")


@BOTH_FILTERS
@pytest.mark.parametrize("on_failure", ["stop", "continue"])
def test_a_filter_reads_a_target_s_own_failure_in_a_call_that_succeeded(
    kind: str, on_failure: str
) -> None:
    run = _read_by(kind, on_failure=on_failure)
    (batch,) = run.start()

    failure = OpOutcome("failed", error="no fit")
    run.engine.complete_batch(batch.batch_id, _measured(batch, q1=failure), 1.0)

    assert run.status("s:Mux@0", "s:Mux@1") == ("succeeded", "failed")
    assert _decided(run) == {"0": KEPT, "1": ("excluded", "s:Mux@1 failed")}


@BOTH_FILTERS
def test_a_filter_reads_a_target_whose_result_the_store_refused_as_ambiguous(kind: str) -> None:
    run = _read_by(kind)
    (batch,) = run.start()

    refused = OpOutcome("succeeded", {("1", "readout"): float("nan")}, outputs={"readout": 7.0})
    run.engine.complete_batch(batch.batch_id, _measured(batch, q1=refused), 1.0)

    assert run.status("s:Mux@1") == ("ambiguous",)
    assert _decided(run) == {"0": KEPT, "1": ("excluded", "s:Mux@1 ambiguous")}


@BOTH_FILTERS
@pytest.mark.parametrize("on_failure", ["stop", "continue"])
def test_a_filter_reads_a_failed_shared_call_as_the_failure_of_every_target(
    kind: str, on_failure: str
) -> None:
    run = _read_by(kind, on_failure=on_failure)
    (batch,) = run.start()

    outcomes = {"s:Mux@0": OpOutcome("failed", error="no trigger")}
    run.engine.complete_batch(batch.batch_id, outcomes, 1.0)

    assert run.status("s:Mux@0", "s:Mux@1") == ("failed", "failed")
    assert "no trigger" in run.engine.failure_reason("s:Mux@1")
    assert _decided(run) == {q: ("excluded", f"s:Mux@{q} failed") for q in ("0", "1")}


@BOTH_FILTERS
def test_a_filter_keeps_nobody_a_canceled_or_ambiguous_shared_call_left(kind: str) -> None:
    run = _read_by(kind)
    (batch,) = run.start()
    run.engine.cancel(batch.batch_id, 1.0)
    # Taken back before it measured: nothing is decided until the call ran.
    assert {state for state, _ in _decided(run).values()} == {"pending"}
    (again,) = run.start()
    run.engine.complete_batch(again.batch_id, {}, 2.0, ambiguous=True)

    assert _decided(run) == {q: ("excluded", f"s:Mux@{q} ambiguous") for q in ("0", "1")}


def test_a_filter_on_a_whole_step_goes_on_past_a_call_that_left_no_result() -> None:
    for call_id, kept in ((None, {"1"}), ("Mux", set[str]())):
        builder = PlanBuilder("read").add_sites(
            "s", ["1"], [TaskCall("Mux"), TaskCall("Free")], representatives=REPRESENTATIVES
        )
        builder.add_filter(
            "f", kind="status", source_step="s", source_calls=["Mux", "Free"], call_id=call_id
        )
        run = Run(builder.build(SPECS))
        run.finish()
        assert {q for q, (state, _) in _decided(run).items() if state == "eligible"} == kept


class Breaking:
    """A plugin's policy that proposes the group call and then fails, ``times`` times."""

    name = "breaking"

    def __init__(self, times: int) -> None:
        self.times = times

    def select(
        self, ready: tuple[SchedulingOp, ...], context: SchedulingContext
    ) -> Iterator[SchedulingOp]:
        yield ready[0]
        if self.times > 0:
            self.times -= 1
            raise RuntimeError("the policy broke")


@BOTH_FILTERS
def test_a_policy_that_fails_after_a_proposal_leaves_every_target_as_it_was(kind: str) -> None:
    run = _read_by(kind, calls=(TaskCall("Mux"), TaskCall("Qubit")))
    engine, policy = run.engine, PluginPolicy(Breaking(times=2))
    engine.store.commit(("1", "seed"), 1.0, at=0.0)
    engine.store.invalidate(("1", "seed"), by="operator")
    every_op = [o.op_id for o in engine.ops()]
    before = run.status(*every_op)

    for _ in range(2):
        with pytest.raises(RuntimeError, match="the policy broke"):
            engine.dispatch(policy, 0.0)
        assert run.status(*every_op) == before
        assert {d.state for d in engine.gate_decisions().values()} == {"pending"}
        assert engine.excluded_ops == {} and engine.drain_unsuccessful() == []
        assert engine.in_flight == 0

    # The input is measured again meanwhile, so the next call measures both targets.
    engine.store.commit(("1", "seed"), 2.0, at=0.0)
    (batch,) = engine.dispatch(policy, 0.0)
    assert batch.fan_out == {"0": ("1",)}
    engine.complete_batch(batch.batch_id, _measured(batch), 1.0)
    assert _decided(run) == {"0": KEPT, "1": KEPT}


@BOTH_FILTERS
def test_a_target_left_out_of_a_started_call_fails_once_the_dispatch_is_done(kind: str) -> None:
    run = _read_by(kind)
    engine = run.engine
    engine.store.commit(("1", "seed"), 1.0, at=0.0)
    engine.store.invalidate(("1", "seed"), by="operator")

    (batch,) = engine.dispatch(PluginPolicy(Breaking(times=0)), 0.0)

    assert batch.delegated == ()
    assert run.status("s:Mux@0", "s:Mux@1") == ("running", "failed")
    assert _decided(run)["1"][0] == "excluded"
