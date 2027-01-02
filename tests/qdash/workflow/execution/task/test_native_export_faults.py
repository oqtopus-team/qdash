"""Fault sequences around a native export: races, interruptions, lost records, wrong targets."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar, cast

import pytest
from typing_extensions import override

from qdash.common.utils.datetime import now
from qdash.datamodel.execution import ExecutionModel, ExecutionStatusModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.task import (
    NativeExportParameterOutcome,
    NativeExportRecord,
    NativeExportStatus,
    QubitTaskModel,
    TaskStatusModel,
)
from qdash.plugin_sdk import ParameterExportCapability, ParameterModel, ParamsApplyRecord
from qdash.repository.calibration_state import CalibrationWriteOptions, CalibrationWriteResult
from qdash.repository.inmemory import InMemoryTaskResultHistoryRepository
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.execution.task.results.native_export import NATIVE_EXPORT_CLAIM_TTL, claimed
from qdash.workflow.execution.task.results.native_export_reconciler import (
    NativeExportReconciler,
    ReconcileExportOutcome,
    ReconcileMode,
    create_recorded_updater,
)
from qdash.workflow.execution.task.results.result_saver import (
    BACKEND_PARAMS_EXPORT_FAILED,
    ResultSaver,
)
from qdash_qubex_emulator.backend import QubexEmulatorBackend
from tests.qdash.workflow.execution.task.export_fakes import (
    TARGET,
    MinimalUpdater,
    TaskResults,
    VerifiedUpdater,
    calibration_store,
    publish,
    published_result,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
    from qdash.repository.calibration_state import InMemoryCalibrationStateStore

S = NativeExportStatus
UPDATERS = [VerifiedUpdater, MinimalUpdater]
# A claim that has expired as soon as it is stored: its worker died long ago.
EXPIRED = timedelta(0)


class _Task:
    output_spec: ClassVar[dict[str, Any]] = {}

    def get_name(self) -> str:
        return "CheckQubit"

    def get_task_type(self) -> str:
        return "qubit"

    def is_qubit_task(self) -> bool:
        return True

    def is_coupling_task(self) -> bool:
        return False


def _backend(create: Callable[[], object], **attributes: Any) -> Any:
    """A backend whose exporter ``create`` returns."""

    def capability(capability_type: type) -> object | None:
        if capability_type is not ParameterExportCapability:
            return None
        return SimpleNamespace(create_params_updater=lambda _chip_id=None: create())

    return SimpleNamespace(
        name="fake", accepts_task=lambda _task: True, get_capability=capability, **attributes
    )


def _measured(**values: float) -> QubitTaskModel:
    return QubitTaskModel(
        project_id="proj-1",
        task_id="t1",
        name="CheckQubit",
        qid="1",
        status=TaskStatusModel.RUNNING,
        output_parameters={
            name: ParameterModel(value=value, unit="GHz", execution_id="exec-t1", task_id="t1")
            for name, value in values.items()
        },
    )


def _save(
    model: QubitTaskModel,
    store: InMemoryCalibrationStateStore,
    create: Callable[[], object],
    checkpoint: Callable[[Any, Any, Any], bool] | None = None,
    claim_ttl: timedelta = NATIVE_EXPORT_CLAIM_TTL,
) -> NativeExportRecord:
    """Save ``model`` as the task runner does and return its export record."""
    saver = ResultSaver(
        cast("Any", SimpleNamespace(get_task=lambda *_args: model)),
        "alice",
        "/tmp/calib",
        "tm-1",
        calibration_state=store,
        export_checkpoint=checkpoint,
        export_claim_ttl=claim_ttl,
    )
    record = SimpleNamespace(execution_id="exec-t1", chip_id="chip-1", project_id="proj-1")
    saver.save(cast("Any", _Task()), cast("Any", record), "1", _backend(create))
    assert model.native_export is not None
    return model.native_export


def _interrupt() -> None:
    raise KeyboardInterrupt


def _statuses(record: NativeExportRecord) -> dict[str, NativeExportStatus]:
    return {item.parameter_name: item.status for item in record.parameter_outcomes}


# A newer publication races the export.


@pytest.mark.parametrize("updater_type", UPDATERS)
def test_value_published_while_the_exporter_is_created_is_not_overwritten(
    updater_type: type[MinimalUpdater],
) -> None:
    store = calibration_store()
    updater = updater_type()
    updater.native = {"a": 7.0}

    def create() -> MinimalUpdater:
        publish(store, "t2", {"a": 7.0})
        return updater

    model = _measured(a=5.0, b=6.0)
    record = _save(model, store, create)

    assert updater.writes == [{"b": 6.0}]
    assert updater.native == {"a": 7.0, "b": 6.0}
    assert _statuses(record) == {"a": S.SUPERSEDED, "b": S.COMPLETED}
    assert record.status == S.PARTIAL
    assert model.warnings == []


def test_result_superseded_before_its_export_is_not_exported() -> None:
    store = calibration_store()
    updater = VerifiedUpdater()

    def create() -> VerifiedUpdater:
        publish(store, "t2", {"a": 7.0})
        return updater

    record = _save(_measured(a=5.0), store, create)

    assert updater.writes == []
    assert record.status == S.SUPERSEDED
    assert record.verified is False


@pytest.mark.parametrize("updater_type", UPDATERS)
def test_value_published_during_the_write_replaces_the_stale_one(
    updater_type: type[MinimalUpdater],
) -> None:
    store = calibration_store()
    updater = updater_type()

    def publish_newer() -> None:
        updater.on_write = None
        publish(store, "t2", {"a": 7.0})

    updater.on_write = publish_newer

    record = _save(_measured(a=5.0), store, lambda: updater)

    assert updater.writes == [{"a": 5.0}, {"a": 7.0}]
    assert updater.native == {"a": 7.0}
    assert record.status == S.SUPERSEDED


@pytest.mark.parametrize("fail_after", [1, 2], ids=["before-the-write", "after-the-write"])
def test_export_is_not_confirmed_without_the_database(
    monkeypatch: pytest.MonkeyPatch, fail_after: int
) -> None:
    store = calibration_store()
    updater = VerifiedUpdater()
    model = _measured(a=5.0)
    read = store.read_parameters
    reads: list[object] = []

    def flaky(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
        reads.append(args)
        if len(reads) >= fail_after:
            raise ConnectionError("database unavailable")
        return read(*args, **kwargs)

    monkeypatch.setattr(store, "read_parameters", flaky)

    record = _save(model, store, lambda: updater)

    assert len(updater.writes) == fail_after - 1
    assert record.status == S.FAILED
    assert record.verified is False
    assert "database unavailable" in str(record.error)
    assert [warning.code for warning in model.warnings] == [BACKEND_PARAMS_EXPORT_FAILED]


def test_stale_value_of_an_interrupted_retry_is_replaced_by_the_newer_one() -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0})
    repo = TaskResults(result)
    updater = VerifiedUpdater()

    def publish_newer_and_interrupt() -> None:
        publish(store, "t2", {"a": 7.0})
        _interrupt()

    updater.on_write = publish_newer_and_interrupt
    reconciler = NativeExportReconciler(store, task_result_repo=repo, claim_ttl=EXPIRED)
    with pytest.raises(KeyboardInterrupt):
        reconciler.reconcile_task_result(result, updater=updater)
    assert updater.native == {"a": 5.0}
    assert repo.stored().status == S.PENDING
    assert repo.stored().attempts == 1

    updater.on_write = None
    [outcome] = reconciler.reconcile_pending_exports(
        project_id="proj-1", backend=_backend(lambda: updater)
    )

    assert updater.native == {"a": 7.0}
    assert outcome.wrote_backend is True
    assert outcome.record.status == S.SUPERSEDED
    assert outcome.superseded_parameters == ("a",)


def test_superseded_value_stays_recoverable_while_the_backend_is_stale() -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0}, status=S.FAILED, attempts=1)
    publish(store, "t2", {"a": 7.0})
    updater = VerifiedUpdater()
    updater.native = {"a": 5.0}
    updater.error = OSError("read-only")

    outcome = NativeExportReconciler(store).reconcile_task_result(result, updater=updater)

    assert outcome.record.status == S.FAILED
    assert outcome.superseded_parameters == ()


def test_superseded_value_an_unverifiable_exporter_may_have_written_stays_unknown() -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0})
    publish(store, "t2", {"a": 7.0})
    updater = MinimalUpdater()
    updater.native = {"a": 5.0}
    repo = TaskResults(result)
    reconciler = NativeExportReconciler(store, task_result_repo=repo)

    refused = reconciler.reconcile_task_result(result, updater=updater)
    assert updater.writes == []
    assert refused.record.status == S.UNKNOWN

    allowed = reconciler.reconcile_task_result(
        repo.load(), updater=updater, allow_unverified_retry=True
    )
    assert updater.native == {"a": 7.0}
    assert allowed.record.status == S.SUPERSEDED


# An unverifiable write is never repeated without consent.


def test_interrupted_unverified_retry_is_not_repeated() -> None:
    store = calibration_store()
    # Creating the exporter failed, so the first retry is safe.
    result = published_result(store, {"a": 5.0}, status=S.FAILED, attempts=1, error="no exporter")
    repo = TaskResults(result)
    reconciler = NativeExportReconciler(store, task_result_repo=repo, claim_ttl=EXPIRED)
    updater = MinimalUpdater()
    updater.on_write = _interrupt

    with pytest.raises(KeyboardInterrupt):
        reconciler.reconcile_task_result(result, updater=updater)
    assert repo.stored().status == S.UNKNOWN
    assert repo.stored().attempts == 2

    updater.on_write = None
    outcome = reconciler.reconcile_task_result(repo.load(), updater=updater)
    assert updater.writes == [{"a": 5.0}]
    assert outcome.wrote_backend is False
    assert outcome.record.status == S.UNKNOWN


@pytest.mark.parametrize("allow_unverified_retry", [False, True])
def test_partial_unverified_export_does_not_rewrite_what_it_completed(
    allow_unverified_retry: bool,
) -> None:
    store = calibration_store()
    result = published_result(
        store,
        {"a": 5.0, "b": None},
        status=S.PARTIAL,
        attempts=1,
        parameter_outcomes=[
            NativeExportParameterOutcome(parameter_name="a", status=S.COMPLETED),
            NativeExportParameterOutcome(parameter_name="b", status=S.NOT_APPLICABLE),
        ],
    )
    repo = TaskResults(result)
    reconciler = NativeExportReconciler(store, task_result_repo=repo)
    updater = MinimalUpdater()

    for _ in range(2):
        outcome = reconciler.reconcile_task_result(
            repo.load(), updater=updater, allow_unverified_retry=allow_unverified_retry
        )
        assert outcome.record.status == S.PARTIAL
        assert outcome.exported_parameters == ("a",)
        assert outcome.record.attempts == 1
    assert updater.writes == []


def test_ambiguous_unverified_failure_is_not_followed_by_a_second_write() -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0}, status=S.FAILED, attempts=1)
    updater = MinimalUpdater()

    def publish_newer_and_fail() -> None:
        publish(store, "t2", {"a": 7.0})
        raise OSError("device busy")

    updater.on_write = publish_newer_and_fail
    repo = TaskResults(result)
    reconciler = NativeExportReconciler(store, task_result_repo=repo)

    failed = reconciler.reconcile_task_result(result, updater=updater)
    assert updater.writes == [{"a": 5.0}]
    assert failed.record.status == S.FAILED
    assert _statuses(failed.record) == {"a": S.UNKNOWN}

    retried = reconciler.reconcile_task_result(repo.load(), updater=updater)
    assert retried.record.status == S.UNKNOWN
    assert updater.writes == [{"a": 5.0}]


def test_measured_result_is_not_written_twice_after_an_ambiguous_failure() -> None:
    store = calibration_store()
    updater = MinimalUpdater()

    def publish_newer_and_fail() -> None:
        publish(store, "t2", {"a": 7.0})
        raise OSError("device busy")

    updater.on_write = publish_newer_and_fail

    record = _save(_measured(a=5.0), store, lambda: updater)

    assert updater.writes == [{"a": 5.0}]
    assert _statuses(record) == {"a": S.UNKNOWN}


def _stored_in_mongodb(
    result: QubitTaskModel,
) -> tuple[MongoTaskResultHistoryRepository, Callable[[], TaskResultHistoryDocument]]:
    """The MongoDB repository holding ``result``, and a loader of independent copies."""
    repo = MongoTaskResultHistoryRepository()
    repo.save(result, _execution())

    def load() -> TaskResultHistoryDocument:
        document = repo.find_by_task_id(project_id="proj-1", task_id=result.task_id)
        assert document is not None
        return document

    return repo, load


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize("allow_unverified_retry", [False, True])
def test_stale_task_result_cannot_repeat_an_interrupted_retry(
    allow_unverified_retry: bool,
) -> None:
    store = calibration_store()
    repo, load = _stored_in_mongodb(
        published_result(store, {"a": 5.0}, status=S.FAILED, attempts=1, error="no exporter")
    )
    reconciler = NativeExportReconciler(store, task_result_repo=repo)
    updater = MinimalUpdater()
    updater.on_write = _interrupt
    stale = load()

    with pytest.raises(KeyboardInterrupt):
        reconciler.reconcile_task_result(stale, updater=updater)
    updater.on_write = None
    for _ in range(2):
        outcome = reconciler.reconcile_task_result(
            stale, updater=updater, allow_unverified_retry=allow_unverified_retry
        )
        assert outcome.wrote_backend is False
        assert outcome.record.status == S.FAILED
        assert "another attempt changed its record" in str(outcome.record.error)

    assert updater.writes == [{"a": 5.0}]
    stored = load().native_export
    assert stored is not None
    assert (stored.status, stored.attempts) == (S.UNKNOWN, 2)


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize("updater_type", UPDATERS)
def test_only_one_of_two_loaded_copies_claims_the_attempt(
    updater_type: type[MinimalUpdater],
) -> None:
    store = calibration_store()
    repo, load = _stored_in_mongodb(
        published_result(store, {"a": 5.0}, status=S.FAILED, attempts=1, error="no exporter")
    )
    reconciler = NativeExportReconciler(store, task_result_repo=repo)
    winner, loser = updater_type(), updater_type()
    first, second = load(), load()
    rival: list[ReconcileExportOutcome] = []

    # The second worker starts while the first one is writing.
    winner.on_write = lambda: rival.append(reconciler.reconcile_task_result(second, updater=loser))
    outcome = reconciler.reconcile_task_result(first, updater=winner)

    assert winner.writes == [{"a": 5.0}]
    assert loser.writes == []
    assert outcome.record.status == S.COMPLETED
    assert rival[0].record.status == S.FAILED
    assert rival[0].wrote_backend is False
    # A late retry with the same copy changes nothing either.
    late = reconciler.reconcile_task_result(second, updater=loser)
    assert late.record.status == S.FAILED
    assert loser.writes == []
    stored = load().native_export
    assert stored is not None
    assert (stored.status, stored.attempts) == (S.COMPLETED, 2)


def _after_the_claim_expired(monkeypatch: pytest.MonkeyPatch) -> None:
    """Move the reconciler's clock past every claim stored so far."""
    monkeypatch.setattr(
        "qdash.workflow.execution.task.results.native_export_reconciler.now",
        lambda: now() + NATIVE_EXPORT_CLAIM_TTL,
    )


