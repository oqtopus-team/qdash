"""What a result loses once an input it was measured with is invalidated.

The value goes from the calibration database, its provenance version is withdrawn, and the
backend's parameter files get back what they held, so that no later task measures with it. The
provenance repositories are the real ones on mongomock, and the parameter files real YAML
written by Qubex's own updater.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

import pytest
from typing_extensions import override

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

from ..core.fakes import FREQ, QID_TO_MUX, CheckCR
from ._dask_fakes import SharedCalibrationStateStore
from ._retraction_fakes import (
    AMPLITUDE,
    DELAY,
    TASKS,
    NativeBackend,
    NativeWorkerFactory,
    native_amplitudes,
    native_delay,
)
from .test_session import CHIP, EDITOR, PROJECT, USER, History, execution

if TYPE_CHECKING:
    from collections.abc import Callable
    from concurrent.futures import Future
    from pathlib import Path

    from qdash.plugin_sdk import BaseBackend, RunResult
    from qdash.repository.calibration_state import CalibrationWriteResult
    from qdash.workflow.execution.dask_executor import DaskBatchOutcome, DaskBatchRequest
    from qdash.workflow.execution.session import RunSummary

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
    def withdraw_version(self, *, project_id: str, entity_id: str) -> None:
        self.withdrawn.append(entity_id)
        if self.fail:
            raise RuntimeError("provenance is down")
        super().withdraw_version(project_id=project_id, entity_id=entity_id)


class Store(InMemoryCalibrationStateStore):
    """Runs ``before_removal`` once, just before the session removes the amplitude."""

    before_removal: Callable[[], None] | None = None

    @override
    def delete_parameter(
        self, target: CalibrationTarget, name: str, options: CalibrationWriteOptions
    ) -> CalibrationWriteResult:
        before, self.before_removal = self.before_removal, None
        if before is not None:
            before()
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

    def stored(self) -> float | None:
        found = (self.store.read_parameters(QUBIT) or {}).get(AMPLITUDE)
        return None if found is None else float(found["value"])

    def native(self) -> float | None:
        return native_amplitudes(self.params).get("Q00")

    def current(self, name: str = AMPLITUDE, qid: str = "0") -> Any:
        """The value of the version provenance shows as current."""
        version = self.versions.get_current(PROJECT, name, qid, CHIP)
        return None if version is None else version.value

    def next_session_uses(self) -> float | None:
        """The amplitude a task of a brand-new session measures with."""
        running, backend = self.session()
        summary = self.run(running, "UsesStoredOrNative")
        assert summary.ok, summary.errors
        (used,) = backend.used()
        return used


def revoke(lab: Lab, cause: str = "operator") -> tuple[RunSummary, ExecutionSession, NativeBackend]:
    """Calibrate the amplitude as 0.5 while the frequency it is measured with is invalidated."""
    running, backend = lab.session()
    lab.set_frequency(5.0)

    def lose_the_frequency() -> None:
        if cause == "operator":
            running.store.invalidate(("0", FREQ), by=cause)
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
    assert lab.stored() is None
    assert lab.native() == before
    assert lab.current() == before
    history = lab.versions.get_version_history(PROJECT, AMPLITUDE, "0", chip_id=CHIP)
    (revoked,) = [version for version in history if version.value == 0.5]
    assert revoked.valid_until == revoked.valid_from
    assert lab.versions.withdrawn == [revoked.entity_id]

    # The same session sets its backend up again and loads the restored files.
    again = lab.run(running, "UsesNative")
    assert again.ok, again.errors
    assert backend.used() == [before]
    assert lab.next_session_uses() == before


@pytest.mark.usefixtures("init_db")
def test_a_newer_calibration_landing_before_the_removal_is_kept(tmp_path: Path) -> None:
    store = Store()
    lab = Lab(tmp_path, store=store)
    store.before_removal = lambda: lab.calibrate(6.0)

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
    from qdash.workflow.execution import session as session_module

    lab = Lab(tmp_path)
    create = session_module.backend_params_updater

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

    monkeypatch.setattr(session_module, "backend_params_updater", created)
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
    """A lab whose qubits 0 and 1 are on MUX 0, set to a capture delay of 4 ns."""

    def __post_init__(self) -> None:
        super().__post_init__()
        (self.params / "capture_delay.yaml").write_text("meta:\n  unit: ns\ndata:\n  0: 4\n")
        (self.params / f"{AMPLITUDE}.yaml").write_text("data:\n  Q00: 0.4\n  Q01: 0.4\n")

    def tune(
        self, *qids: str, revoked: tuple[str, ...] = (), frequency: tuple[float, ...] = (5.0, 5.0)
    ) -> tuple[RunSummary, NativeBackend]:
        """Tune ``qids`` in one batch while the frequency of the ``revoked`` ones is
        invalidated."""
        for qid, value in zip(("0", "1"), frequency, strict=True):
            target = CalibrationTarget(PROJECT, CHIP, qid, "qubit")
            self.store.apply_parameters(target, {FREQ: {"value": value, "unit": ""}}, EDITOR)
        running, backend = self.session()

        def lose_the_frequencies() -> None:
            for qid in revoked:
                running.store.invalidate((qid, FREQ), by="operator")

        backend.meanwhile = lose_the_frequencies
        self.runs += 1
        plan = plan_from_steps(
            [StepPlanInput("step", qids, (TaskCall("TunesMux"),), batch=True)],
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
def test_a_mux_setting_a_newer_write_holds_survives_a_retraction(tmp_path: Path) -> None:
    store = Store()
    lab = MuxLab(tmp_path, store=store)
    newer: list[RunSummary] = []
    store.before_removal = lambda: newer.append(lab.tune("1")[0])

    summary, _ = lab.tune("0", "1", revoked=("0", "1"))

    assert newer[0].ok and summary.status_counts == {"failed": 2}
    stored = store.read_parameters(CalibrationTarget(PROJECT, CHIP, "1", "qubit")) or {}
    assert stored[DELAY]["value"] == lab.delay() == 8
    assert native_amplitudes(lab.params) == {"Q00": 0.4, "Q01": 0.5}


@pytest.mark.usefixtures("init_db")
def test_a_sibling_s_setting_that_cannot_be_exported_again_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from qdash.workflow.execution import session as session_module

    lab = MuxLab(tmp_path)
    create = session_module.backend_params_updater

    def created(*args: Any) -> Any:
        updater = cast("Any", create(*args))

        def apply(*_args: Any) -> set[str]:
            raise OSError("params directory is read-only")

        updater.apply = apply
        return updater

    monkeypatch.setattr(session_module, "backend_params_updater", created)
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
    store.before_removal = lambda: monkeypatch.setattr(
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
    store.before_removal = lambda: newer.append(lab.run(lab.session()[0], "TunesMux", "2"))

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
    store.before_removal = rename_the_amplitude_file

    summary, _ = lab.tune("0", "1", revoked=("0",))

    for text in (summary.errors["step:TunesMux@0"], caplog.text):
        assert f"{AMPLITUDE}.yaml: none of the exported parameters" in text
        assert "capture_delay.yaml: OSError: rollback refused" in text


class InvalidatesMeanwhile(DaskBatchExecutor):
    """Runs ``meanwhile`` once, after a batch finished in its worker and before the driver
    learns of it."""

    meanwhile: Callable[[], object] | None = None

    @override
    def outcome(self, request: DaskBatchRequest, future: Future[Any]) -> DaskBatchOutcome:
        found = super().outcome(request, future)
        meanwhile, self.meanwhile = self.meanwhile, None
        if meanwhile is not None:
            meanwhile()
        return found


@pytest.mark.usefixtures("init_db")
@pytest.mark.xdist_group("dask_executor")
def test_files_a_worker_process_exported_are_restored_by_the_driver(tmp_path: Path) -> None:
    distributed = pytest.importorskip("distributed")
    store_path = str(tmp_path / "store.json")
    lab = Lab(tmp_path, store=SharedCalibrationStateStore(store_path))
    lab.calibrate(4.0)
    lab.set_frequency(5.0)
    cluster = distributed.LocalCluster(
        n_workers=1,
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
        executor = InvalidatesMeanwhile(client, factory, fences)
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
    assert (lab.stored(), lab.native()) == (None, 0.4)
    assert lab.next_session_uses() == 0.4
