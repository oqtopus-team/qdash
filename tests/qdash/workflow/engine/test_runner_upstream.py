"""Tests for per-qid upstream task wiring in ExecutionRunner.

The execution DAG draws an edge from each run's ``upstream_id`` to its
``task_id``, so every qubit must chain to its own previous run through
single-qubit, MUX-distributed, and batch tasks.
"""

from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.common.mux_mapping import canonical_qid
from qdash.datamodel.task import CalibDataModel, TaskTypes
from qdash.workflow.engine.config import CalibConfig
from qdash.workflow.engine.runner import ExecutionRunner
from qdash.workflow.engine.task.state_manager import TaskStateManager

if TYPE_CHECKING:
    from qdash.workflow.engine.task.context import TaskContext

MUX_MEMBERS = ["0", "1", "2", "3"]


class FakeRun:
    """Stands in for the Prefect task runners and records each run's links."""

    def __init__(self, runner: ExecutionRunner, monkeypatch: pytest.MonkeyPatch) -> None:
        self.runner = runner
        self.task_type = TaskTypes.QUBIT
        self.mux_level = False
        self.skipped: set[str] = set()
        self.failed: set[str] = set()
        monkeypatch.setattr(runner, "_plan_task_run", self._plan)
        monkeypatch.setattr(runner, "_run_prefect_task", self._run_single)
        monkeypatch.setattr(runner, "_run_prefect_batch_task", self._run_batch)

    def _plan(self, task_name: str, *_args: Any) -> tuple[Any, str, bool]:
        return SimpleNamespace(name=task_name), self.task_type, False

    def _execute(self, task_instance: Any, context: "TaskContext", qids: list[str]) -> None:
        state = context.state
        for qid in qids:
            state.start_task(task_instance.name, self.task_type, qid)
            state.update_task_status_to_completed(
                task_instance.name, "Completed", self.task_type, qid
            )
            if self.mux_level:
                # Mirrors MuxDistributor: siblings are created on the same context.
                for sibling in MUX_MEMBERS:
                    if sibling == canonical_qid(qid) or sibling in self.skipped:
                        continue
                    state.ensure_task_exists(task_instance.name, self.task_type, sibling)
                    if sibling in self.failed:
                        state.update_task_status_to_failed(
                            task_instance.name, "rejected", self.task_type, sibling
                        )
                    else:
                        state.update_task_status_to_completed(
                            task_instance.name, "MUX", self.task_type, sibling
                        )
        self.last_context = context

    def _run_single(self, task_instance: Any, context: "TaskContext", qid: str) -> "TaskContext":
        self._execute(task_instance, context, [qid])
        return context

    def _run_batch(
        self, task_instance: Any, context: "TaskContext", qids: list[str]
    ) -> "TaskContext":
        self._execute(task_instance, context, qids)
        return context

    def links(self, task_name: str, qids: list[str]) -> dict[str, tuple[str, str]]:
        """Return ``qid -> (upstream_id, task_id)`` for the last run of ``task_name``."""
        state: TaskStateManager = self.last_context.state
        result: dict[str, tuple[str, str]] = {}
        for qid in qids:
            task = state.get_task(task_name, self.task_type, qid)
            result[qid] = (task.upstream_id, task.task_id)
        return result


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeRun:
    config = CalibConfig(
        username="alice",
        chip_id="chip-1",
        qids=MUX_MEMBERS,
        execution_id="exec-1",
        project_id="project-1",
        backend_name="fake",
    )
    runner = ExecutionRunner(config)
    runner._task_context = cast(
        "TaskContext",
        SimpleNamespace(
            calib_dir=str(tmp_path),
            calib_data=CalibDataModel(qubit={q: {} for q in MUX_MEMBERS}, coupling={}),
        ),
    )
    return FakeRun(runner, monkeypatch)


def run_mux(fake: FakeRun, task_name: str, representative: str = "0") -> dict[str, tuple[str, str]]:
    fake.mux_level = True
    fake.runner.run_task(task_name, representative)
    fake.mux_level = False
    siblings = [q for q in MUX_MEMBERS if q not in fake.skipped and q != "0"]
    return fake.links(task_name, [representative, *siblings])