@pytest.mark.usefixtures("init_db")
def test_running_export_is_not_taken_over_until_its_claim_expires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = calibration_store()
    repo, load = _stored_in_mongodb(published_result(store, {"a": 5.0}))
    reconciler = NativeExportReconciler(store, task_result_repo=repo)
    native: dict[str, Any] = {}
    worker_a, worker_b = VerifiedUpdater(), VerifiedUpdater()
    worker_a.native = worker_b.native = native

    def assert_refused() -> None:
        before = load().native_export
        outcome = reconciler.reconcile_task_result(load(), updater=worker_b)
        assert outcome.wrote_backend is False
        assert outcome.record.status == S.FAILED
        assert "may still be running" in str(outcome.record.error)
        assert outcome.superseded_parameters == ()
        assert load().native_export == before

    def publish_newer_while_running_then_die() -> None:
        publish(store, "t2", {"a": 7.0})
        assert_refused()
        _interrupt()

    worker_a.on_write = publish_newer_while_running_then_die
    with pytest.raises(KeyboardInterrupt):
        reconciler.reconcile_task_result(load(), updater=worker_a)
    # Nobody knows yet that the worker is gone.
    assert_refused()
    assert native == {"a": 5.0}
    assert worker_b.writes == []

    _after_the_claim_expired(monkeypatch)
    [outcome] = reconciler.reconcile_pending_exports(
        project_id="proj-1", backend=_backend(lambda: worker_b)
    )

    assert native == {"a": 7.0}
    assert outcome.record.status == S.SUPERSEDED
    stored = load().native_export
    assert stored is not None
    assert stored.status == S.SUPERSEDED
    assert stored.claim_expires_at is None


def _checkpoint_in(
    repo: MongoTaskResultHistoryRepository | InMemoryTaskResultHistoryRepository,
) -> Callable[[Any, Any, Any], bool]:
    """The checkpoint a task runner wires for tasks recorded in ``repo``."""
    recorder = TaskHistoryRecorder(
        task_result_history_repo=cast("Any", repo), chip_history_repo=cast("Any", object())
    )
    return lambda task, _record, expected: recorder.checkpoint_native_export(
        task, _execution(), expected
    )


@pytest.mark.usefixtures("init_db")
def test_running_task_keeps_its_export_from_a_reconciliation() -> None:
    store = calibration_store()
    model = _measured(a=5.0)
    repo, load = _stored_in_mongodb(model)
    updater, rival = VerifiedUpdater(), VerifiedUpdater()
    refused: list[ReconcileExportOutcome] = []

    def reconcile() -> None:
        refused.extend(
            NativeExportReconciler(store, task_result_repo=repo).reconcile_pending_exports(
                project_id="proj-1", backend=_backend(lambda: rival)
            )
        )

    updater.on_write = reconcile
    record = _save(model, store, lambda: updater, _checkpoint_in(repo))

    assert [item.record.status for item in refused] == [S.FAILED]
    assert rival.writes == []
    stored = load().native_export
    assert stored is not None
    # Claimed, renewed for the write, and reported.
    assert (stored.status, stored.revision) == (S.COMPLETED, 3)
    assert (record.revision, record.claim_expires_at) == (3, None)
    assert stored.claim_expires_at is None


