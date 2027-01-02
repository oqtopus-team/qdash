"""What a result loses once an input it was measured with is invalidated.

The calibration database, the current provenance version and the backend's parameter files get
back what they held, and its calibration note entries are never published, so that no later task
measures with it. A value that cannot be used again either does not come back, and its entries of
the published note go too. The provenance
repositories are the real ones on mongomock, and the parameter files real YAML written by Qubex's
own updater.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, cast

import pytest
from typing_extensions import override

from qdash.common.scheduling_policies import BUILTIN_SCHEDULING_POLICIES
from qdash.plugin_sdk import ParamsRollbackResult
from qdash.repository.calibration_state import (
    CalibrationTarget,
    CalibrationWriteOptions,
    InMemoryCalibrationStateStore,
)
from qdash.repository.inmemory.chip_history import InMemoryChipHistoryRepository
from qdash.repository.provenance import MongoParameterVersionRepository
from qdash.workflow.core import TaskCall
from qdash.workflow.execution.dask_executor import DaskBatchExecutor
from qdash.workflow.execution.execution_fence import execution_fence_dir
from qdash.workflow.execution.session import ExecutionSession
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.execution.task.results.provenance_recorder import ProvenanceRecorder
from qdash.workflow.planning import StepPlanInput, plan_from_steps
from qdash.workflow.planning.registry import resolve_scheduling_policy

from ..core.fakes import FREQ, QID_TO_MUX, CheckCR
from ._dask_fakes import SharedCalibrationStateStore
from ._retraction_fakes import (
    AMPLITUDE,
    DELAY,
    ECHO,
    PI,
    TASKS,
    NativeBackend,
    NativeWorkerFactory,
    master_note,
    native_amplitudes,
    native_delay,
)
from .test_session import CHIP, EDITOR, PROJECT, USER, History, execution

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Mapping
    from concurrent.futures import Future
    from pathlib import Path

    from qdash.plugin_sdk import BaseBackend, RunResult
    from qdash.repository.calibration_state import CalibrationWriteResult
    from qdash.workflow.execution.dask_executor import DaskBatchOutcome, DaskBatchRequest
    from qdash.workflow.execution.session import RunSummary, WorkerRun

pytest.importorskip("qdash_qubex")

QUBIT = CalibrationTarget(PROJECT, CHIP, "0", "qubit")
COUPLING = CalibrationTarget(PROJECT, CHIP, "0-1", "coupling")


class Versions(MongoParameterVersionRepository):
    """The real repository, noting what is withdrawn; ``fail`` makes withdrawing fail."""

    def __init__(self, *, fail: bool = False) -> None:
        super().__init__()
        self.fail = fail
        self.withdrawn: list[str] = []

    @override
    def withdraw_version(
        self, *, project_id: str, entity_id: str, restore_previous: bool = True
    ) -> None:
        self.withdrawn.append(entity_id)
        if self.fail:
            raise RuntimeError("provenance is down")
        super().withdraw_version(
            project_id=project_id, entity_id=entity_id, restore_previous=restore_previous
        )


class Store(InMemoryCalibrationStateStore):
    """Runs ``before_retraction`` once, just before the session takes the amplitude back."""

    before_retraction: Callable[[], object] | None = None

    def interject(self) -> None:
        before, self.before_retraction = self.before_retraction, None
        if before is not None:
            before()

    @override
    def apply_parameters(
        self,
        target: CalibrationTarget,
        parameters: Mapping[str, Any],
        options: CalibrationWriteOptions,
    ) -> CalibrationWriteResult:
        if options.expected_revisions is not None:
            self.interject()
        return super().apply_parameters(target, parameters, options)

    @override
    def delete_parameter(
        self, target: CalibrationTarget, name: str, options: CalibrationWriteOptions
    ) -> CalibrationWriteResult:
        self.interject()
        return super().delete_parameter(target, name, options)


@dataclass
class Lab:
    """One calibration database, provenance and parameter directory, shared by every session."""

    root: Path
    store: InMemoryCalibrationStateStore = field(default_factory=Store)
    versions: Versions = field(default_factory=Versions)
    provenance: bool = True
    runs: int = 0

    def __post_init__(self) -> None:
        self.params = self.root / "params"
        self.params.mkdir()
        for qid in ("0", "1"):
            self.store.seed(CalibrationTarget(PROJECT, CHIP, qid, "qubit"), {})
        self.store.seed(COUPLING, {})
        self.set_frequency(5.0)

    def set_frequency(self, value: float) -> None:
        self.store.apply_parameters(QUBIT, {FREQ: {"value": value, "unit": ""}}, EDITOR)

    def session(self, **kwargs: Any) -> tuple[ExecutionSession, NativeBackend]:
        """A new session with a backend of its own, as another execution would have."""
        backend = NativeBackend(str(self.params))
        if "batch_executor" not in kwargs:
            backend.connect()
        recorder = ProvenanceRecorder(self.versions) if self.provenance else None
        running = ExecutionSession(
            backend,
            state_store=self.store,
            history=TaskHistoryRecorder(History(), InMemoryChipHistoryRepository(), recorder),
            username=USER,
            chip_id=CHIP,
            calib_dir=str(self.root),
            task_registry=TASKS,
            qid_to_mux=QID_TO_MUX,
            session_reuse="safe",
            **kwargs,
        )
        return running, backend

    def run(self, running: ExecutionSession, task: str, site: str = "0") -> RunSummary:
        self.runs += 1
        call = TaskCall(task, update_params=not task.startswith("Uses"))
        steps = [StepPlanInput("step", (site,), (call,))]
        plan = plan_from_steps(steps, TASKS, backend=running.backend)
        return running.run(plan, execution_record=execution(f"20261230-{self.runs:03d}"))

    def calibrate(self, frequency: float) -> None:
        """Publish ``frequency / 10`` from a session of its own."""
        self.set_frequency(frequency)
        assert self.run(self.session()[0], "CalibratesAmplitude").ok

    def stored(self, qid: str = "0") -> float | None:
        target = CalibrationTarget(PROJECT, CHIP, qid, "qubit")
        found = (self.store.read_parameters(target) or {}).get(AMPLITUDE)
        return None if found is None else float(found["value"])

    def native(self) -> float | None:
        return native_amplitudes(self.params).get("Q00")

    def current(self, name: str = AMPLITUDE, qid: str = "0") -> Any:
        """The value of the version provenance shows as current."""
        version = self.versions.get_current(PROJECT, name, qid, CHIP)
        return None if version is None else version.value

    def published(self, category: str = PI, name: str = "Q00") -> float | None:
        """The value of an entry of the published calibration note."""
        entry = master_note(self.params)["note"].get(category, {}).get(name)
        return None if entry is None else float(entry["value"])

    def next_session_uses(self) -> float | None:
        """The amplitude a task of a brand-new session measures with."""
        running, backend = self.session()
        summary = self.run(running, "UsesStoredOrNative")
        assert summary.ok, summary.errors
        (used,) = backend.used()
        return used


def void(running: ExecutionSession) -> None:
    running.store.invalidate(("0", FREQ), by="operator")


def revoke(
    lab: Lab, cause: str = "operator", **options: Any
) -> tuple[RunSummary, ExecutionSession, NativeBackend]:
    """Calibrate the amplitude as 0.5 while the frequency it is measured with is invalidated."""
    running, backend = lab.session(**options)
    lab.set_frequency(5.0)

    def lose_the_frequency() -> None:
        if cause == "operator":
            void(running)
            return
        # Another batch reads the value a write never acknowledged left behind.
        running.suspect({("0", FREQ): None}, by=cause)
        lab.set_frequency(9.0)
        running.sync(PROJECT, ["0"])

    backend.meanwhile = lose_the_frequency
    return lab.run(running, "CalibratesAmplitude"), running, backend


def reason(cause: str = "operator") -> str:
    return f"input parameter invalidated during measurement (by {cause})"


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize("cause", ["operator", "lost write"])
@pytest.mark.parametrize("before", [None, 0.4], ids=["new", "overwritten"])
def test_a_revoked_value_is_nowhere_a_later_task_reads_it(
    tmp_path: Path, cause: str, before: float | None
) -> None:
    lab = Lab(tmp_path)
    if before is not None:
        lab.calibrate(before * 10)
        assert (lab.stored(), lab.native(), lab.current()) == (before, before, before)

    summary, running, backend = revoke(lab, cause)

    assert summary.status_counts == {"failed": 1}
    assert summary.errors == {"step:CalibratesAmplitude@0": reason(cause)}
    # Back to what was there before, each of them.
    assert (lab.stored(), lab.native(), lab.current()) == (before, before, before)
    assert lab.published() == before
    history = lab.versions.get_version_history(PROJECT, AMPLITUDE, "0", chip_id=CHIP)
    (revoked,) = [version for version in history if version.value == 0.5]
    assert revoked.valid_until == revoked.valid_from
    assert lab.versions.withdrawn == [revoked.entity_id]

    # The same session sets its backend up again and loads the restored files.
    again = lab.run(running, "UsesNative")
    assert again.ok, again.errors
    # One that reads the database measures with what came back, or else not at all.
    assert lab.run(running, "UsesStoredOrNative").ok is (before is not None)
    assert backend.used() == ([None] if before is None else [before, before])
    assert lab.next_session_uses() == before


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize("policy", BUILTIN_SCHEDULING_POLICIES)
def test_a_revoked_value_is_taken_back_under_every_policy(tmp_path: Path, policy: str) -> None:
    lab = Lab(tmp_path)
    lab.calibrate(4.0)

    summary, *_ = revoke(lab, policy=resolve_scheduling_policy(policy))

    assert summary.errors == {"step:CalibratesAmplitude@0": reason()}
    assert (lab.stored(), lab.native(), lab.current(), lab.published()) == (0.4,) * 4


def entry(lab: Lab) -> dict[str, Any] | None:
    found = (lab.store.read_parameters(QUBIT) or {}).get(AMPLITUDE)
    return None if found is None else dict(found)


@pytest.mark.usefixtures("init_db")
def test_the_value_before_comes_back_exactly_as_it_was_stored(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    lab.calibrate(4.0)
    # A manual entry with fewer fields than a task stores.
    manual = {"value": 0.4, "unit": "a.u."}
    lab.store.apply_parameters(QUBIT, {AMPLITUDE: manual}, replace(EDITOR, replace_existing=True))
    assert entry(lab) == manual
    running, backend = lab.session()
    lab.set_frequency(5.0)
    backend.meanwhile = lambda: void(running)
    steps = [
        StepPlanInput("first", ("0",), (TaskCall("CalibratesAmplitude"),)),
        StepPlanInput("then", ("1",), (TaskCall("UsesNative"),)),
    ]
    plan = plan_from_steps(steps, TASKS, backend=backend)

    summary = running.run(plan, execution_record=execution())

    assert summary.errors == {"first:CalibratesAmplitude@0": reason()}
    assert entry(lab) == manual
    held = running.store.current(("0", AMPLITUDE))
    assert held is not None and (held.value, held.invalidated_by) == (0.4, None)


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize("known", ["valid", "computed from the same input"])
def test_a_value_another_session_stored_meanwhile_comes_back(tmp_path: Path, known: str) -> None:
    lab = Lab(tmp_path)
    running, backend = lab.session()
    if known == "valid":
        lab.calibrate(4.0)
    else:
        # What the session holds is invalidated with the frequency, but is not what it replaces.
        lab.set_frequency(4.0)
        assert lab.run(running, "CalibratesAmplitude").ok
    lab.set_frequency(5.0)

    def recalibrate() -> None:
        lab.calibrate(4.5)
        void(running)

    backend.meanwhile = recalibrate
    assert lab.run(running, "CalibratesAmplitude").status_counts == {"failed": 1}

    assert (lab.stored(), lab.native(), lab.current()) == (0.45, 0.45, 0.45)
    held = running.store.current(("0", AMPLITUDE))
    assert held is not None and (held.value, held.invalidated_by) == (0.45, None)
    assert lab.next_session_uses() == 0.45


@pytest.mark.usefixtures("init_db")
def test_a_value_that_comes_back_lasts_no_longer_than_before(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    lab.calibrate(4.0)
    running, backend = lab.session()
    lab.set_frequency(5.0)
    running.sync(PROJECT, ["0", "1"])
    key, source = ("0", AMPLITUDE), ("1", FREQ)
    computed_from = running.store.commit(source, 5.0, at=running.now()).version
    before = running.store.commit(
        key, 0.4, at=running.now(), ttl_s=3600, dependency_versions={source: computed_from}
    )
    backend.meanwhile = lambda: void(running)
    assert lab.run(running, "CalibratesAmplitude").status_counts == {"failed": 1}

    held = running.store.current(key)
    assert held is not None and held.version > before.version
    assert held.expires_at == pytest.approx(before.expires_at)
    assert key in running.store.invalidate(source, by="operator")


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize(
    "distrust", ["computed from the same input", "never verified", "expired", "expires right now"]
)
def test_a_value_before_that_cannot_be_trusted_does_not_come_back(
    tmp_path: Path, distrust: str
) -> None:
    lab = Lab(tmp_path)
    running, backend = lab.session(clock=lambda: 100.0)
    lab.set_frequency(4.0)
    if distrust == "computed from the same input":
        assert lab.run(running, "CalibratesAmplitude").ok
    else:
        lab.calibrate(4.0)
        running.sync(PROJECT, ["0"])
        key = ("0", AMPLITUDE)
        if distrust == "expired":
            running.store.commit(key, 0.4, at=running.now() - 10, ttl_s=5)
        elif distrust == "expires right now":
            running.store.commit(key, 0.4, at=running.now() - 5, ttl_s=5)
        else:
            # The write of a worker that was lost lands while the amplitude is measured again.
            running.unverified_writes.lose(key, "lost worker", running.last_revisions[key])
    assert (lab.stored(), lab.native(), lab.current()) == (0.4, 0.4, 0.4)
    assert lab.run(running, "CalibratesAmplitude", "1").ok
    assert lab.run(running, "UsesNative").ok
    notes = master_note(lab.params)["note"]
    assert notes[PI].pop("Q00")["value"] == 0.4 and "Q01" in notes[PI]
    lab.set_frequency(5.0)

    def lose_the_frequency() -> None:
        if distrust == "never verified":
            late = {AMPLITUDE: {"value": 0.45, "unit": "a.u."}}
            lab.store.apply_parameters(QUBIT, late, EDITOR)
        void(running)

    backend.meanwhile = lose_the_frequency
    summary = lab.run(running, "CalibratesAmplitude")

    assert summary.status_counts == {"failed": 1}
    assert (lab.stored(), lab.current()) == (None, None)
    history = lab.versions.get_version_history(PROJECT, AMPLITUDE, "0", chip_id=CHIP)
    assert all(version.valid_until is not None for version in history)
    assert summary.errors == {"step:CalibratesAmplitude@0": reason()}
    assert lab.native() is None
    held = running.store.current(("0", AMPLITUDE))
    assert held is not None and held.invalidated_by is not None
    # Only that entry of the published note is gone, and no later task brings it back.
    assert master_note(lab.params)["note"] == notes
    assert lab.run(running, "UsesNative").ok
    assert "Q00" not in backend.note[PI] and lab.published() is None
    fresh, consumer = lab.session()
    assert lab.run(fresh, "UsesNative").ok and lab.run(fresh, "UsesStoredOrNative").ok
    assert consumer.used() == [None, None]
    assert "Q00" not in consumer.note[PI] and lab.published() is None
    assert fresh.store.current(("0", AMPLITUDE)) is None


@pytest.mark.usefixtures("init_db")
def test_an_untrusted_value_measured_again_unchanged_is_reported(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    running, backend = lab.session()
    lab.set_frequency(4.0)
    assert lab.run(running, "CalibratesAmplitude").ok
    backend.meanwhile = lambda: void(running)

    summary = lab.run(running, "CalibratesAmplitude")

    # The file held the value already, so the export changed nothing that could be undone.
    assert (lab.stored(), lab.native()) == (None, 0.4)
    assert summary.errors == {
        "step:CalibratesAmplitude@0": f"{reason()}; backend parameter files still hold a void "
        f"value of {AMPLITUDE}"
    }


@pytest.mark.usefixtures("init_db")
def test_a_newer_value_in_a_file_is_not_removed_with_an_untrusted_one(tmp_path: Path) -> None:
    store = Store()
    lab = Lab(tmp_path, store=store)
    running, backend = lab.session()
    lab.set_frequency(4.0)
    assert lab.run(running, "CalibratesAmplitude").ok
    lab.set_frequency(5.0)
    backend.meanwhile = lambda: void(running)
    file = lab.params / f"{AMPLITUDE}.yaml"

    def set_by_hand() -> None:
        file.write_text(file.read_text().replace("0.5", "0.7"))

    store.before_retraction = set_by_hand
    summary = lab.run(running, "CalibratesAmplitude")

    assert (lab.stored(), lab.native()) == (None, 0.7)
    error = summary.errors["step:CalibratesAmplitude@0"]
    assert f"{AMPLITUDE}.yaml:Q00 changed after the apply" in error


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize("own_write", ["restored", "held"])
def test_a_lost_write_is_still_caught_after_a_write_of_the_session_itself(
    tmp_path: Path, own_write: str
) -> None:
    lab = Lab(tmp_path)
    lab.calibrate(4.0)
    running, backend = lab.session()
    lab.set_frequency(5.0)
    running.sync(PROJECT, ["0"])
    key = ("0", AMPLITUDE)
    running.unverified_writes.lose(key, "lost worker", running.last_revisions[key])
    if own_write == "restored":
        backend.meanwhile = lambda: void(running)
        assert lab.run(running, "CalibratesAmplitude").status_counts == {"failed": 1}
    else:
        item = {"value": 0.5, "unit": "a.u."}
        written = lab.store.apply_parameters(QUBIT, {AMPLITUDE: item}, EDITOR)
        running.hold_unverified(key, item, written.revisions[AMPLITUDE], by="failed write")

    running.sync(PROJECT, ["0"])
    held = running.store.current(key)
    if own_write == "restored":
        assert held is not None and (held.value, held.invalidated_by) == (0.4, None)
    else:
        assert held is not None and (held.value, held.invalidated_by) == (0.5, "failed write")

    # The lost worker writes only now.
    lab.store.apply_parameters(QUBIT, {AMPLITUDE: {"value": 0.9, "unit": "a.u."}}, EDITOR)
    running.sync(PROJECT, ["0"])
    late = running.store.current(key)
    assert late is not None and (late.value, late.invalidated_by) == (0.9, "lost worker")


@pytest.mark.usefixtures("init_db")
def test_a_later_note_of_the_same_qubit_leaves_the_revoked_entries_out(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    lab.calibrate(4.0)
    _, running, backend = revoke(lab)
    assert backend.note[PI]["Q00"]["value"] == 0.5
    assert lab.published() == 0.4

    # The backend is set up again from the published note before the next task's are taken.
    assert lab.run(running, "UsesNative").ok
    assert backend.note[PI]["Q00"]["value"] == 0.4
    assert (lab.published(ECHO), lab.published()) == (1.0, 0.4)
    assert lab.session()[1].note[PI]["Q00"]["value"] == 0.4

    # Measured again, the same value is another entry.
    lab.set_frequency(5.0)
    assert lab.run(running, "CalibratesAmplitude").ok
    assert (lab.published(), lab.stored(), lab.current()) == (0.5, 0.5, 0.5)


@pytest.mark.usefixtures("init_db")
def test_a_newer_calibration_landing_before_the_removal_is_kept(tmp_path: Path) -> None:
    store = Store()
    lab = Lab(tmp_path, store=store)
    store.before_retraction = lambda: lab.calibrate(6.0)

    summary, running, backend = revoke(lab)

    assert summary.status_counts == {"failed": 1}
    assert summary.errors == {"step:CalibratesAmplitude@0": reason()}
    assert (lab.stored(), lab.native(), lab.current()) == (0.6, 0.6, 0.6)
    assert lab.versions.withdrawn == []
    assert lab.run(running, "UsesNative").ok
    assert backend.used() == [0.6]
    assert lab.next_session_uses() == 0.6


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize("provenance", ["off", "failing"])
def test_a_value_is_removed_without_provenance(tmp_path: Path, provenance: str) -> None:
    lab = Lab(
        tmp_path,
        versions=Versions(fail=provenance == "failing"),
        provenance=provenance != "off",
    )

    summary, _, _ = revoke(lab)

    assert summary.errors == {"step:CalibratesAmplitude@0": reason()}
    assert (lab.stored(), lab.native()) == (None, None)
    assert len(lab.versions.withdrawn) == (1 if provenance == "failing" else 0)
    assert lab.next_session_uses() is None


@pytest.mark.usefixtures("init_db")
def test_an_output_recorded_on_one_qubit_of_a_coupling_is_withdrawn_there(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    running, _ = lab.session()

    class LosesItsControl(CheckCR):
        name = "LosesItsControl"

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            running.store.invalidate(("0", FREQ), by="operator")
            return super().run(backend, qid)

    running.task_registry["LosesItsControl"] = LosesItsControl
    steps = [StepPlanInput("step", ("0-1",), (TaskCall("LosesItsControl"),), is_two_qubit=True)]
    plan = plan_from_steps(steps, running.task_registry, backend=running.backend)
    summary = running.run(plan, execution_record=execution())

    assert summary.errors == {"step:LosesItsControl@0-1": reason()}
    assert lab.store.read_parameters(COUPLING) == {}
    for name, qid in (("cr_amplitude", "0-1"), ("control_shift", "0")):
        recorded = lab.versions.get_version_history(PROJECT, name, qid, chip_id=CHIP)
        assert [version.valid_until == version.valid_from for version in recorded] == [True]


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize("problem", ["raises", "conflicts", "no exporter"])
def test_files_that_cannot_be_restored_are_reported_and_the_run_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: str
) -> None:
    from qdash.workflow.execution import retraction

    lab = Lab(tmp_path)
    create = retraction.backend_params_updater

    def created(*args: Any) -> Any:
        updater = cast("Any", create(*args))

        def rollback(_record: Any) -> ParamsRollbackResult:
            if problem == "raises":
                raise OSError("params directory is gone")
            return ParamsRollbackResult(conflicts=("Q00 changed after the apply",))

        if problem == "no exporter":
            return None
        updater.rollback = rollback
        return updater

    monkeypatch.setattr(retraction, "backend_params_updater", created)
    summary, running, _ = revoke(lab)

    told = {
        "raises": "params directory is gone",
        "conflicts": "Q00 changed after the apply",
        "no exporter": "no exporter that can undo a write",
    }[problem]
    error = summary.errors["step:CalibratesAmplitude@0"]
    assert error.startswith(f"{reason()}; backend parameter files not restored: ")
    assert told in error
    assert (lab.stored(), lab.current()) == (None, None)
    assert lab.run(running, "UsesNative").ok


@dataclass
class MuxLab(Lab):
    """A lab whose qubits 0 and 1 are on MUX 0, set to a capture delay of 4 ns; MUX 1 has 8 ns."""

    def __post_init__(self) -> None:
        super().__post_init__()
        (self.params / "capture_delay.yaml").write_text(
            "meta:\n  unit: ns\ndata:\n  0: 4\n  1: 8\n"
        )
        (self.params / f"{AMPLITUDE}.yaml").write_text("data:\n  Q00: 0.4\n  Q01: 0.4\n")

    def tune(
        self,
        *qids: str,
        revoked: tuple[str, ...] = (),
        expired: tuple[str, ...] = (),
        frequency: tuple[float, ...] = (5.0, 5.0),
        task: str = "TunesMux",
    ) -> tuple[RunSummary, NativeBackend]:
        """Tune ``qids`` in one batch while the frequency of the ``revoked`` ones is
        invalidated; what the ``expired`` ones had before has run out."""
        for qid, value in zip(("0", "1"), frequency, strict=True):
            target = CalibrationTarget(PROJECT, CHIP, qid, "qubit")
            self.store.apply_parameters(target, {FREQ: {"value": value, "unit": ""}}, EDITOR)
        running, backend = self.session()
        running.sync(PROJECT, qids)
        for key in [(qid, name) for qid in expired for name in (AMPLITUDE, DELAY)]:
            value = running.store.value(key)
            running.store.commit(key, value, at=running.now() - 10, ttl_s=5)

        def lose_the_frequencies() -> None:
            for qid in revoked:
                running.store.invalidate((qid, FREQ), by="operator")

        backend.meanwhile = lose_the_frequencies
        self.runs += 1
        plan = plan_from_steps(
            [StepPlanInput("step", qids, (TaskCall(task),), batch=True)],
            TASKS,
            backend=backend,
        )
        summary = running.run(plan, execution_record=execution(f"20261230-{self.runs:03d}"))
        if len(qids) > 1:
            assert [event[2] for event in backend.events if event[0] == "batch"] == [qids]
        return summary, backend

    def delay(self) -> float | None:
        return native_delay(self.params)

    def next_session_delay(self, qid: str) -> float | None:
        """The capture delay a task of a brand-new session measures ``qid`` with."""
        running, backend = self.session()
        assert self.run(running, "UsesDelay", qid).ok
        (used,) = backend.used()
        return used


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize(
    ("revoked", "delay"),
    [(("0",), 8), (("1",), 8), (("0", "1"), 4)],
    ids=["first exported", "last exported", "both"],
)
def test_a_mux_setting_a_sibling_published_survives_a_retraction(
    tmp_path: Path, revoked: tuple[str, ...], delay: float
) -> None:
    lab = MuxLab(tmp_path)

    summary, _ = lab.tune("0", "1", revoked=revoked)

    assert summary.errors == {f"step:TunesMux@{qid}": reason() for qid in revoked}
    assert lab.delay() == delay
    # Each qubit's own amplitude is undone alone.
    assert native_amplitudes(lab.params) == {
        f"Q0{qid}": 0.4 if qid in revoked else 0.5 for qid in ("0", "1")
    }
    for qid in ("0", "1"):
        assert lab.next_session_delay(qid) == delay


@pytest.mark.usefixtures("init_db")
def test_two_revoked_values_of_one_mux_are_undone_last_first(tmp_path: Path) -> None:
    lab = MuxLab(tmp_path)

    summary, _ = lab.tune("0", "1", revoked=("0", "1"), frequency=(5.0, 7.0))

    assert summary.errors == {f"step:TunesMux@{qid}": reason() for qid in ("0", "1")}
    assert lab.delay() == 4


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize(
    ("revoked", "expired", "frequency", "delay"),
    [
        (("0",), ("0",), (5.0, 5.0), 8),
        (("1",), ("1",), (5.0, 5.0), 8),
        (("1",), ("1",), (5.0, 7.0), 8),
        (("0", "1"), ("0", "1"), (5.0, 7.0), None),
        (("0", "1"), ("0",), (5.0, 5.0), 7),
        (("0", "1"), ("1",), (5.0, 7.0), 7),
    ],
    ids=[
        "sibling published",
        "sibling published the same first",
        "sibling published another first",
        "none left",
        "sibling restored",
        "first restored",
    ],
)
def test_removing_an_expired_mux_setting_keeps_what_a_sibling_holds(
    tmp_path: Path,
    revoked: tuple[str, ...],
    expired: tuple[str, ...],
    frequency: tuple[float, ...],
    delay: float | None,
) -> None:
    lab = MuxLab(tmp_path)
    assert lab.tune("0", "1", frequency=(4.0, 4.0))[0].ok
    assert lab.delay() == 7

    summary, _ = lab.tune("0", "1", revoked=revoked, expired=expired, frequency=frequency)

    assert summary.errors == {f"step:TunesMux@{qid}": reason() for qid in revoked}
    assert lab.delay() == delay
    amplitudes = {f"Q0{qid}": 0.4 if qid in revoked else 0.5 for qid in ("0", "1")}
    assert native_amplitudes(lab.params) == {
        name: value for name, value in amplitudes.items() if name[-1] not in expired
    }


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize("expired", ["0", "1"])
@pytest.mark.parametrize("sibling", ["revoked", "succeeded"])
@pytest.mark.parametrize(
    "newer", [0.77, 0.5], ids=["another value", "the value of the other qubit"]
)
@pytest.mark.parametrize(
    "when", ["before the retraction", "before the files are undone", "after the files are undone"]
)
def test_a_newer_value_of_a_sibling_in_the_same_file_is_left_alone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    expired: str,
    sibling: str,
    newer: float,
    when: str,
) -> None:
    from qdash.workflow.execution import retraction

    store = Store()
    lab = MuxLab(tmp_path, store=store)
    assert lab.tune("0", "1", frequency=(4.0, 4.0))[0].ok
    other = "1" if expired == "0" else "0"
    updater = retraction.backend_params_updater(lab.session()[1], CHIP)
    assert updater is not None
    undo_export, undone = retraction.undo_export, 0

    def set_by_hand() -> None:
        updater.update(other, {AMPLITUDE: {"value": newer}})

    def undo(*args: Any, **kwargs: Any) -> Any:
        nonlocal undone
        undone += 1
        if when == "before the files are undone" and undone == 1:
            set_by_hand()
        result = undo_export(*args, **kwargs)
        if when == "after the files are undone" and undone == (2 if sibling == "revoked" else 1):
            set_by_hand()
        return result

    monkeypatch.setattr(retraction, "undo_export", undo)
    if when == "before the retraction":
        store.before_retraction = set_by_hand

    summary, _ = lab.tune(
        "0",
        "1",
        revoked=("0", "1") if sibling == "revoked" else (expired,),
        expired=(expired,),
        frequency=(5.0, 5.2) if expired == "0" else (5.2, 5.0),
    )

    assert native_amplitudes(lab.params) == {f"Q0{other}": newer}
    assert summary.errors[f"step:TunesMux@{expired}"] == reason()
    if sibling == "revoked" and when != "after the files are undone":
        error = summary.errors[f"step:TunesMux@{other}"]
        assert f"{AMPLITUDE}.yaml:Q0{other} changed after the apply" in error
    # The setting of their MUX, which nobody else wrote, is still exported again.
    assert lab.delay() == (7 if sibling == "revoked" else 8)


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize("sibling_before", [4.0, 3.0], ids=["kept", "changed"])
@pytest.mark.parametrize("expired", ["0", "1"])
def test_an_untrusted_value_is_reported_though_a_sibling_published_the_same(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, expired: str, sibling_before: float
) -> None:
    lab = MuxLab(tmp_path)
    before = (4.0, sibling_before) if expired == "0" else (sibling_before, 4.0)
    assert lab.tune("0", "1", frequency=before)[0].ok

    summary, _ = lab.tune(
        "0",
        "1",
        revoked=(expired,),
        expired=(expired,),
        frequency=(4.0, 4.0),
        task="TunesAmplitudes",
    )

    told = f"backend parameter files still hold a void value of {AMPLITUDE}"
    assert summary.status_counts == {"failed": 1, "succeeded": 1}
    assert summary.errors == {f"step:TunesAmplitudes@{expired}": f"{reason()}; {told}"}
    assert told in caplog.text
    assert native_amplitudes(lab.params) == {"Q00": 0.4, "Q01": 0.4}


@pytest.mark.usefixtures("init_db")
def test_a_mux_setting_a_newer_write_holds_survives_a_retraction(tmp_path: Path) -> None:
    store = Store()
    lab = MuxLab(tmp_path, store=store)
    newer: list[RunSummary] = []
    store.before_retraction = lambda: newer.append(lab.tune("1")[0])

    summary, _ = lab.tune("0", "1", revoked=("0", "1"))

    assert newer[0].ok and summary.status_counts == {"failed": 2}
    stored = store.read_parameters(CalibrationTarget(PROJECT, CHIP, "1", "qubit")) or {}
    assert stored[DELAY]["value"] == lab.delay() == 8
    assert native_amplitudes(lab.params) == {"Q00": 0.4, "Q01": 0.5}


@pytest.mark.usefixtures("init_db")
def test_a_sibling_s_setting_that_cannot_be_exported_again_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from qdash.workflow.execution import retraction

    lab = MuxLab(tmp_path)
    create = retraction.backend_params_updater

    def created(*args: Any) -> Any:
        updater = cast("Any", create(*args))

        def apply(*_args: Any) -> set[str]:
            raise OSError("params directory is read-only")

        updater.apply = apply
        return updater

    monkeypatch.setattr(retraction, "backend_params_updater", created)
    summary, _ = lab.tune("0", "1", revoked=("0",))

    assert summary.status_counts == {"failed": 1, "succeeded": 1}
    error = summary.errors["step:TunesMux@0"]
    assert "backend parameter files may lack valid values: " in error
    assert f"values: {DELAY} of 1: " in error and "params directory is read-only" in error
    assert "may lack valid values" in caplog.text


@pytest.mark.usefixtures("init_db")
def test_a_file_the_exporter_no_longer_maps_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    store = Store()
    lab = Lab(tmp_path, store=store)
    store.before_retraction = lambda: monkeypatch.setattr(
        "qdash_qubex.config.params_updater._workflow_settings",
        lambda: {"params_updater": {"parameter_file_map": {AMPLITUDE: "renamed.yaml"}}},
    )

    summary, _, _ = revoke(lab)

    error = summary.errors["step:CalibratesAmplitude@0"]
    assert error.startswith(f"{reason()}; backend parameter files not restored: ")
    assert f"{AMPLITUDE}.yaml: none of the exported parameters maps to this file" in error
    assert f"{AMPLITUDE}.yaml" in caplog.text
    assert (lab.stored(), lab.native()) == (None, 0.5)


@pytest.mark.usefixtures("init_db")
def test_a_mux_setting_another_qubit_changed_meanwhile_is_left_alone(tmp_path: Path) -> None:
    store = Store()
    lab = MuxLab(tmp_path, store=store)
    third = CalibrationTarget(PROJECT, CHIP, "2", "qubit")
    store.seed(third, {FREQ: {"value": 8.0, "unit": ""}})
    newer: list[RunSummary] = []
    store.before_retraction = lambda: newer.append(lab.run(lab.session()[0], "TunesMux", "2"))

    summary, _ = lab.tune("0", "1", revoked=("0",))

    assert newer[0].ok and summary.status_counts == {"failed": 1, "succeeded": 1}
    error = summary.errors["step:TunesMux@0"]
    assert "backend parameter files not restored: capture_delay.yaml:0 changed" in error
    # The amplitude of qubit 0 was restored, which says nothing about the delay.
    assert native_amplitudes(lab.params) == {"Q00": 0.4, "Q01": 0.5, "Q02": 0.8}
    assert lab.delay() == 11
    for qid in ("0", "1", "2"):
        assert lab.next_session_delay(qid) == 11


@pytest.mark.usefixtures("init_db")
def test_a_rollback_that_raises_hides_no_unmatched_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from qdash_qubex.config import params_updater

    def refuse(*_args: Any) -> ParamsRollbackResult:
        raise OSError("rollback refused")

    def rename_the_amplitude_file() -> None:
        settings = {
            "parameter_file_map": {AMPLITUDE: "renamed.yaml", DELAY: "capture_delay.yaml"},
            "mux_file_names": ["capture_delay.yaml"],
        }
        monkeypatch.setattr(
            params_updater, "_workflow_settings", lambda: {"params_updater": settings}
        )
        monkeypatch.setattr(params_updater.YamlParamsUpdater, "rollback", refuse)

    store = Store()
    lab = MuxLab(tmp_path, store=store)
    store.before_retraction = rename_the_amplitude_file

    summary, _ = lab.tune("0", "1", revoked=("0",))

    for text in (summary.errors["step:TunesMux@0"], caplog.text):
        assert f"{AMPLITUDE}.yaml: none of the exported parameters" in text
        assert "capture_delay.yaml: OSError: rollback refused" in text


class InvalidatesMeanwhile(DaskBatchExecutor):
    """Runs ``meanwhile`` once, after a batch finished in its worker and before the driver
    learns of it."""

    meanwhile: Callable[[], object] | None = None
    worker: str | None = None
    """The only worker that gets batches, when set."""

    @override
    def submit(self, request: DaskBatchRequest, *, workers: Iterable[str] | None = None) -> Any:
        return super().submit(request, workers=workers if self.worker is None else [self.worker])

    @override
    def outcome(self, request: DaskBatchRequest, future: Future[Any]) -> DaskBatchOutcome:
        found = super().outcome(request, future)
        meanwhile, self.meanwhile = self.meanwhile, None
        if meanwhile is not None:
            meanwhile()
        return found


@contextmanager
def worker_process(
    lab: Lab, store_path: str, n_workers: int = 1
) -> Generator[InvalidatesMeanwhile]:
    """An executor on worker processes that share the store and files of ``lab``."""
    distributed = pytest.importorskip("distributed")
    cluster = distributed.LocalCluster(
        n_workers=n_workers,
        threads_per_worker=1,
        processes=True,
        scheduler_kwargs={"allowed_failures": 0},
        dashboard_address=":0",
    )
    with (
        execution_fence_dir() as fences,
        cluster,
        distributed.Client(cluster, set_as_default=False) as client,
    ):
        factory = NativeWorkerFactory(store_path, str(lab.params))
        yield InvalidatesMeanwhile(client, factory, fences)


@pytest.mark.usefixtures("init_db")
@pytest.mark.xdist_group("dask_executor")
def test_what_a_worker_process_published_is_taken_back_by_the_driver(tmp_path: Path) -> None:
    store_path = str(tmp_path / "store.json")
    lab = Lab(tmp_path, store=SharedCalibrationStateStore(store_path))
    lab.calibrate(4.0)
    lab.set_frequency(5.0)
    with worker_process(lab, store_path) as executor:
        running, _ = lab.session(batch_executor=executor)
        exported: list[float | None] = []

        def lose_the_frequency() -> None:
            exported.append(lab.native())
            running.store.invalidate(("0", FREQ), by="operator")

        executor.meanwhile = lose_the_frequency
        summary = lab.run(running, "CalibratesAmplitude")

    assert len(summary.worker_runs) == 1
    assert summary.errors == {"step:CalibratesAmplitude@0": reason()}
    assert exported == [0.5]
    assert (lab.stored(), lab.native(), lab.published()) == (0.4, 0.4, 0.4)
    assert lab.next_session_uses() == 0.4


def measure_both(lab: Lab, running: ExecutionSession, call: TaskCall) -> RunSummary:
    """Run ``call`` on qubit 0, then on qubit 1."""
    lab.runs += 1
    steps = [StepPlanInput("step", ("0", "1"), (call,))]
    plan = plan_from_steps(steps, TASKS, backend=running.backend)
    return running.run(plan, execution_record=execution(f"20261230-{lab.runs:03d}"))


@pytest.mark.usefixtures("init_db")
@pytest.mark.xdist_group("dask_executor")
@pytest.mark.parametrize("where", ["driver", "worker"])
def test_a_rejected_note_measured_with_a_revoked_input_is_not_published(
    tmp_path: Path, where: str
) -> None:
    store_path = str(tmp_path / "store.json")
    lab = Lab(tmp_path, store=SharedCalibrationStateStore(store_path))

    def measure(running: ExecutionSession) -> None:
        summary = measure_both(lab, running, TaskCall("RejectsAmplitude"))
        assert summary.status_counts == {"failed": 2}
        assert all("fit failed" in error for error in summary.errors.values())
        # Only the frequency of qubit 0 was invalidated.
        assert (lab.published(), lab.published(name="Q01")) == (None, 0.5)
        # Nor does a later result of the qubit bring it along.
        assert lab.run(running, "UsesNative").ok
        assert (lab.published(), lab.published(ECHO)) == (None, 1.0)

    if where == "worker":
        with worker_process(lab, store_path) as executor:
            running, _ = lab.session(batch_executor=executor)
            executor.meanwhile = lambda: void(running)
            measure(running)
    else:
        running, backend = lab.session()
        backend.meanwhile = lambda: void(running)
        measure(running)


@pytest.mark.usefixtures("init_db")
@pytest.mark.xdist_group("dask_executor")
@pytest.mark.parametrize("where", ["driver", "worker"])
def test_other_notes_are_published_by_the_driver_before_the_next_batch(
    tmp_path: Path, where: str
) -> None:
    store_path = str(tmp_path / "store.json")
    lab = Lab(tmp_path, store=SharedCalibrationStateStore(store_path))

    def measure(running: ExecutionSession) -> None:
        for call, status in (
            (TaskCall("CalibratesAmplitude"), "succeeded"),
            (TaskCall("CalibratesAmplitude", update_params=False), "succeeded"),
            (TaskCall("RejectsAmplitude"), "failed"),
        ):
            summary = measure_both(lab, running, call)
            assert summary.status_counts == {status: 2}
            assert len(summary.worker_runs) == (2 if where == "worker" else 0)
            entries = master_note(lab.params)["note"][PI]
            measured = [entry["measured"] for entry in entries.values()]
            assert len(set(measured) - seen) == 2
            seen.update(measured)
            # The second batch already found the first one's entry.
            assert entries["Q01"]["published"]["Q00"] == entries["Q00"]["measured"]

    seen = set[str]()
    if where == "worker":
        with worker_process(lab, store_path) as executor:
            measure(lab.session(batch_executor=executor)[0])
    else:
        measure(lab.session()[0])
    assert set(master_note(lab.params)["publishers"]) == {os.getpid()}


@pytest.mark.usefixtures("init_db")
@pytest.mark.xdist_group("dask_executor")
@pytest.mark.parametrize("where", ["driver", "worker"])
def test_a_batch_whose_device_state_is_unknown_publishes_no_note(
    tmp_path: Path, where: str
) -> None:
    store_path = str(tmp_path / "store.json")
    lab = Lab(tmp_path, store=SharedCalibrationStateStore(store_path))
    lab.calibrate(4.0)
    lab.set_frequency(5.0)
    before = master_note(lab.params)

    def measure(running: ExecutionSession) -> None:
        call = TaskCall("LosesTheDevice")
        plan = plan_from_steps(
            [StepPlanInput("step", ("0", "1"), (call,), batch=True)], TASKS, backend=running.backend
        )
        summary = running.run(plan, execution_record=execution())

        assert summary.status_counts == {"ambiguous": 2} and summary.batches_executed == 1
        assert summary.quarantined_resources
        # Qubit 0 was noted and stored before the device was lost: nothing of it is left.
        assert (lab.stored(), lab.native(), lab.current()) == (0.4, 0.4, 0.4)
        held = running.store.current(("0", AMPLITUDE))
        assert held is not None and (held.value, held.invalidated_by) == (0.4, None)

    if where == "worker":
        with worker_process(lab, store_path) as executor:
            measure(lab.session(batch_executor=executor)[0])
    else:
        measure(lab.session()[0])

    assert master_note(lab.params) == before
    assert lab.published() == 0.4
    assert lab.next_session_uses() == 0.4


@pytest.mark.usefixtures("init_db")
def test_a_result_the_scheduler_s_store_refuses_publishes_no_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = Lab(tmp_path)
    lab.calibrate(4.0)
    lab.set_frequency(5.0)
    running, _ = lab.session()
    before = master_note(lab.params)["note"]
    commit_many = running.store.commit_many

    def refuse(values: Mapping[Any, Any], **kwargs: Any) -> Any:
        if values.get(("0", AMPLITUDE)) == 0.5:
            raise ValueError("refused")
        return commit_many(values, **kwargs)

    monkeypatch.setattr(running.store, "commit_many", refuse)
    summary = measure_both(lab, running, TaskCall("CalibratesAmplitude"))

    assert summary.status_counts == {"ambiguous": 1, "succeeded": 1}
    (error,) = summary.errors.values()
    assert error == "published but not stored: refused"
    # It was noted and stored, but only the other qubit's value and entry are left.
    assert (lab.stored(), lab.stored("1")) == (0.4, 0.5)
    assert (lab.native(), lab.current(), lab.current(qid="1")) == (0.4, 0.4, 0.5)
    after = master_note(lab.params)["note"]
    assert after[PI].pop("Q01")["value"] == 0.5
    assert after == before and lab.published() == 0.4


@pytest.mark.usefixtures("init_db")
@pytest.mark.xdist_group("dask_executor")
@pytest.mark.parametrize(("then", "echo"), [("CheckFreq", None), ("UsesNative", 1.0)])
def test_a_reused_worker_publishes_only_what_its_task_noted(
    tmp_path: Path, then: str, echo: float | None
) -> None:
    store_path = str(tmp_path / "store.json")
    lab = Lab(tmp_path, store=SharedCalibrationStateStore(store_path))
    with worker_process(lab, store_path, n_workers=2) as executor:
        running, _ = lab.session(batch_executor=executor)
        first, second = sorted(executor.client.scheduler_info()["workers"])
        ran: list[WorkerRun] = []
        for worker, task, frequency, amplitude in (
            (first, "CalibratesAmplitude", 4.0, 0.4),
            (second, "CalibratesAmplitude", 6.0, 0.6),
            # The first worker still holds the 0.4 it measured.
            (first, then, 6.0, 0.6),
        ):
            executor.worker = worker
            lab.set_frequency(frequency)
            summary = lab.run(running, task)
            assert summary.ok, summary.errors
            ran.extend(summary.worker_runs)
            assert lab.published() == amplitude

    assert [run.session_recreated for run in ran] == [True, True, False]
    assert ran[0].worker_pid == ran[2].worker_pid != ran[1].worker_pid
    assert lab.published(ECHO) == echo
