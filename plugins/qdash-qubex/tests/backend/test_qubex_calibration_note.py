"""Qubex calibration-note persistence keeps transition-specific entries."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import pytest

from qdash.plugin_sdk import DeferredCalibrationNoteCapability
from qdash.workflow.backends.adapters import resolve_backend_capability
from qdash_qubex.backend import QubexBackend
from qdash_qubex.backend.capabilities import QubexCalibrationNotes
from qdash_qubex.tasks.one_qubit_coarse.check_rabi import CheckRabi
from qdash_qubex.tasks.one_qubit_fine.check_ef_chevron import CheckEFChevron
from qdash_qubex.tasks.one_qubit_fine.check_fh_chevron import CheckFHChevron


def test_update_note_keeps_base_and_transition_labels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = MagicMock()
    backend = QubexBackend({}, calibration_note_store=store)
    monkeypatch.setattr(
        backend,
        "get_note",
        lambda: json.dumps(
            {
                "rabi_params": {
                    "Q00": {"r2": 0.9},
                    "Q00-ef": {"r2": 0.95},
                    "Q00-fh": {"r2": 0.94},
                    "Q01-ef": {},
                },
                "hpi_params": {"Q00-ef": {"amplitude": 0.2}, "Q01-ef": {}},
                "state_params": {"Q00": {"centers": {}}, "Q01": {}},
                "cr_params": {"Q00-Q01": {"duration": 128}},
            }
        ),
    )
    monkeypatch.setattr(
        "qdash_qubex.backend.labels.qid_to_label_from_chip",
        lambda *_args, **_kwargs: "Q00",
    )

    backend.update_note(
        username="alice",
        chip_id="chip",
        calib_dir="/tmp/calib",
        execution_id="exec",
        task_manager_id="manager",
        project_id="project",
        qid="0",
    )

    saved = store.merge_master_note.call_args.kwargs["note"]
    assert saved == {
        "rabi_params": {
            "Q00": {"r2": 0.9},
            "Q00-ef": {"r2": 0.95},
            "Q00-fh": {"r2": 0.94},
        },
        "hpi_params": {"Q00-ef": {"amplitude": 0.2}},
        "state_params": {"Q00": {"centers": {}}},
    }


def test_prepare_for_execution_creates_the_qubex_directories(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Qubex, not the core runner, creates its classifier and calibration note directories."""
    classifier_dir = tmp_path / "shared" / "classifier"
    calib_dir = tmp_path / "executions" / "exec-1"
    store = MagicMock()
    store.latest_master_note.return_value = None
    store.create_master_note.return_value = {}
    backend = QubexBackend({"classifier_dir": str(classifier_dir)}, calibration_note_store=store)
    monkeypatch.setattr(backend, "ensure_mux_mapping_compatible", MagicMock())
    monkeypatch.setattr(backend, "_sync_qubit_params_from_db", MagicMock())
    config = SimpleNamespace(
        username="alice",
        chip_id="chip",
        calib_data_path=str(calib_dir),
        execution_id="exec-1",
        project_id="project",
    )

    backend.prepare_for_execution(cast("Any", config), "manager")

    assert classifier_dir.is_dir()
    assert (calib_dir / "calib_note" / "manager.json").is_file()
    # The backend creates the note its execution starts from; QDash only asks for updates.
    store.create_master_note.assert_called_once()


@pytest.mark.parametrize(
    ("task", "published"),
    [(None, True), (CheckRabi(), True), (CheckEFChevron(), False), (CheckFHChevron(), False)],
)
def test_a_task_that_only_restores_pulses_publishes_no_note(task: Any, published: bool) -> None:
    backend = MagicMock()

    QubexCalibrationNotes(backend=backend).update_note(
        "alice", "chip", "/tmp/calib", "exec", "manager", project_id="project", qid="0", task=task
    )

    assert backend.extract_note.called is published
    assert backend.publish_note.called is published


def test_extracting_a_note_publishes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    store = MagicMock()
    backend = QubexBackend({}, calibration_note_store=store)
    live = {"rabi_params": {"Q00": {"r2": 0.9}, "Q01": {"r2": 0.8}}}
    monkeypatch.setattr(backend, "get_note", lambda: json.dumps(live))
    monkeypatch.setattr(
        "qdash_qubex.backend.labels.qid_to_label_from_chip", lambda *_args, **_kwargs: "Q00"
    )
    notes = resolve_backend_capability(backend, DeferredCalibrationNoteCapability)
    assert notes is not None

    note = notes.extract_note(chip_id="chip", execution_id="exec", project_id="project", qid="0")

    assert note == {"rabi_params": {"Q00": {"r2": 0.9}}}
    store.merge_master_note.assert_not_called()

    # The driver publishes it from a backend that never connected.
    driver = resolve_backend_capability(
        QubexBackend({}, calibration_note_store=store), DeferredCalibrationNoteCapability
    )
    assert driver is not None
    driver.publish_note(
        note=note, username="alice", chip_id="chip", execution_id="exec", project_id="project"
    )
    store.merge_master_note.assert_called_once_with(
        project_id="project", username="alice", chip_id="chip", execution_id="exec", note=note
    )