@pytest.mark.usefixtures("init_db")
def test_task_that_lost_its_claim_neither_writes_nor_overwrites_the_outcome() -> None:
    store = calibration_store()
    model = _measured(a=5.0)
    repo, load = _stored_in_mongodb(model)
    updater, rival = VerifiedUpdater(), VerifiedUpdater()

    def create() -> VerifiedUpdater:
        # Creating the exporter outlasts the claim, and a reconciliation takes it over.
        [outcome] = NativeExportReconciler(store, task_result_repo=repo).reconcile_pending_exports(
            project_id="proj-1", backend=_backend(lambda: rival)
        )
        assert outcome.record.status == S.COMPLETED
        return updater

    _save(model, store, create, _checkpoint_in(repo), claim_ttl=EXPIRED)
    taken_over = load().native_export
    # The task still records its own result at the end of its run.
    model.status = TaskStatusModel.COMPLETED
    repo.save(model, _execution())

    assert updater.writes == []
    assert rival.writes == [{"a": 5.0}]
    assert [warning.code for warning in model.warnings] == [BACKEND_PARAMS_EXPORT_FAILED]
    stored = load()
    assert stored.status == TaskStatusModel.COMPLETED
    assert stored.native_export == taken_over
    assert stored.native_export is not None
    assert stored.native_export.status == S.COMPLETED


@pytest.mark.usefixtures("init_db")
def test_restarted_task_leaves_an_active_reconciliation_alone() -> None:
    store = calibration_store()
    model = _measured(a=5.0)
    repo, load = _stored_in_mongodb(model)
    native: dict[str, Any] = {}
    task_updater, rival = VerifiedUpdater(), VerifiedUpdater()
    task_updater.native = rival.native = native

    def stored() -> NativeExportRecord:
        record = load().native_export
        assert record is not None
        return record

    # The first run is interrupted before its value lands, and its claim expires.
    task_updater.error = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        _save(model, store, lambda: task_updater, _checkpoint_in(repo), claim_ttl=EXPIRED)
    task_updater.error = None
    interrupted = stored()
    task_updater.writes.clear()

    def restart_task() -> None:
        """The same task ID publishes again while the reconciliation is writing."""
        rival.on_write = None
        claim = stored()
        assert claim.revision > interrupted.revision
        assert claim.is_claimed(now())
        restarted = _measured(a=7.0)
        record = _save(restarted, store, lambda: task_updater, _checkpoint_in(repo))
        restarted.status = TaskStatusModel.COMPLETED
        repo.save(restarted, _execution())

        assert record.status == S.FAILED
        assert [item.code for item in restarted.warnings] == [BACKEND_PARAMS_EXPORT_FAILED]
        assert load().output_parameters["a"].value == 7.0
        # The claim is untouched; only the publication was added.
        marked = stored()
        assert (marked.claim_id, marked.claim_expires_at) == (
            claim.claim_id,
            claim.claim_expires_at,
        )
        assert marked.status == claim.status
        assert marked.resync_requested is True
        assert marked.revision == claim.revision + 1

    rival.on_write = restart_task
    [outcome] = NativeExportReconciler(store, task_result_repo=repo).reconcile_pending_exports(
        project_id="proj-1", backend=_backend(lambda: rival)
    )

    assert task_updater.writes == []
    # The reconciliation followed the value the restarted task published, and leaves the
    # record queued because it cannot know whether that was all.
    assert native == {"a": 7.0}
    assert outcome.record.status == S.PENDING
    assert stored().revision == outcome.record.revision
    assert (stored().claim_id, stored().resync_requested) == (None, False)
    [settled] = NativeExportReconciler(store, task_result_repo=repo).reconcile_pending_exports(
        project_id="proj-1", backend=_backend(lambda: rival)
    )
    assert settled.record.status == S.COMPLETED
    assert settled.wrote_backend is False

    # With nobody exporting, a further restart goes on from the stored revision.
    before = stored().revision
    record = _save(_measured(a=8.0), store, lambda: task_updater, _checkpoint_in(repo))
    assert record.status == S.COMPLETED
    assert record.revision == stored().revision == before + 3
    assert native == {"a": 8.0}


