"""Finishing a run exports the calibration note only for backends that keep one."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar
from unittest.mock import MagicMock

from typing_extensions import override

from qdash.plugin_sdk import BackendCapability, BaseBackend, CalibrationNoteCapability
from qdash.workflow.service._internal.runtime import ExecutionRuntime
from qdash.workflow.service._internal.settings import GitHubPolicy, RuntimeSettings

if TYPE_CHECKING:
    import pytest

LIFECYCLE = "qdash.workflow.service._internal.runtime.execution_lifecycle"


@dataclass(frozen=True)
class _Notes(CalibrationNoteCapability):
    @override
    def save_note(self, *args: Any, **kwargs: Any) -> None:
        pass

    @override
    def update_note(self, *args: Any, **kwargs: Any) -> None:
        pass


class _Backend(BaseBackend):
    name = "note-test"

    @override
    def connect(self) -> None:
        pass

    @override
    def disconnect(self) -> None:
        pass

    @override
    def get_instance(self) -> object:
        return object()


class _NoteBackend(_Backend):
    capabilities: ClassVar[tuple[BackendCapability, ...]] = (_Notes(),)


def _finish(monkeypatch: pytest.MonkeyPatch, backend: BaseBackend | None) -> MagicMock:
    export = MagicMock()
    monkeypatch.setattr(f"{LIFECYCLE}.export_calibration_note", export)
    monkeypatch.setattr(f"{LIFECYCLE}.finalize_stale_running_tasks", MagicMock())
    monkeypatch.setattr(f"{LIFECYCLE}.get_run_logger", MagicMock)
    monkeypatch.setattr(f"{LIFECYCLE}.push_to_github_if_configured", MagicMock(return_value=None))
    runtime = ExecutionRuntime(
        RuntimeSettings(
            username="alice",
            chip_id="chip-1",
            project_id="project-1",
            backend_name="note-test",
            github=GitHubPolicy.disabled(),
        )
    )
    runtime.execution_record = MagicMock()
    runtime._runner = MagicMock(_backend=backend, _task_context=SimpleNamespace(id="manager"))
    monkeypatch.setattr(runtime, "_release_resources", MagicMock())

    runtime.finish_calibration(update_chip_history=False, export_note_to_file=True)
    return export


def test_note_export_is_skipped_for_a_backend_without_calibration_notes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _finish(monkeypatch, _Backend()).assert_not_called()


def test_note_export_runs_for_a_backend_with_calibration_notes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _finish(monkeypatch, _NoteBackend()).assert_called_once()
