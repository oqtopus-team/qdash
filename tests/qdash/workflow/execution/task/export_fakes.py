"""Native parameter exporters and a stored calibration target shared by the export tests."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any

from typing_extensions import override

from qdash.common.utils.datetime import now
from qdash.datamodel.task import (
    RECOVERABLE_NATIVE_EXPORT_STATUSES,
    NativeExportRecord,
    NativeExportStatus,
    QubitTaskModel,
)
from qdash.plugin_sdk import (
    ParamsApplyRecord,
    ParamsFieldUndo,
    ParamsFileUndo,
    ParamsRollbackResult,
)
from qdash.repository.calibration_state import (
    CalibrationTarget,
    CalibrationWriteOptions,
    InMemoryCalibrationStateStore,
)
from qdash.workflow.execution.task.results.native_export import parameter_version

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime


TARGET = CalibrationTarget(project_id="proj-1", chip_id="chip-1", qid="1", target_type="qubit")


def _value(parameter: Any) -> Any:
    """A task hands an exporter parameter models, and the database hands it dicts."""
    return parameter["value"] if isinstance(parameter, dict) else parameter.value


class MinimalUpdater:
    """An exporter that can only write; it reports no changed files.

    ``on_write`` runs after each write, as a concurrent writer or an interruption would.
    """

    def __init__(self) -> None:
        self.native: dict[str, Any] = {}
        self.writes: list[dict[str, Any]] = []
        self.error: BaseException | None = None
        self.on_write: Callable[[], None] | None = None

    def update(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
        self.writes.append({name: _value(item) for name, item in output_parameters.items()})
        if self.error is not None:
            raise self.error
        self.native.update(self.writes[-1])
        if self.on_write is not None:
            self.on_write()
        return set()


class VerifiedUpdater(MinimalUpdater):
    """An exporter with one file per mapped parameter that reads its writes back.

    ``fail_at`` raises once the writes before that parameter have landed, ``lost`` parameters
    are never written.
    """

    def __init__(self, unmapped: set[str] | None = None) -> None:
        super().__init__()
        self.unmapped = unmapped or set()
        self.fail_at: str | None = None
        self.lost: set[str] = set()

    def target_files(self, output_parameters: dict[str, Any]) -> set[str]:
        return {f"{name}.yaml" for name in output_parameters if name not in self.unmapped}

    @override
    def update(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
        return self.apply(qid, output_parameters, ParamsApplyRecord())

    def apply(
        self, qid: str, output_parameters: dict[str, Any], record: ParamsApplyRecord
    ) -> set[str]:
        self.writes.append({name: _value(item) for name, item in output_parameters.items()})
        if self.error is not None:
            raise self.error
        changed = set()
        for name, value in sorted(self.writes[-1].items()):
            if name == self.fail_at:
                raise OSError(f"disk full while writing {name}.yaml")
            if name not in self.lost and self.native.get(name) != value:
                had, previous = name in self.native, self.native.get(name)
                record.files[f"{name}.yaml"] = ParamsFileUndo(
                    existed=had,
                    previous_data={},
                    fields={name: ParamsFieldUndo(had_value=had, previous=previous, written=value)},
                )
                self.native[name] = value
                changed.add(f"{name}.yaml")
        if self.on_write is not None:
            self.on_write()
        return changed

    def rollback(self, record: ParamsApplyRecord) -> ParamsRollbackResult:
        conflicts, restored = [], []
        for name, change in [
            item for undo in record.files.values() for item in undo.fields.items()
        ]:
            if self.native.get(str(name)) != change.written:
                conflicts.append(str(name))
                continue
            if change.had_value:
                self.native[str(name)] = change.previous
            else:
                del self.native[str(name)]
            restored.append(str(name))
        return ParamsRollbackResult(restored=tuple(restored), conflicts=tuple(conflicts))

    def verify(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
        return {
            f"{name}.yaml"
            for name, item in output_parameters.items()
            if self.native.get(name) == _value(item)
        }


def calibration_store(data: dict[str, Any] | None = None) -> InMemoryCalibrationStateStore:
    """A calibration state store holding ``TARGET``."""
    store = InMemoryCalibrationStateStore()
    store.seed(TARGET, data or {})
    return store


def publish(
    store: InMemoryCalibrationStateStore, task_id: str, values: dict[str, float | None]
) -> dict[str, Any]:
    """Store ``values`` as ``task_id`` published them and return them as stored."""
    written = store.apply_parameters(
        TARGET,
        {
            name: {
                "value": value,
                "unit": "GHz",
                "execution_id": f"exec-{task_id}",
                "task_id": task_id,
            }
            for name, value in values.items()
        },
        CalibrationWriteOptions(username="alice", source="workflow"),
    )
    return written.updated_values


class TaskResults:
    """Task results by ID, as the history repository stores their export records.

    Like MongoDB it holds and returns copies, so a caller's object goes stale once its record
    is updated; ``load`` reads the stored one.
    """

    def __init__(self, *results: QubitTaskModel) -> None:
        self._lock = threading.Lock()
        self._results = {result.task_id: result.model_copy(deep=True) for result in results}

    def load(self, task_id: str = "t1") -> QubitTaskModel:
        return self._results[task_id].model_copy(deep=True)

    def stored(self, task_id: str = "t1") -> NativeExportRecord:
        record = self.load(task_id).native_export
        assert record is not None
        return record

    def update_native_export(
        self,
        *,
        project_id: str | None,
        task_id: str,
        native_export: NativeExportRecord,
        expected: NativeExportRecord | None = None,
        unclaimed_at: datetime | None = None,
    ) -> bool:
        with self._lock:
            stored = self.load(task_id).native_export
            if stored is None or expected is None:
                if stored is not expected:
                    return False
            elif not stored.is_revision_of(expected) or (
                unclaimed_at is not None and stored.is_claimed(unclaimed_at)
            ):
                return False
            self._results[task_id].native_export = native_export.model_copy(deep=True)
            return True

    def find_native_export(
        self, *, project_id: str | None, task_id: str
    ) -> tuple[bool, NativeExportRecord | None]:
        with self._lock:
            if task_id not in self._results:
                return False, None
            return True, self.load(task_id).native_export

    def insert_task_result_if_absent(self, task: QubitTaskModel, _execution: object) -> bool:
        with self._lock:
            if task.task_id in self._results:
                return False
            self._results[task.task_id] = task.model_copy(deep=True)
            return True

    def mark_native_export_resync_requested(
        self,
        *,
        project_id: str | None,
        task_id: str,
        published_parameters: Sequence[str],
        claimed_at: datetime | None = None,
    ) -> bool:
        with self._lock:
            entry = self._results.get(task_id)
            stored = entry.native_export if entry is not None else None
            if entry is None or stored is None or stored.claim_id is None:
                return False
            if not stored.is_claimed(claimed_at or now()):
                return False
            entry.native_export = stored.with_publication(published_parameters)
            return True

    def list_pending_native_exports(
        self,
        *,
        project_id: str | None,
        chip_id: str | None = None,
        execution_id: str | None = None,
        statuses: Sequence[NativeExportStatus] = RECOVERABLE_NATIVE_EXPORT_STATUSES,
    ) -> list[QubitTaskModel]:
        return [
            result.model_copy(deep=True)
            for result in self._results.values()
            if result.native_export is not None and result.native_export.status in statuses
        ]


def published_result(
    store: InMemoryCalibrationStateStore,
    values: dict[str, float | None],
    *,
    task_id: str = "t1",
    status: NativeExportStatus = NativeExportStatus.PENDING,
    **fields: Any,
) -> QubitTaskModel:
    """A task result that published ``values`` and whose export ended with ``status``."""
    stored = publish(store, task_id, values)
    return QubitTaskModel(
        project_id="proj-1",
        task_id=task_id,
        qid="1",
        native_export=NativeExportRecord(
            status=status,
            backend="fake",
            chip_id="chip-1",
            qid="1",
            target_type="qubit",
            published_parameters=sorted(stored),
            parameter_versions={name: parameter_version(item) for name, item in stored.items()},
            **fields,
        ),
    )