def _restart_after_the_final_read(
    monkeypatch: pytest.MonkeyPatch,
    store: InMemoryCalibrationStateStore,
    updater: MinimalUpdater,
    restart: Callable[[], None],
) -> None:
    """Run ``restart`` between a worker's last database read and its final record."""
    read = store.read_parameters
    written = False

    def on_write() -> None:
        nonlocal written
        written = True

    def read_then_restart(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
        nonlocal written
        found = read(*args, **kwargs)
        if written:
            written = False
            updater.on_write = None
            restart()
        return found

    updater.on_write = on_write
    monkeypatch.setattr(store, "read_parameters", read_then_restart)


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize("updater_type", UPDATERS)
@pytest.mark.parametrize("published", [{"a": 7.0}, {"a": 7.0, "b": 8.0}, {"a": 5.0, "b": 8.0}])
def test_publication_refused_during_a_reconciliation_is_reconciled_next(
    monkeypatch: pytest.MonkeyPatch,
    updater_type: type[MinimalUpdater],
    published: dict[str, float],
) -> None:
    store = calibration_store()
    repo, load = _stored_in_mongodb(
        published_result(store, {"a": 5.0}, status=S.FAILED, attempts=1, error="no exporter")
    )
    updater, task_updater = updater_type(), updater_type()
    refused: list[NativeExportRecord] = []

    def restart() -> None:
        restarted = _measured(**published)
        refused.append(_save(restarted, store, lambda: task_updater, _checkpoint_in(repo)))
        restarted.status = TaskStatusModel.COMPLETED
        repo.save(restarted, _execution())

    _restart_after_the_final_read(monkeypatch, store, updater, restart)
    reconciler = NativeExportReconciler(store, task_result_repo=repo)
    backend = _backend(lambda: updater)

    [first] = reconciler.reconcile_pending_exports(project_id="proj-1", backend=backend)

    assert [record.status for record in refused] == [S.FAILED]
    assert "left to the next reconciliation" in str(refused[0].error)
    assert updater.native == {"a": 5.0}
    assert first.record.status == S.PENDING
    stored = load().native_export
    assert stored is not None
    assert (stored.status, stored.claim_id, stored.claim_expires_at) == (S.PENDING, None, None)
    assert stored.resync_requested is False
    assert stored.published_parameters == sorted(published)

    # The refused values were never written, so even an unverifiable exporter may write them.
    [second] = reconciler.reconcile_pending_exports(project_id="proj-1", backend=backend)

    assert updater.native == published
    assert task_updater.writes == []
    assert second.record.status == S.COMPLETED
    assert second.exported_parameters == tuple(sorted(published))
    assert updater.writes == [
        {"a": 5.0},
        {name: value for name, value in published.items() if value != 5.0},
    ]
    assert reconciler.reconcile_pending_exports(project_id="proj-1", backend=backend) == []


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize("mode", ["recorded_if_current", "latest"])
@pytest.mark.parametrize("newer_queued_first", [True, False], ids=["reversed", "in-order"])
@pytest.mark.parametrize("updater_type", UPDATERS)
@pytest.mark.parametrize(
    "repo_type", [MongoTaskResultHistoryRepository, InMemoryTaskResultHistoryRepository]
)
def test_publications_queued_in_any_order_export_the_stored_value(
    monkeypatch: pytest.MonkeyPatch,
    repo_type: type[MongoTaskResultHistoryRepository] | type[InMemoryTaskResultHistoryRepository],
    updater_type: type[MinimalUpdater],
    newer_queued_first: bool,
    mode: ReconcileMode,
) -> None:
    store = calibration_store()
    repo = repo_type()
    repo.save(
        published_result(store, {"a": 5.0}, status=S.FAILED, attempts=1, error="no exporter"),
        _execution(),
    )
    updater, task_updater = updater_type(), updater_type()
    checkpoint = _checkpoint_in(repo)
    queued: list[float] = []

    def publish_as_restarted_task(value: float, before_queuing: Callable[[], None]) -> None:
        def queue(task: Any, record: Any, expected: Any) -> bool:
            before_queuing()
            queued.append(value)
            return checkpoint(task, record, expected)

        assert _save(_measured(a=value), store, lambda: task_updater, queue).status == S.FAILED

    def nothing() -> None:
        return None

    def restart() -> None:
        if newer_queued_first:
            # The older run pauses between its database write and its request.
            publish_as_restarted_task(7.0, lambda: publish_as_restarted_task(8.0, nothing))
        else:
            publish_as_restarted_task(7.0, nothing)
            publish_as_restarted_task(8.0, nothing)

    _restart_after_the_final_read(monkeypatch, store, updater, restart)
    reconciler = NativeExportReconciler(store, task_result_repo=repo)
    backend = _backend(lambda: updater)

    [first] = reconciler.reconcile_pending_exports(project_id="proj-1", backend=backend, mode=mode)
    assert queued == ([8.0, 7.0] if newer_queued_first else [7.0, 8.0])
    assert updater.native == {"a": 5.0}
    assert first.record.status == S.PENDING
    assert first.record.resync_parameters == ["a"]
    # The same record whatever the order was.
    assert first.record.parameter_versions["a"]["value"] == 5.0

    [second] = reconciler.reconcile_pending_exports(project_id="proj-1", backend=backend, mode=mode)
    assert updater.native == {"a": 8.0}
    assert updater.writes == [{"a": 5.0}, {"a": 8.0}]
    assert task_updater.writes == []
    assert second.record.status == S.COMPLETED
    assert second.superseded_parameters == ()
    assert second.record.resync_parameters == []
    assert second.record.parameter_versions["a"]["value"] == 8.0
    [outcome] = second.record.parameter_outcomes
    assert outcome.exported_version is not None
    assert outcome.exported_version["value"] == 8.0
    assert reconciler.reconcile_pending_exports(project_id="proj-1", backend=backend) == []


class _CommittedEarlier:
    """The calibration store as a run sees it whose write happened a while ago.

    The run then resumes with that write's result, whatever was published since.
    """

    def __init__(self, store: InMemoryCalibrationStateStore) -> None:
        self._store = store
        self._written: CalibrationWriteResult | None = None

    def commit(self, value: float) -> None:
        written = publish(self._store, "t1", {"a": value})
        self._written = CalibrationWriteResult(applied=True, created=False, updated_values=written)

    def apply_parameters(self, *_args: object) -> CalibrationWriteResult:
        assert self._written is not None
        return self._written

    def read_parameters(self, *args: Any, **kwargs: Any) -> dict[str, Any] | None:
        return self._store.read_parameters(*args, **kwargs)


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize("updater_type", UPDATERS)
@pytest.mark.parametrize(
    "repo_type", [MongoTaskResultHistoryRepository, InMemoryTaskResultHistoryRepository]
)
@pytest.mark.parametrize(
    "newer_was", ["refused", "failed", "interrupted-before-writing", "interrupted-writing"]
)
def test_delayed_checkpoint_does_not_hide_a_newer_publication(
    monkeypatch: pytest.MonkeyPatch,
    repo_type: type[MongoTaskResultHistoryRepository] | type[InMemoryTaskResultHistoryRepository],
    updater_type: type[MinimalUpdater],
    newer_was: str,
) -> None:
    """A run published 7, but stores its record only after another one published 8."""
    store = calibration_store()
    repo = repo_type()
    repo.save(
        published_result(store, {"a": 5.0}, status=S.FAILED, attempts=1, error="no exporter"),
        _execution(),
    )
    updater, newer = updater_type(), updater_type()
    checkpoint = _checkpoint_in(repo)
    reconciler = NativeExportReconciler(store, task_result_repo=repo)
    backend = _backend(lambda: updater)
    delayed = _CommittedEarlier(store)

    def stored() -> NativeExportRecord:
        _, record = repo.find_native_export(project_id="proj-1", task_id="t1")
        assert record is not None
        return record

    def publish_newer(create: Callable[[], object]) -> None:
        delayed.commit(7.0)
        _save(_measured(a=8.0), store, create, checkpoint, claim_ttl=EXPIRED)

    def unavailable() -> object:
        raise RuntimeError("no exporter")

    def die() -> object:
        raise KeyboardInterrupt

    exported: list[dict[str, float]] = []
    if newer_was == "refused":
        # A reconciliation of 5 is running, and finalizes before the delayed run resumes.
        _restart_after_the_final_read(
            monkeypatch, store, updater, lambda: publish_newer(lambda: newer)
        )
        [outcome] = reconciler.reconcile_pending_exports(project_id="proj-1", backend=backend)
        assert outcome.record.status == S.PENDING
        assert outcome.record.resync_parameters == ["a"]
        exported = [{"a": 5.0}]
    elif newer_was == "failed":
        publish_newer(unavailable)
        assert stored().status == S.FAILED
    else:
        newer.on_write = _interrupt
        with pytest.raises(KeyboardInterrupt):
            publish_newer(die if newer_was == "interrupted-before-writing" else lambda: newer)
        assert stored().status == S.PENDING
    assert updater.writes == exported

    record = _save(_measured(a=7.0), cast("Any", delayed), lambda: updater, checkpoint)

    if newer_was == "interrupted-writing" and updater_type is MinimalUpdater:
        # The dead run may have written 8, so this one must not repeat it without consent.
        assert updater.writes == []
        assert stored().status == S.UNKNOWN
        assert stored().resync_parameters == ["a"]
        [allowed] = reconciler.reconcile_pending_exports(
            project_id="proj-1", backend=backend, allow_unverified_retry=True
        )
        record = allowed.record
    assert updater.writes == [*exported, {"a": 8.0}]
    assert updater.native == {"a": 8.0}
    assert record.status == S.COMPLETED
    assert record.resync_parameters == []
    assert record.parameter_versions["a"]["value"] == 8.0
    assert stored().status == S.COMPLETED
    assert reconciler.reconcile_pending_exports(project_id="proj-1", backend=backend) == []


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize("updater_type", UPDATERS)
@pytest.mark.parametrize(
    "repo_type", [MongoTaskResultHistoryRepository, InMemoryTaskResultHistoryRepository]
)
@pytest.mark.parametrize("other_run", ["died", "failed", "completed"])
def test_delayed_checkpoint_of_an_equal_value_does_not_repeat_its_write(
    repo_type: type[MongoTaskResultHistoryRepository] | type[InMemoryTaskResultHistoryRepository],
    updater_type: type[MinimalUpdater],
    other_run: str,
) -> None:
    """Two runs publish the same version, and the other one wrote it before this one resumes."""
    store = calibration_store()
    repo = repo_type()
    repo.save(_measured(a=8.0), _execution())
    updater = updater_type()
    checkpoint = _checkpoint_in(repo)
    delayed = _CommittedEarlier(store)
    delayed.commit(8.0)

    def stored() -> NativeExportRecord:
        _, record = repo.find_native_export(project_id="proj-1", task_id="t1")
        assert record is not None
        return record

    def busy() -> None:
        raise OSError("device busy")

    updater.on_write = {"died": _interrupt, "failed": busy, "completed": None}[other_run]
    if other_run == "died":
        with pytest.raises(KeyboardInterrupt):
            _save(_measured(a=8.0), store, lambda: updater, checkpoint, claim_ttl=EXPIRED)
    else:
        _save(_measured(a=8.0), store, lambda: updater, checkpoint)
    updater.on_write = None
    assert updater.writes == [{"a": 8.0}]

    record = _save(_measured(a=8.0), cast("Any", delayed), lambda: updater, checkpoint)

    if updater_type is VerifiedUpdater or other_run == "completed":
        assert record.status == S.COMPLETED
        assert stored().status == S.COMPLETED
        assert stored().resync_parameters == []
        if updater_type is MinimalUpdater:
            assert updater.writes == [{"a": 8.0}]
        return
    reconciler = NativeExportReconciler(store, task_result_repo=repo)
    backend = _backend(lambda: updater)
    for mode in ("recorded_if_current", "latest"):
        assert updater.writes == [{"a": 8.0}]
        assert stored().status == S.UNKNOWN
        assert _statuses(stored()) == {"a": S.UNKNOWN}
        assert stored().resync_parameters == ["a"]
        [refused] = reconciler.reconcile_pending_exports(
            project_id="proj-1", backend=backend, mode=mode
        )
        assert refused.wrote_backend is False
    assert updater.writes == [{"a": 8.0}]

    [allowed] = reconciler.reconcile_pending_exports(
        project_id="proj-1", backend=backend, allow_unverified_retry=True
    )
    assert updater.writes == [{"a": 8.0}, {"a": 8.0}]
    assert allowed.record.status == S.COMPLETED
    assert stored().resync_parameters == []


@pytest.mark.usefixtures("init_db")
def test_restart_with_another_value_waits_for_consent_after_an_uncertain_write() -> None:
    store = calibration_store()
    repo, load = _stored_in_mongodb(_measured(a=5.0))
    updater = MinimalUpdater()
    updater.on_write = _interrupt
    with pytest.raises(KeyboardInterrupt):
        _save(_measured(a=5.0), store, lambda: updater, _checkpoint_in(repo), claim_ttl=EXPIRED)
    updater.on_write = None

    record = _save(_measured(a=6.0), store, lambda: updater, _checkpoint_in(repo))
    assert updater.writes == [{"a": 5.0}]
    assert record.status == S.UNKNOWN

    NativeExportReconciler(store, task_result_repo=repo).reconcile_task_result(
        load(), updater=updater, allow_unverified_retry=True
    )
    assert updater.writes == [{"a": 5.0}, {"a": 6.0}]


@pytest.mark.parametrize("mode", ["recorded_if_current", "latest"])
def test_newer_value_an_export_followed_is_not_written_by_a_retry(mode: ReconcileMode) -> None:
    store = calibration_store()
    updater = MinimalUpdater()

    def publish_newer() -> None:
        updater.on_write = None
        publish(store, "t2", {"a": 7.0})

    updater.on_write = publish_newer
    model = _measured(a=5.0)
    _save(model, store, lambda: updater)
    assert updater.writes == [{"a": 5.0}, {"a": 7.0}]

    NativeExportReconciler(store).reconcile_task_result(model, updater=updater, mode=mode)

    assert updater.writes == [{"a": 5.0}, {"a": 7.0}]


def _stored_version(record: NativeExportRecord, name: str) -> Any:
    """The value of the version the backend was last known to be given of ``name``."""
    [outcome] = [item for item in record.parameter_outcomes if item.parameter_name == name]
    return None if outcome.exported_version is None else outcome.exported_version["value"]


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize(
    "repo_type", [MongoTaskResultHistoryRepository, InMemoryTaskResultHistoryRepository]
)
def test_switching_from_recorded_to_latest_does_not_repeat_a_write(
    repo_type: type[MongoTaskResultHistoryRepository] | type[InMemoryTaskResultHistoryRepository],
) -> None:
    store = calibration_store()
    repo = repo_type()
    model = _measured(a=5.0, b=6.0)
    repo.save(model, _execution())
    updater = MinimalUpdater()

    def publish_newer() -> None:
        updater.on_write = None
        publish(store, "t2", {"a": 7.0})

    updater.on_write = publish_newer
    record = _save(model, store, lambda: updater, _checkpoint_in(repo))
    writes = [{"a": 5.0, "b": 6.0}, {"a": 7.0}]
    assert updater.writes == writes
    assert record.status == S.PARTIAL
    reconciler = NativeExportReconciler(store, task_result_repo=repo)
    backend = _backend(lambda: updater)

    for _ in range(2):
        [recorded] = reconciler.reconcile_pending_exports(project_id="proj-1", backend=backend)
        assert recorded.record.status == S.PARTIAL
        assert _statuses(recorded.record) == {"a": S.SUPERSEDED, "b": S.COMPLETED}
        assert _stored_version(recorded.record, "a") == 7.0
        assert recorded.record.parameter_versions["a"]["value"] == 5.0

    [latest] = reconciler.reconcile_pending_exports(
        project_id="proj-1", backend=backend, mode="latest"
    )
    assert updater.writes == writes
    assert latest.wrote_backend is False
    _, stored = repo.find_native_export(project_id="proj-1", task_id="t1")
    assert stored is not None
    assert stored.status == S.COMPLETED
    assert _stored_version(stored, "a") == 7.0
    assert stored.parameter_versions["a"]["value"] == 7.0
    assert stored.parameter_versions["b"]["value"] == 6.0


def test_latest_updates_the_version_of_a_skipped_parameter_beside_a_written_one() -> None:
    store = calibration_store()
    updater = MinimalUpdater()

    def publish_newer() -> None:
        updater.on_write = None
        publish(store, "t2", {"a": 7.0})

    updater.on_write = publish_newer
    model = _measured(a=5.0, b=6.0)
    _save(model, store, lambda: updater)
    publish(store, "t3", {"b": 8.0})

    outcome = NativeExportReconciler(store).reconcile_task_result(
        model, updater=updater, mode="latest"
    )

    assert updater.writes[2:] == [{"b": 8.0}]
    assert outcome.record.status == S.COMPLETED
    versions = outcome.record.parameter_versions
    assert (versions["a"]["value"], versions["b"]["value"]) == (7.0, 8.0)


@pytest.mark.usefixtures("init_db")
def test_superseded_restart_remembers_what_the_other_run_exported() -> None:
    store = calibration_store()
    repo, load = _stored_in_mongodb(_measured(a=8.0))
    updater = MinimalUpdater()
    delayed = _CommittedEarlier(store)
    delayed.commit(7.0)
    _save(_measured(a=8.0), store, lambda: updater, _checkpoint_in(repo))
    assert updater.writes == [{"a": 8.0}]

    record = _save(_measured(a=7.0), cast("Any", delayed), lambda: updater, _checkpoint_in(repo))
    assert record.status == S.SUPERSEDED
    assert _stored_version(record, "a") == 8.0

    outcome = NativeExportReconciler(store, task_result_repo=repo).reconcile_task_result(
        load(), updater=updater, mode="latest"
    )
    assert updater.writes == [{"a": 8.0}]
    assert outcome.record.status == S.COMPLETED
    assert outcome.record.parameter_versions["a"]["value"] == 8.0


@pytest.mark.usefixtures("init_db")
def test_restart_exports_a_value_other_than_the_one_exported_before() -> None:
    store = calibration_store()
    repo, load = _stored_in_mongodb(_measured(a=5.0))
    updater = MinimalUpdater()
    _save(_measured(a=5.0), store, lambda: updater, _checkpoint_in(repo))

    def unavailable() -> object:
        raise RuntimeError("no exporter")

    failed = _save(_measured(a=6.0), store, unavailable, _checkpoint_in(repo))
    assert failed.status == S.FAILED
    assert _statuses(failed) == {"a": S.PENDING}
    assert _stored_version(failed, "a") == 5.0

    outcome = NativeExportReconciler(store, task_result_repo=repo).reconcile_task_result(
        load(), updater=updater
    )
    assert updater.writes == [{"a": 5.0}, {"a": 6.0}]
    assert outcome.record.status == S.COMPLETED


def test_value_removed_during_an_export_leaves_the_version_that_was_written() -> None:
    store = calibration_store()
    updater = MinimalUpdater()

    def publish_missing() -> None:
        updater.on_write = None
        publish(store, "t2", {"a": None})

    updater.on_write = publish_missing
    model = _measured(a=5.0)
    record = _save(model, store, lambda: updater)

    assert updater.writes == [{"a": 5.0}]
    assert record.status == S.SUPERSEDED
    assert _stored_version(record, "a") == 5.0


@pytest.mark.usefixtures("init_db")
def test_value_a_worker_followed_is_not_repeated_by_a_delayed_checkpoint() -> None:
    store = calibration_store()
    repo, load = _stored_in_mongodb(
        published_result(store, {"a": 5.0}, status=S.FAILED, attempts=1, error="no exporter")
    )
    updater = MinimalUpdater()
    checkpoint = _checkpoint_in(repo)
    delayed = _CommittedEarlier(store)

    def publish_newer() -> None:
        updater.on_write = None
        delayed.commit(7.0)
        _save(_measured(a=8.0), store, MinimalUpdater, checkpoint)

    updater.on_write = publish_newer
    [outcome] = NativeExportReconciler(store, task_result_repo=repo).reconcile_pending_exports(
        project_id="proj-1", backend=_backend(lambda: updater)
    )
    assert outcome.record.status == S.PENDING
    assert updater.writes == [{"a": 5.0}, {"a": 8.0}]

    record = _save(_measured(a=7.0), cast("Any", delayed), lambda: updater, checkpoint)

    assert updater.writes == [{"a": 5.0}, {"a": 8.0}]
    assert record.status == S.COMPLETED
    stored = load().native_export
    assert stored is not None
    assert (stored.status, stored.resync_parameters) == (S.COMPLETED, [])


@pytest.mark.usefixtures("init_db")
def test_restarted_write_that_dies_is_not_repeated_blindly() -> None:
    store = calibration_store()
    repo, load = _stored_in_mongodb(
        published_result(
            store,
            {"a": 5.0},
            parameter_outcomes=[NativeExportParameterOutcome(parameter_name="a", status=S.PENDING)],
            resync_parameters=["a"],
        )
    )
    updater = MinimalUpdater()
    updater.on_write = _interrupt
    with pytest.raises(KeyboardInterrupt):
        _save(_measured(a=6.0), store, lambda: updater, _checkpoint_in(repo), claim_ttl=EXPIRED)
    updater.on_write = None

    # Until the restarted run wrote, the parameter was known not to be exported.
    outcome = NativeExportReconciler(store, task_result_repo=repo).reconcile_task_result(
        load(), updater=updater
    )
    assert outcome.record.status == S.UNKNOWN
    assert updater.writes == [{"a": 6.0}]


@pytest.mark.usefixtures("init_db")
def test_queued_parameter_deleted_from_the_database_is_superseded() -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0, "b": 6.0}, resync_parameters=["a", "b"])
    store.delete_parameter(TARGET, "a", CalibrationWriteOptions(username="bob", source="manual"))
    publish(store, "t2", {"b": 8.0})
    updater = VerifiedUpdater()

    outcome = NativeExportReconciler(store).reconcile_task_result(result, updater=updater)

    assert updater.native == {"b": 8.0}
    assert _statuses(outcome.record) == {"a": S.SUPERSEDED, "b": S.COMPLETED}
    assert outcome.record.resync_parameters == []