def run_batch(fake: FakeRun, task_name: str, qids: list[str]) -> dict[str, tuple[str, str]]:
    fake.runner.run_task_batch(task_name, qids)
    return fake.links(task_name, qids)


def test_first_mux_task_has_no_upstream_for_any_member(fake: FakeRun) -> None:
    resonator = run_mux(fake, "CheckResonatorSpectroscopy")

    assert {upstream for upstream, _ in resonator.values()} == {""}


def test_sequential_mux_tasks_chain_each_member_to_its_own_run(fake: FakeRun) -> None:
    resonator = run_mux(fake, "CheckResonatorSpectroscopy")
    mapping = run_mux(fake, "CheckResonatorQubitMapping")

    for qid in MUX_MEMBERS:
        assert mapping[qid][0] == resonator[qid][1]


def test_batch_after_mux_task_chains_to_each_distributed_run(fake: FakeRun) -> None:
    mapping = run_mux(fake, "CheckResonatorQubitMapping")
    spectroscopy = run_batch(fake, "CheckQubitSpectroscopy", MUX_MEMBERS)

    for qid in MUX_MEMBERS:
        assert spectroscopy[qid][0] == mapping[qid][1]


def test_batch_after_batch_chains_each_qubit_to_its_own_run(fake: FakeRun) -> None:
    spectroscopy = run_batch(fake, "CheckQubitSpectroscopy", MUX_MEMBERS)
    amplitude = run_batch(fake, "CheckControlAmplitude", MUX_MEMBERS)

    for qid in MUX_MEMBERS:
        assert amplitude[qid][0] == spectroscopy[qid][1]


def test_single_qubit_task_after_mux_task_chains_to_distributed_run(fake: FakeRun) -> None:
    resonator = run_mux(fake, "CheckResonatorSpectroscopy")
    fake.runner.run_task("CheckQubitSpectroscopy", "2")

    upstream, _ = fake.links("CheckQubitSpectroscopy", ["2"])["2"]
    assert upstream == resonator["2"][1]


def test_qubit_without_history_gets_no_upstream_in_batch(fake: FakeRun) -> None:
    first = run_batch(fake, "CheckQubitSpectroscopy", ["0"])
    second = run_batch(fake, "CheckControlAmplitude", ["0", "1"])

    assert second["0"][0] == first["0"][1]
    assert second["1"][0] == ""


def test_mux_member_without_history_gets_no_upstream(fake: FakeRun) -> None:
    fake.skipped = {"3"}
    resonator = run_mux(fake, "CheckResonatorSpectroscopy")
    fake.skipped = set()
    mapping = run_mux(fake, "CheckResonatorQubitMapping")

    assert mapping["3"][0] == ""
    for qid in ["0", "1", "2"]:
        assert mapping[qid][0] == resonator[qid][1]


@pytest.mark.parametrize("alias", ["Q1", "Q01"])
def test_qubit_alias_chains_to_canonical_mux_sibling(fake: FakeRun, alias: str) -> None:
    resonator = run_mux(fake, "CheckResonatorSpectroscopy")
    fake.runner.run_task("CheckQubitSpectroscopy", alias)

    upstream, _ = fake.links("CheckQubitSpectroscopy", [alias])[alias]
    assert upstream == resonator["1"][1]


def test_alias_history_flows_through_mux_to_another_alias(fake: FakeRun) -> None:
    fake.runner.run_task("CheckQubitFrequency", "Q01")
    (_, first_id) = fake.links("CheckQubitFrequency", ["Q01"])["Q01"]
    resonator = run_mux(fake, "CheckResonatorSpectroscopy", representative="Q00")
    fake.runner.run_task("CheckQubitSpectroscopy", "Q1")

    upstream, _ = fake.links("CheckQubitSpectroscopy", ["Q1"])["Q1"]
    assert resonator["1"][0] == first_id
    assert upstream == resonator["1"][1]


