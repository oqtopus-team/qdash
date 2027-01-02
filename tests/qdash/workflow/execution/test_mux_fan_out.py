"""A MUX-level call runs once, on its MUX's representative, for every selected qubit of it."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.task import TaskStatusModel
from qdash.repository.calibration_state import (
    CalibrationTarget,
    CalibrationWriteOptions,
)
from qdash.workflow.core import HardwareProfile, TaskCall
from qdash.workflow.execution.session import QUARANTINE_NOTE_KEY
from qdash.workflow.planning import FilterPlanInput, StepPlanInput, plan_from_steps

from ..core.fakes import FREQ, READOUT, MuxScan, ReadsReadout
from ..core.helpers import line_device
from .test_session import (
    CHIP,
    PROJECT,
    TASKS,
    DeviceLost,
    Recording,
    calibration,
    execution,
    session,
    stored,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

    from qdash.workflow.execution.session import ExecutionSession, RunSummary

    from .test_session import History

QUBITS = ("0", "1", "2", "3")
ONE_MUX = MuxMapping.from_groups({0: QUBITS})
TWO_MUXES = MuxMapping.from_groups({0: ("0", "1"), 1: ("2", "3")})
SCAN, NEXT = "scan", "next"
CALLS = (TaskCall("MuxScan", call_id=SCAN), TaskCall("ReadsReadout", call_id=NEXT))


@pytest.fixture(autouse=True)
def _scans(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for task in (MuxScan, ReadsReadout):
        monkeypatch.setitem(TASKS, task.name, task)
    yield
    MuxScan.REJECTS, MuxScan.MEANWHILE = set(), None


class Lab:
    """One bring-up step on fake hardware, and what it stored."""

    def __init__(self, root: Path, muxes: MuxMapping = ONE_MUX) -> None:
        self.store = calibration(q0=5.0, q1=5.0, q2=5.0, q3=5.0)
        self.backend, self.muxes = Recording(), muxes
        self.running, self.history = self._session(root)
        self.record = execution()

    def _session(self, root: Path) -> tuple[ExecutionSession, History]:
        return session(
            self.store,
            root,
            backend=self.backend,
            device=line_device(4, mux_size=4 // len(self.muxes.mux_ids)),
            mux_mapping=self.muxes,
            profile=HardwareProfile("fake", max_batch_size=4),
            session_reuse="safe",
        )

    def run(
        self,
        calls: Sequence[TaskCall] = CALLS,
        *,
        qids: Sequence[str] = QUBITS,
        batch: bool | None = None,
        filters: Sequence[FilterPlanInput] = (),
    ) -> RunSummary:
        step = StepPlanInput(
            "bringup",
            tuple(qids),
            tuple(calls),
            batch=batch,
            representatives=self.muxes.representatives_of(qids),
        )
        plan = plan_from_steps([step, *filters], TASKS, backend=self.backend)
        return self.running.run(plan, execution_record=self.record)

    def scans(self) -> list[tuple[Any, ...]]:
        """Each scan: how it ran, on which qubit(s), and the qubits of each MUX it may drive."""
        return [(e[0], *e[2:]) for e in self.backend.events if len(e) > 1 and e[1] == "MuxScan"]

    def readout(self, qid: str) -> float | None:
        entry = stored(self.store, qid).get(READOUT)
        return None if entry is None else float(entry["value"])


def ended(summary: RunSummary, call_id: str) -> dict[str, tuple[str, bool]]:
    """Each qubit's status at ``call_id``, and whether another qubit's run stands for it."""
    return {
        op.site: (op.status, op.delegated) for op in summary.op_results if op.call_id == call_id
    }


def error(summary: RunSummary, call_id: str, qid: str) -> str:
    return next(o.error for o in summary.op_results if (o.call_id, o.site) == (call_id, qid))


def continuing(call: TaskCall) -> TaskCall:
    return TaskCall(call.name, call_id=call.call_id, on_failure="continue")


OWN, SHARED = ("succeeded", False), ("succeeded", True)


def test_one_scan_publishes_each_qubit_s_own_value_for_its_later_calls(tmp_path: Path) -> None:
    lab = Lab(tmp_path)

    summary = lab.run()

    assert lab.scans() == [("run", "0", {"0": ["0", "1", "2", "3"]})]
    assert ended(summary, SCAN) == {"0": OWN, "1": SHARED, "2": SHARED, "3": SHARED}
    assert ended(summary, NEXT) == dict.fromkeys(QUBITS, OWN)
    assert [lab.readout(qid) for qid in QUBITS] == [7.0, 7.1, 7.2, 7.3]
    for qid in QUBITS:
        scan, after = lab.history.final("MuxScan", qid), lab.history.final("ReadsReadout", qid)
        assert scan.status == TaskStatusModel.COMPLETED
        assert stored(lab.store, qid)[READOUT]["task_id"] == scan.task_id
        assert after.input_parameters[READOUT].value == lab.readout(qid)
        held = lab.running.store.current((qid, READOUT))
        assert held is not None and held.value == lab.readout(qid)


def test_only_the_selected_qubits_are_driven_and_written(tmp_path: Path) -> None:
    lab = Lab(tmp_path)

    summary = lab.run(qids=["2", "0"])

    assert lab.scans() == [("run", "0", {"0": ["0", "2"]})]
    assert set(ended(summary, SCAN)) == {"0", "2"}
    assert [lab.readout(qid) for qid in QUBITS] == [7.0, None, 7.2, None]


def test_without_its_representative_a_mux_is_not_scanned(tmp_path: Path) -> None:
    lab = Lab(tmp_path)

    summary = lab.run(qids=["1", "3"])

    assert lab.scans() == []
    assert ended(summary, SCAN) == {"1": SHARED, "3": SHARED}
    assert ended(summary, NEXT) == {"1": OWN, "3": OWN}


@pytest.mark.parametrize("rejected", ["1", "0"], ids=["member", "representative"])
@pytest.mark.parametrize("policy", ["stop", "continue"])
def test_a_qubit_whose_own_fit_fails_stops_alone(
    tmp_path: Path, rejected: str, policy: str
) -> None:
    lab = Lab(tmp_path)
    MuxScan.REJECTS = {rejected}
    goes_on = policy == "continue"

    summary = lab.run([continuing(call) for call in CALLS] if goes_on else CALLS)

    assert lab.readout(rejected) is None
    assert lab.history.final("MuxScan", rejected).status == TaskStatusModel.FAILED
    assert f"no resonance on {rejected}" in error(summary, SCAN, rejected)
    # Its own failure to report, whether or not the qubit goes on past it.
    assert ended(summary, SCAN)[rejected] == ("failed", False)
    assert ended(summary, NEXT)[rejected][0] == ("succeeded" if goes_on else "skipped")
    for qid in set(QUBITS) - {rejected}:
        assert ended(summary, SCAN)[qid][0] == "succeeded"
        assert ended(summary, NEXT)[qid] == OWN
        assert lab.readout(qid) == 7.0 + int(qid) / 10


@pytest.mark.parametrize("policy", ["stop", "continue"])
def test_a_scan_that_raises_fails_every_qubit_of_its_mux_alone(tmp_path: Path, policy: str) -> None:
    lab = Lab(tmp_path, TWO_MUXES)

    def lose_the_trigger() -> None:
        raise ValueError("no trigger")

    MuxScan.MEANWHILE = lose_the_trigger
    goes_on = policy == "continue"

    summary = lab.run([continuing(call) for call in CALLS] if goes_on else CALLS)

    assert ended(summary, SCAN) == {
        "0": ("failed", False), "1": ("failed", False), "2": OWN, "3": SHARED,
    }  # fmt: skip
    assert "no trigger" in error(summary, SCAN, "0")
    assert "no trigger" in error(summary, SCAN, "1")
    after = {qid: status for qid, (status, _) in ended(summary, NEXT).items()}
    lost = "succeeded" if goes_on else "skipped"
    assert after == {"0": lost, "1": lost, "2": "succeeded", "3": "succeeded"}
    assert [lab.readout(qid) for qid in QUBITS] == [None, None, 7.2, 7.3]


def test_two_muxes_share_a_scan_and_each_result_stays_in_its_mux(tmp_path: Path) -> None:
    lab = Lab(tmp_path, TWO_MUXES)
    MuxScan.REJECTS = {"3"}

    summary = lab.run(CALLS[:1], batch=True)

    assert lab.scans() == [("batch", ("0", "2"), {"0": ["0", "1"], "2": ["2", "3"]})]
    assert ended(summary, SCAN) == {"0": OWN, "1": SHARED, "2": OWN, "3": ("failed", False)}
    assert [lab.readout(qid) for qid in QUBITS] == [7.0, 7.1, 7.2, None]


def test_a_measurement_only_scan_writes_nothing_on_any_qubit(tmp_path: Path) -> None:
    lab = Lab(tmp_path)

    summary = lab.run([TaskCall("MuxScan", call_id=SCAN, update_params=False)])

    assert summary.ok
    assert [lab.readout(qid) for qid in QUBITS] == [None] * 4
    outputs = {op.site: op.output[READOUT]["value"] for op in summary.op_results}
    assert outputs == {"0": 7.0, "1": 7.1, "2": 7.2, "3": 7.3}


def test_a_lost_device_quarantines_the_mux_and_ends_every_qubit_ambiguous(tmp_path: Path) -> None:
    lab = Lab(tmp_path, TWO_MUXES)

    def lose_the_device() -> None:
        raise DeviceLost("box timed out mid-sequence")

    MuxScan.MEANWHILE = lose_the_device

    summary = lab.run()

    assert {qid: status for qid, (status, _) in ended(summary, SCAN).items()} == {
        "0": "ambiguous", "1": "ambiguous", "2": "succeeded", "3": "succeeded",
    }  # fmt: skip
    assert {"drive:0", "drive:1", "ro:0"} <= set(summary.quarantined_resources)
    assert not {"drive:2", "drive:3", "ro:1"} & set(summary.quarantined_resources)
    assert lab.record.note.extra[QUARANTINE_NOTE_KEY]
    for qid in ("0", "1"):
        assert ended(summary, NEXT)[qid][0] == "skipped"
        assert lab.running.store.current((qid, READOUT)) is None
    assert ended(summary, NEXT)["3"] == OWN


@pytest.mark.parametrize(
    ("voided", "lost"), [("1", ["1"]), ("0", list(QUBITS))], ids=["member", "representative"]
)
def test_a_value_is_taken_back_when_an_input_of_the_scan_is_voided(
    tmp_path: Path, voided: str, lost: list[str]
) -> None:
    """A member's own input voids its share alone, the representative's voids the scan."""
    lab = Lab(tmp_path)
    before = {READOUT: {"value": 6.5, "unit": ""}}
    options = CalibrationWriteOptions(username="bob", source="workflow")
    for qid in QUBITS:
        lab.store.apply_parameters(CalibrationTarget(PROJECT, CHIP, qid, "qubit"), before, options)
    MuxScan.MEANWHILE = lambda: void(lab, voided)

    summary = lab.run()

    status = {qid: found[0] for qid, found in ended(summary, SCAN).items()}
    assert status == {qid: "failed" if qid in lost else "succeeded" for qid in QUBITS}
    for qid in QUBITS:
        assert lab.readout(qid) == (6.5 if qid in lost else 7.0 + int(qid) / 10)
        assert ended(summary, NEXT)[qid][0] == ("skipped" if qid in lost else "succeeded")


CALL_IDS = (SCAN, NEXT)
ON_THE_SCAN = (
    FilterPlanInput("status", "status", "bringup", CALL_IDS, call_id=SCAN),
    FilterPlanInput(
        "metric", "metric", "bringup", CALL_IDS, call_id=SCAN, metric=READOUT, threshold=7.05
    ),
)
"""Filters on the shared scan alone, each in a run of its own: 7.0 on qubit 0 is too low."""


@pytest.mark.parametrize("read", ON_THE_SCAN, ids=["status", "metric"])
@pytest.mark.parametrize("policy", ["stop", "continue"])
@pytest.mark.parametrize(
    ("qids", "rejects", "error", "excluded"),
    [
        (QUBITS, (), None, {}),
        # Nothing scans a MUX without its representative.
        (("1", "3"), (), None, {"1": "no result for target", "3": "no result for target"}),
        (QUBITS, ("1",), None, {"1": "failed"}),
        (QUBITS, (), ValueError, dict.fromkeys(QUBITS, "failed")),
        (QUBITS, (), DeviceLost, dict.fromkeys(QUBITS, "ambiguous")),
    ],
    ids=["own-result", "no-result", "own-failure", "failed-scan", "ambiguous-scan"],
)
def test_a_filter_reads_what_the_shared_scan_left_each_qubit(
    tmp_path: Path,
    read: FilterPlanInput,
    policy: str,
    qids: tuple[str, ...],
    rejects: tuple[str, ...],
    error: type[Exception] | None,
    excluded: dict[str, str],
) -> None:
    lab = Lab(tmp_path)
    MuxScan.REJECTS = set(rejects)
    if error is not None:

        def stop() -> None:
            raise error("no trigger")

        MuxScan.MEANWHILE = stop
    calls = [continuing(call) for call in CALLS] if policy == "continue" else CALLS

    summary = lab.run(calls, qids=qids, filters=[read])

    record = summary.filter_results[read.step_id]
    expected = {
        qid: why if why.startswith("no result") else f"bringup:{SCAN}@{qid} {why}"
        for qid, why in excluded.items()
    }
    if read.kind == "metric" and "0" not in expected and "0" in qids:
        expected["0"] = f"metric {READOUT} = 7.0 < threshold 7.05"
    assert {each.target: each.reason for each in record.excluded} == expected
    assert set(record.eligible_qids) == set(qids) - set(expected)


def void(lab: Lab, qid: str) -> None:
    lab.running.store.invalidate((qid, FREQ), by="operator")


def test_a_mux_level_plan_needs_the_run_s_mux_mapping(tmp_path: Path) -> None:
    running, _ = session(calibration(q0=5.0), tmp_path)
    step = StepPlanInput("bringup", ("0",), CALLS[:1], representatives={"0": "0"})

    with pytest.raises(ValueError, match="MUX-level, but no MUX mapping is pinned"):
        running.run(plan_from_steps([step], TASKS), execution_record=execution())