def test_queued_parameter_stays_queued_until_it_is_exported() -> None:
    store = calibration_store()
    result = published_result(
        store, {"a": 5.0, "b": 6.0}, status=S.FAILED, resync_parameters=["a", "b"]
    )
    updater = VerifiedUpdater()
    updater.fail_at = "b"
    reconciler = NativeExportReconciler(store)

    failed = reconciler.reconcile_task_result(result, updater=updater)
    assert _statuses(failed.record) == {"a": S.COMPLETED, "b": S.FAILED}
    assert failed.record.resync_parameters == ["b"]

    publish(store, "t2", {"b": 8.0})
    updater.fail_at = None
    result.native_export = failed.record
    done = reconciler.reconcile_task_result(result, updater=updater)
    assert done.record.status == S.COMPLETED
    assert done.record.resync_parameters == []
    assert updater.native == {"a": 5.0, "b": 8.0}


@pytest.mark.usefixtures("init_db")
def test_parameter_queued_on_a_dead_worker_needs_no_consent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = calibration_store()
    repo, _load = _stored_in_mongodb(
        published_result(store, {"a": 5.0}, status=S.FAILED, attempts=1, error="no exporter")
    )
    updater = MinimalUpdater()

    def restart_then_die() -> None:
        _save(_measured(a=7.0, b=8.0), store, MinimalUpdater, _checkpoint_in(repo))
        _interrupt()

    updater.on_write = restart_then_die
    reconciler = NativeExportReconciler(store, task_result_repo=repo)
    backend = _backend(lambda: updater)
    with pytest.raises(KeyboardInterrupt):
        reconciler.reconcile_pending_exports(project_id="proj-1", backend=backend)
    updater.on_write = None
    _after_the_claim_expired(monkeypatch)

    # Nobody ever tried to write "b", while the write of "a" was interrupted.
    [outcome] = reconciler.reconcile_pending_exports(project_id="proj-1", backend=backend)
    assert updater.writes == [{"a": 5.0}, {"b": 8.0}]
    assert _statuses(outcome.record) == {"a": S.UNKNOWN, "b": S.COMPLETED}
    assert outcome.record.resync_parameters == ["a"]