def test_mux_distribution_from_batch_invocation_is_tracked(fake: FakeRun) -> None:
    fake.mux_level = True
    fake.runner.run_task_batch("CheckResonatorSpectroscopy", ["0"])
    fake.mux_level = False
    resonator = fake.links("CheckResonatorSpectroscopy", MUX_MEMBERS)
    spectroscopy = run_batch(fake, "CheckQubitSpectroscopy", MUX_MEMBERS)

    for qid in MUX_MEMBERS:
        assert spectroscopy[qid][0] == resonator[qid][1]


def test_failed_distributed_sibling_is_still_upstream_of_next_task(fake: FakeRun) -> None:
    fake.failed = {"2"}
    resonator = run_mux(fake, "CheckResonatorSpectroscopy")
    fake.failed = set()
    mapping = run_mux(fake, "CheckResonatorQubitMapping")

    assert mapping["2"][0] == resonator["2"][1]


def test_state_manager_resolves_qubit_aliases_but_keeps_coupling_ids() -> None:
    state = TaskStateManager(qids=["Q01"])
    state.set_upstream_task_ids_by_qid({"1": "task-1", "Q00": "task-0", "0-1": "task-01"})

    assert state.ensure_task_exists("CheckRabi", TaskTypes.QUBIT, "Q01").upstream_id == "task-1"
    assert state.ensure_task_exists("CheckRabi", TaskTypes.QUBIT, "0").upstream_id == "task-0"
    assert state.ensure_task_exists("CheckZX90", TaskTypes.COUPLING, "0-1").upstream_id == (
        "task-01"
    )


def test_explicit_upstream_applies_to_every_target(fake: FakeRun) -> None:
    run_batch(fake, "CheckQubitSpectroscopy", MUX_MEMBERS)
    fake.runner.run_task_batch("CheckControlAmplitude", MUX_MEMBERS, upstream_id="explicit")

    links = fake.links("CheckControlAmplitude", MUX_MEMBERS)
    assert {upstream for upstream, _ in links.values()} == {"explicit"}


def test_coupling_task_chains_to_its_own_previous_run(fake: FakeRun) -> None:
    fake.task_type = TaskTypes.COUPLING
    first = run_batch(fake, "CheckCrossResonance", ["0-1", "2-3"])
    second = run_batch(fake, "CheckZX90", ["0-1", "2-3"])

    assert second["0-1"][0] == first["0-1"][1]
    assert second["2-3"][0] == first["2-3"][1]


def test_global_task_keeps_first_target_upstream(fake: FakeRun) -> None:
    run_batch(fake, "CheckQubitSpectroscopy", ["0"])
    previous = fake.runner._last_executed_task_id_by_qid["0"]
    fake.task_type = TaskTypes.GLOBAL

    fake.runner.run_task("CheckGlobalNoise", "0")

    task = fake.last_context.state.get_task("CheckGlobalNoise", TaskTypes.GLOBAL, "")
    assert task.upstream_id == previous


def test_state_manager_explicit_upstream_clears_per_qid_ids() -> None:
    state = TaskStateManager(qids=["0", "1"])
    state.set_upstream_task_ids_by_qid({"0": "task-0"}, fallback_task_id="fallback")
    state.set_upstream_task_id("explicit")

    task = state.ensure_task_exists("CheckRabi", TaskTypes.QUBIT, "1")

    assert task.upstream_id == "explicit"


def test_state_manager_per_qid_ids_resolve_by_task_type() -> None:
    state = TaskStateManager(qids=["0", "1"])
    state.set_upstream_task_ids_by_qid({"0": "task-0"}, fallback_task_id="fallback")

    assert state.ensure_task_exists("CheckRabi", TaskTypes.QUBIT, "0").upstream_id == "task-0"
    assert state.ensure_task_exists("CheckRabi", TaskTypes.QUBIT, "1").upstream_id == ""
    assert state.ensure_task_exists("Sys", TaskTypes.SYSTEM, "").upstream_id == "fallback"