@pytest.mark.usefixtures("init_db")
def test_publication_an_unverifiable_worker_followed_is_not_written_again() -> None:
    store = calibration_store()
    repo, _load = _stored_in_mongodb(
        published_result(store, {"a": 5.0}, status=S.FAILED, attempts=1, error="no exporter")
    )
    updater = MinimalUpdater()

    def restart() -> None:
        updater.on_write = None
        _save(_measured(a=7.0), store, MinimalUpdater, _checkpoint_in(repo))

    updater.on_write = restart
    reconciler = NativeExportReconciler(store, task_result_repo=repo)
    for expected in (S.PENDING, S.COMPLETED):
        [outcome] = reconciler.reconcile_pending_exports(
            project_id="proj-1", backend=_backend(lambda: updater)
        )
        assert outcome.record.status == expected

    assert updater.writes == [{"a": 5.0}, {"a": 7.0}]


@pytest.mark.usefixtures("init_db")
def test_publication_refused_by_a_worker_that_dies_is_recovered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = calibration_store()
    repo, _load = _stored_in_mongodb(published_result(store, {"a": 5.0}))
    updater = VerifiedUpdater()

    def restart_then_die() -> None:
        _save(_measured(a=7.0, b=8.0), store, VerifiedUpdater, _checkpoint_in(repo))
        _interrupt()

    updater.on_write = restart_then_die
    reconciler = NativeExportReconciler(store, task_result_repo=repo)
    backend = _backend(lambda: updater)
    with pytest.raises(KeyboardInterrupt):
        reconciler.reconcile_pending_exports(project_id="proj-1", backend=backend)
    updater.on_write = None

    _after_the_claim_expired(monkeypatch)
    [outcome] = reconciler.reconcile_pending_exports(project_id="proj-1", backend=backend)

    assert outcome.record.status == S.COMPLETED
    assert outcome.record.resync_requested is False
    assert updater.native == {"a": 7.0, "b": 8.0}


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize("after_final_read", [False, True])
def test_publication_refused_by_a_running_task_is_reconciled_next(
    monkeypatch: pytest.MonkeyPatch, after_final_read: bool
) -> None:
    store = calibration_store()
    model = _measured(a=5.0)
    repo, load = _stored_in_mongodb(model)
    updater = VerifiedUpdater()

    def restart() -> None:
        updater.on_write = None
        _save(_measured(a=7.0, b=8.0), store, VerifiedUpdater, _checkpoint_in(repo))

    if after_final_read:
        _restart_after_the_final_read(monkeypatch, store, updater, restart)
    else:
        updater.on_write = restart
    record = _save(model, store, lambda: updater, _checkpoint_in(repo))
    model.status = TaskStatusModel.COMPLETED
    repo.save(model, _execution())

    assert record.status == S.PENDING
    stored = load().native_export
    assert stored is not None
    assert (stored.status, stored.published_parameters) == (S.PENDING, ["a", "b"])

    [outcome] = NativeExportReconciler(store, task_result_repo=repo).reconcile_pending_exports(
        project_id="proj-1", backend=_backend(lambda: updater)
    )
    assert outcome.record.status == S.COMPLETED
    assert updater.native == {"a": 7.0, "b": 8.0}


@pytest.mark.usefixtures("init_db")
def test_restart_keeps_what_the_interrupted_run_still_had_to_export() -> None:
    store = calibration_store()
    repo, load = _stored_in_mongodb(_measured(a=5.0, c=9.0))
    updater = VerifiedUpdater()
    updater.error = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        _save(
            _measured(a=5.0, c=9.0),
            store,
            lambda: updater,
            _checkpoint_in(repo),
            claim_ttl=EXPIRED,
        )
    updater.error = None

    # The restarted run measures only one of the two parameters.
    record = _save(_measured(a=6.0), store, lambda: updater, _checkpoint_in(repo))
    assert updater.native == {"a": 6.0}
    assert record.published_parameters == ["a", "c"]
    assert _statuses(record) == {"a": S.COMPLETED, "c": S.UNKNOWN}
    stored = load().native_export
    assert stored is not None
    assert stored.status == S.UNKNOWN

    [outcome] = NativeExportReconciler(store, task_result_repo=repo).reconcile_pending_exports(
        project_id="proj-1", backend=_backend(lambda: updater)
    )
    assert updater.native == {"a": 6.0, "c": 9.0}
    assert outcome.record.status == S.COMPLETED


@pytest.mark.usefixtures("init_db")
@pytest.mark.parametrize(
    "repo_type", [MongoTaskResultHistoryRepository, InMemoryTaskResultHistoryRepository]
)
def test_only_one_of_two_workers_inserting_a_mux_member_claims_its_export(
    repo_type: type[MongoTaskResultHistoryRepository] | type[InMemoryTaskResultHistoryRepository],
) -> None:
    repo = repo_type()
    find = repo.find_native_export
    barrier = threading.Barrier(2)
    looked = threading.local()

    def find_together(
        *, project_id: str | None, task_id: str
    ) -> tuple[bool, NativeExportRecord | None]:
        found = find(project_id=project_id, task_id=task_id)
        if not hasattr(looked, "before"):
            looked.before = True
            assert found == (False, None)
            # Both workers have seen that the row is missing.
            barrier.wait(timeout=5)
        return found

    cast("Any", repo).find_native_export = find_together
    checkpoint = _checkpoint_in(repo)
    workers = [_measured(a=value) for value in (5.0, 7.0)]
    for index, model in enumerate(workers):
        model.native_export = claimed(
            NativeExportRecord(
                status=S.PENDING,
                revision=1,
                published_parameters=["a"],
                parameter_versions={"a": {"value": 5.0 + 2 * index}},
            ),
            NATIVE_EXPORT_CLAIM_TTL,
            f"claim-{index}",
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda model: checkpoint(model, None, None), workers))

    assert sorted(claims) == [False, True]
    winner, loser = claims.index(True), claims.index(False)
    _, stored = find(project_id="proj-1", task_id="t1")
    assert stored is not None
    assert stored.claim_id == f"claim-{winner}"
    assert stored.resync_requested is True
    lost = workers[loser].native_export
    held = workers[winner].native_export
    assert lost is not None
    assert held is not None

    # The loser cannot finalize the winner's claim, and the winner cannot hide its values.
    done = {"claim_id": None, "claim_expires_at": None, "status": S.COMPLETED}
    workers[loser].native_export = lost.model_copy(update=done)
    assert checkpoint(workers[loser], None, lost) is False
    workers[winner].native_export = held.model_copy(update=done)
    assert checkpoint(workers[winner], None, held) is True
    _, final = find(project_id="proj-1", task_id="t1")
    assert final is not None
    assert final.status == S.PENDING
    assert final.resync_parameters == ["a"]
    assert _statuses(final) == {"a": S.PENDING}


@pytest.mark.usefixtures("init_db")
def test_refused_checkpoint_does_not_replace_the_task_row() -> None:
    model = _measured(a=5.0)
    model.message = "recorded"
    claim = NativeExportRecord(
        status=S.PENDING,
        revision=4,
        claim_expires_at=now() + NATIVE_EXPORT_CLAIM_TTL,
        claim_id="another-worker",
    )
    model.native_export = claim
    repo, load = _stored_in_mongodb(model)
    restarted = _measured(a=7.0)
    restarted.native_export = NativeExportRecord(status=S.PENDING, revision=1)

    assert _checkpoint_in(repo)(restarted, None, None) is False

    row = load()
    assert row.message == "recorded"
    assert set(row.output_parameters) == {"a"}
    assert row.native_export is not None
    assert row.native_export.claim_id == "another-worker"
    assert row.native_export.claim_expires_at is not None


@pytest.mark.usefixtures("init_db")
def test_a_write_has_the_whole_claim_period(monkeypatch: pytest.MonkeyPatch) -> None:
    start = now()
    elapsed = timedelta(0)

    def advance(seconds: float) -> None:
        nonlocal elapsed
        elapsed += timedelta(seconds=seconds)

    results = "qdash.workflow.execution.task.results"
    for module in ("native_export", "native_export_reconciler", "history_recorder"):
        monkeypatch.setattr(f"{results}.{module}.now", lambda: start + elapsed)
    store = calibration_store()
    model = _measured(a=5.0)
    repo, load = _stored_in_mongodb(model)
    updater, rival = VerifiedUpdater(), VerifiedUpdater()
    refused: list[ReconcileExportOutcome] = []

    def create() -> VerifiedUpdater:
        advance(140)
        return updater

    def write_slowly() -> None:
        # 310 s after the task claimed its export, but only 170 s into the write.
        advance(170)
        refused.extend(
            NativeExportReconciler(store, task_result_repo=repo).reconcile_pending_exports(
                project_id="proj-1", backend=_backend(lambda: rival)
            )
        )

    updater.on_write = write_slowly

    record = _save(model, store, create, _checkpoint_in(repo))

    assert elapsed > NATIVE_EXPORT_CLAIM_TTL
    assert [item.record.status for item in refused] == [S.FAILED]
    assert rival.writes == []
    assert record.status == S.COMPLETED
    stored = load().native_export
    assert stored is not None
    assert (stored.status, stored.claim_expires_at) == (S.COMPLETED, None)


@pytest.mark.usefixtures("init_db")
def test_stale_checkpoint_does_not_replace_a_final_record_of_the_same_attempt() -> None:
    store = calibration_store()
    repo, load = _stored_in_mongodb(
        published_result(
            store,
            {"a": 5.0, "b": 6.0},
            status=S.FAILED,
            attempts=1,
            parameter_outcomes=[NativeExportParameterOutcome(parameter_name="a", status=S.UNKNOWN)],
        )
    )
    reconciler = NativeExportReconciler(store, task_result_repo=repo, claim_ttl=EXPIRED)
    updater = MinimalUpdater()
    checkpoints: list[TaskResultHistoryDocument] = []
    updater.on_write = lambda: checkpoints.append(load())
    publish(store, "t2", {"b": 8.0})

    reconciler.reconcile_task_result(load(), updater=updater, mode="latest")
    updater.on_write = None
    final = load().native_export
    [checkpoint] = checkpoints
    assert checkpoint.native_export is not None
    assert final is not None
    for record in (checkpoint.native_export, final):
        assert (record.status, record.attempts) == (S.UNKNOWN, 2)
    assert checkpoint.native_export.revision < final.revision

    stale = reconciler.reconcile_task_result(checkpoint, updater=updater, mode="latest")
    assert stale.record.status == S.FAILED
    assert load().native_export == final
    assert _statuses(final) == {"a": S.UNKNOWN, "b": S.COMPLETED}

    reconciler.reconcile_task_result(load(), updater=updater, mode="latest")
    assert updater.writes == [{"b": 8.0}]


def test_every_stored_change_is_a_new_revision() -> None:
    store = calibration_store()
    revisions: list[tuple[NativeExportStatus, int]] = []

    class Recording(TaskResults):
        @override
        def update_native_export(self, **kwargs: Any) -> bool:
            stored = super().update_native_export(**kwargs)
            revisions.append((self.stored().status, self.stored().revision))
            return stored

    repo = Recording(published_result(store, {"a": 5.0}, revision=1))
    reconciler = NativeExportReconciler(store, task_result_repo=repo)
    updater = MinimalUpdater()

    # The second refusal changes neither the status nor the attempts.
    for allow in (False, False, True):
        reconciler.reconcile_task_result(repo.load(), updater=updater, allow_unverified_retry=allow)

    assert revisions == [
        (S.UNKNOWN, 2),
        (S.UNKNOWN, 3),
        (S.UNKNOWN, 4),
        (S.COMPLETED, 5),
    ]


@pytest.mark.parametrize("status", [S.PENDING, S.UNKNOWN])
def test_missing_exporter_keeps_an_interrupted_export_uncertain(
    status: NativeExportStatus,
) -> None:
    store = calibration_store()
    history = TaskResults(_measured(a=5.0))
    updater = MinimalUpdater()
    updater.on_write = _interrupt
    model = _measured(a=5.0)

    def checkpoint(task: Any, _record: object, _expected: object) -> bool:
        # Stored as if its claim had expired since.
        record = task.native_export.model_copy(update={"status": status, "claim_expires_at": None})
        if record.revision > 1:
            return True  # Only the first record matters here.
        return history.update_native_export(project_id="proj-1", task_id="t1", native_export=record)

    # The first export wrote and was interrupted before it was counted.
    with pytest.raises(KeyboardInterrupt):
        _save(model, store, lambda: updater, checkpoint)
    updater.on_write = None
    assert history.stored().attempts == 0
    exporters: list[MinimalUpdater | None] = [None, updater]
    reconciler = NativeExportReconciler(
        store,
        task_result_repo=history,
        updater_resolver=lambda _project_id, _record: exporters[0],
    )

    [missing] = reconciler.reconcile_pending_exports(project_id="proj-1")
    assert missing.record.status == S.UNKNOWN
    assert "no longer offers an exporter" in str(missing.record.error)
    assert _statuses(missing.record) == {"a": S.UNKNOWN}

    # The exporter is back; the record is still queued and the write still needs consent.
    exporters.pop(0)
    [refused] = reconciler.reconcile_pending_exports(project_id="proj-1")
    assert refused.record.status == S.UNKNOWN
    assert updater.writes == [{"a": 5.0}]

    [allowed] = reconciler.reconcile_pending_exports(
        project_id="proj-1", allow_unverified_retry=True
    )
    assert allowed.record.status == S.COMPLETED
    assert updater.writes == [{"a": 5.0}] * 2


def test_latest_retry_writes_each_value_once_while_another_stays_unknown() -> None:
    store = calibration_store()
    repo = TaskResults(
        published_result(
            store,
            {"a": 5.0, "b": 6.0},
            status=S.FAILED,
            attempts=1,
            parameter_outcomes=[NativeExportParameterOutcome(parameter_name="a", status=S.UNKNOWN)],
        )
    )
    publish(store, "t2", {"b": 8.0})
    reconciler = NativeExportReconciler(store, task_result_repo=repo)
    updater = MinimalUpdater()

    for _ in range(3):
        outcome = reconciler.reconcile_task_result(repo.load(), updater=updater, mode="latest")
        assert outcome.record.status == S.UNKNOWN
        assert _statuses(outcome.record) == {"a": S.UNKNOWN, "b": S.COMPLETED}
        assert outcome.record.parameter_versions["a"]["task_id"] == "t1"
        assert outcome.record.parameter_versions["b"]["task_id"] == "t2"

    assert updater.writes == [{"b": 8.0}]


@pytest.mark.parametrize("other", [None, 6.0], ids=["missing", "measured"])
def test_uncertain_superseded_parameter_has_one_outcome(other: float | None) -> None:
    store = calibration_store()
    result = published_result(
        store,
        {"a": 5.0, "b": other},
        status=S.FAILED,
        attempts=1,
        parameter_outcomes=[NativeExportParameterOutcome(parameter_name="a", status=S.UNKNOWN)],
    )
    publish(store, "t2", {"a": 7.0})

    outcome = NativeExportReconciler(store).reconcile_task_result(result, updater=MinimalUpdater())

    assert [(item.parameter_name, item.status) for item in outcome.record.parameter_outcomes] == [
        ("a", S.UNKNOWN),
        ("b", S.NOT_APPLICABLE if other is None else S.COMPLETED),
    ]
    assert outcome.superseded_parameters == ()
    assert outcome.record.status == S.UNKNOWN


# A backend writes only to the project and chip it was configured for.


@pytest.mark.parametrize(
    "scope", [{"project_id": "proj-2"}, {"chip_id": "chip-2"}], ids=["project", "chip"]
)
def test_backend_of_another_target_is_refused(
    scope: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0})
    assert result.native_export is not None
    result.native_export = result.native_export.model_copy(update={"backend": "qubex_emulator"})
    config = {"project_id": "proj-1", "chip_id": "chip-1", "params_dir": str(tmp_path)}
    backend = QubexEmulatorBackend({**config, **scope})
    updater = VerifiedUpdater()
    monkeypatch.setattr(backend, "create_params_updater", lambda _chip_id=None: updater)
    repo = TaskResults(result)
    reconciler = NativeExportReconciler(store, task_result_repo=repo)

    with pytest.raises(ValueError, match="is configured for"):
        reconciler.reconcile_task_result(result, backend=backend)
    with pytest.raises(ValueError, match="is configured for"):
        reconciler.reconcile_pending_exports(project_id="proj-1", backend=backend)
    assert updater.writes == []

    matching = QubexEmulatorBackend(config)
    monkeypatch.setattr(matching, "create_params_updater", lambda _chip_id=None: updater)
    reconciler.reconcile_task_result(result, backend=matching)
    assert updater.native == {"a": 5.0}


def test_shared_backend_is_checked_against_every_result_before_any_export() -> None:
    store = calibration_store()
    first = published_result(store, {"a": 5.0}, task_id="t1")
    second = published_result(store, {"b": 6.0}, task_id="t2")
    assert second.native_export is not None
    second.native_export = second.native_export.model_copy(update={"chip_id": "chip-2"})
    updater = VerifiedUpdater()
    # Attributes name the scope when there is no session config.
    backend = _backend(lambda: updater, chip_id="chip-1")

    with pytest.raises(ValueError, match="configured for chip_id 'chip-1'"):
        NativeExportReconciler(
            store, task_result_repo=TaskResults(first, second)
        ).reconcile_pending_exports(project_id="proj-1", backend=backend)
    assert updater.writes == []


def test_each_result_gets_a_backend_of_its_own_target(monkeypatch: pytest.MonkeyPatch) -> None:
    module = "qdash.workflow.execution.task.results.native_export_reconciler"
    created: list[tuple[str, str, str]] = []

    def create(*, backend: str, config: dict[str, Any]) -> object:
        created.append((backend, config["project_id"], config["chip_id"]))
        return _backend(VerifiedUpdater)

    monkeypatch.setattr(f"{module}.create_backend", create)
    for backend, chip_id in (("fake", "chip-1"), ("other", "chip-2")):
        create_recorded_updater(
            "proj-1", NativeExportRecord(status=S.PENDING, backend=backend, chip_id=chip_id)
        )

    assert created == [("fake", "proj-1", "chip-1"), ("other", "proj-1", "chip-2")]


# Nothing is exported unless the attempt is recorded first.


def _execution() -> ExecutionModel:
    return ExecutionModel(
        project_id="proj-1",
        username="alice",
        name="run",
        execution_id="exec-t1",
        chip_id="chip-1",
        calib_data_path="/tmp/calib",
        tags=[],
        note={},
        status=ExecutionStatusModel.RUNNING,
        start_at=None,
        end_at=None,
        elapsed_time=None,
        message="",
        system_info=SystemInfoModel(),
    )


class _BrokenHistory(InMemoryTaskResultHistoryRepository):
    """Task history whose writes fail."""

    @override
    def save(self, task: Any, execution_model: Any) -> None:
        raise ConnectionError("history unavailable")


def test_measured_result_is_not_exported_without_a_stored_record() -> None:
    recorder = TaskHistoryRecorder(
        task_result_history_repo=cast("Any", _BrokenHistory()),
        chip_history_repo=cast("Any", object()),
    )
    execution = _execution()
    store = calibration_store()
    updater = VerifiedUpdater()
    updater.error = KeyboardInterrupt()
    model = _measured(a=5.0)

    record = _save(
        model,
        store,
        lambda: updater,
        lambda task, _record, expected: recorder.checkpoint_native_export(
            task, execution, expected
        ),
    )

    assert updater.writes == []
    assert record.status == S.FAILED
    assert "could not be stored" in str(record.error)
    [warning] = model.warnings
    assert warning.code == BACKEND_PARAMS_EXPORT_FAILED
    stored = store.read_parameters(TARGET)
    assert stored is not None
    assert stored["a"]["value"] == 5.0
    assert model.output_parameters["a"]["database_updated"] is True


def test_raising_checkpoint_stops_the_export_only() -> None:
    def checkpoint(*_args: object) -> bool:
        raise ConnectionError("history unavailable")

    updater = VerifiedUpdater()

    record = _save(_measured(a=5.0), calibration_store(), lambda: updater, checkpoint)

    assert updater.writes == []
    assert record.status == S.FAILED


class _LosingResults(TaskResults):
    """Task results that stop accepting records after ``accepted`` updates."""

    def __init__(self, *results: QubitTaskModel, accepted: int, error: Exception | None) -> None:
        super().__init__(*results)
        self.accepted = accepted
        self.error = error

    @override
    def update_native_export(self, **kwargs: Any) -> bool:
        if self.accepted > 0:
            self.accepted -= 1
            return super().update_native_export(**kwargs)
        if self.error is not None:
            raise self.error
        return False


@pytest.mark.parametrize("error", [None, ConnectionError("history unavailable")])
@pytest.mark.parametrize("updater_type", UPDATERS)
def test_retry_is_not_written_without_a_stored_record(
    updater_type: type[MinimalUpdater], error: Exception | None
) -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0}, status=S.FAILED, attempts=1)
    updater = updater_type()

    outcome = NativeExportReconciler(
        store, task_result_repo=_LosingResults(result, accepted=0, error=error)
    ).reconcile_task_result(result, updater=updater)

    assert updater.writes == []
    assert outcome.wrote_backend is False
    assert outcome.exported_parameters == ()
    assert outcome.record.status == S.FAILED
    assert "could not be stored" in str(outcome.record.error)


@pytest.mark.parametrize("error", [None, ConnectionError("history unavailable")])
def test_outcome_that_cannot_be_stored_is_reported_and_stays_recoverable(
    error: Exception | None,
) -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0})
    updater = VerifiedUpdater()

    repo = _LosingResults(result, accepted=1, error=error)

    outcome = NativeExportReconciler(store, task_result_repo=repo).reconcile_task_result(
        result, updater=updater
    )

    assert updater.native == {"a": 5.0}
    assert outcome.wrote_backend is True
    assert outcome.record.status == S.FAILED
    assert outcome.record.verified is False
    assert "could not be stored" in str(outcome.record.error)
    assert repo.stored().status == S.PENDING


# Whatever an exporter reports is safe to store, and nothing it returns escapes.


class _SignedUpdater(VerifiedUpdater):
    """Names its files by credential-bearing URLs."""

    def _url(self, name: str) -> str:
        return f"https://u:pw@store.example/{name}?X-Amz-Signature=s1gned&key=k3y"

    @override
    def target_files(self, output_parameters: dict[str, Any]) -> set[str]:
        return {self._url(name) for name in output_parameters}

    @override
    def apply(
        self, qid: str, output_parameters: dict[str, Any], record: ParamsApplyRecord
    ) -> set[str]:
        super().apply(qid, output_parameters, record)
        return self.target_files(output_parameters)

    @override
    def verify(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
        held = super().verify(qid, output_parameters)
        return {self._url(name.removesuffix(".yaml")) for name in held}


@pytest.mark.parametrize("lost", [set(), {"b"}], ids=["verified", "mismatch"])
def test_credentials_in_file_identifiers_are_never_stored(lost: set[str]) -> None:
    store = calibration_store()
    updater = _SignedUpdater()
    updater.lost = lost
    model = _measured(a=5.0, b=6.0)

    record = _save(model, store, lambda: updater)

    assert record.status == (S.PARTIAL if lost else S.COMPLETED)
    assert record.verified_files[0].startswith("https://***@store.example/a")
    assert len(record.verified_files) == 2 - len(lost)
    persisted = record.model_dump_json() + "".join(item.message for item in model.warnings)
    for secret in ("u:pw", "s1gned", "k3y"):
        assert secret not in persisted


class _Unprintable:
    @override
    def __str__(self) -> str:
        raise ValueError("no text")


class _BrokenError(RuntimeError):
    @override
    def __str__(self) -> str:
        raise ValueError("no message")


def _raise_broken(*_args: object) -> set[str]:
    raise _BrokenError


@pytest.mark.parametrize("method", ["target_files", "apply", "verify"])
@pytest.mark.parametrize(
    "response",
    [
        pytest.param(lambda *_args: {_Unprintable()}, id="unprintable-file"),
        pytest.param(lambda *_args: None, id="no-files"),
        pytest.param(_raise_broken, id="unprintable-error"),
    ],
)
def test_broken_exporter_responses_never_escape(
    monkeypatch: pytest.MonkeyPatch, method: str, response: Callable[..., Any]
) -> None:
    updater = VerifiedUpdater()
    monkeypatch.setattr(updater, method, response)
    model = _measured(a=5.0)

    record = _save(model, calibration_store(), lambda: updater)

    assert record.status == S.FAILED
    assert record.error is not None
    assert model.output_parameters["a"]["database_updated"] is True
    assert [warning.code for warning in model.warnings] == [BACKEND_PARAMS_EXPORT_FAILED]


def test_file_identifiers_of_another_type_are_stored_as_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    updater = MinimalUpdater()
    monkeypatch.setattr(updater, "update", lambda *_args: {tmp_path / "a.yaml", 3})

    record = _save(_measured(a=5.0), calibration_store(), lambda: updater)

    assert record.changed_files == sorted([str(tmp_path / "a.yaml"), "3"])


def test_unknown_mode_is_refused() -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0})
    updater = VerifiedUpdater()
    repo = TaskResults(result)
    reconciler = NativeExportReconciler(store, task_result_repo=repo)
    mode = cast("Any", "newest")

    with pytest.raises(ValueError, match="Unknown reconcile mode 'newest'"):
        reconciler.reconcile_task_result(result, updater=updater, mode=mode)
    with pytest.raises(ValueError, match="Unknown reconcile mode 'newest'"):
        reconciler.reconcile_pending_exports(project_id="proj-1", mode=mode)
    assert updater.writes == []
