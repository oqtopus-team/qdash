"""Qubex calibration-note persistence keeps transition-specific entries."""

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from qubex.experiment.models.calibration_note import CalibrationNote

from qdash.common.mux_mapping import MuxMapping
from qdash.plugin_sdk import DeferredCalibrationNoteCapability
from qdash.workflow.backends.adapters import resolve_backend_capability
from qdash_qubex.backend import QubexBackend
from qdash_qubex.backend.capabilities import QubexCalibrationNotes
from qdash_qubex.tasks._runtime.context_restore import (
    CR_CONTEXT_INPUTS,
    EF_RABI_CONTEXT_PARAMETERS,
    RABI_CONTEXT_PARAMETERS,
)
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


class NoteStore:
    """A ``CalibrationNoteStore`` with the one master note of an execution."""

    def __init__(self, note: dict[str, dict[str, Any]]) -> None:
        self.note = note

    def latest_master_note(self, **_: Any) -> dict[str, Any]:
        return deepcopy(self.note)

    def create_master_note(self, **_: Any) -> dict[str, Any]:
        return deepcopy(self.note)

    def merge_master_note(self, *, note: dict[str, dict[str, Any]], **_: Any) -> None:
        for category, entries in note.items():
            merged = {**self.note.get(category, {}), **entries}
            self.note[category] = {k: v for k, v in merged.items() if v is not None}


@pytest.mark.parametrize(
    ("qid", "names", "removed"),
    [
        ("0", ["control_amplitude"], {"rabi_params": {"Q00": None}}),
        ("0", [p.name for p in RABI_CONTEXT_PARAMETERS], {"rabi_params": {"Q00": None}}),
        ("0", [p.name for p in EF_RABI_CONTEXT_PARAMETERS], {"rabi_params": {"Q00-ef": None}}),
        (
            "0",
            ["hpi_amplitude", "hpi_duration", "pi_amplitude", "pi_duration"],
            {"hpi_params": {"Q00": None}, "pi_params": {"Q00": None}},
        ),
        (
            "0",
            ["ef_hpi_amplitude", "ef_pi_duration"],
            {"hpi_params": {"Q00-ef": None}, "pi_params": {"Q00-ef": None}},
        ),
        (
            "0",
            ["drag_hpi_beta", "drag_pi_amplitude"],
            {"drag_hpi_params": {"Q00": None}, "drag_pi_params": {"Q00": None}},
        ),
        ("0", ["average_readout_fidelity", "readout_fidelity_0"], {"state_params": {"Q00": None}}),
        ("0", ["ef_readout_fidelity_f"], {"state_params": {"Q00": None}}),
        ("0-1", list(CR_CONTEXT_INPUTS), {"cr_params": {"Q00-Q01": None}}),
        ("0-1", ["zx90_gate_time"], {"cr_params": {"Q00-Q01": None}}),
        # No entry of the note holds these.
        ("0", ["t1", "qubit_frequency", "coarse_control_amplitude", "x90_gate_fidelity"], None),
        ("0-1", ["zx90_gate_fidelity", "static_zz_interaction"], None),
    ],
)
def test_clearing_parameters_removes_the_entries_that_hold_them(
    monkeypatch: pytest.MonkeyPatch, qid: str, names: list[str], removed: dict[str, Any] | None
) -> None:
    monkeypatch.setattr("qdash_qubex.backend.labels._get_chip_size", lambda *_: 64)
    store = MagicMock()
    notes = QubexCalibrationNotes(backend=QubexBackend({}, calibration_note_store=store))

    notes.clear_note(
        parameter_names=names,
        username="alice",
        chip_id="chip",
        execution_id="exec",
        project_id="project",
        qid=qid,
    )

    if removed is None:
        store.merge_master_note.assert_not_called()
    else:
        store.merge_master_note.assert_called_once_with(
            project_id="project",
            username="alice",
            chip_id="chip",
            execution_id="exec",
            note=removed,
        )


SCOPE = {"username": "alice", "chip_id": "chip", "execution_id": "exec", "project_id": "project"}


class Session:
    """Keeps its calibration note as Qubex does: loaded from its file, and saved back to it."""

    def __init__(self, **kwargs: Any) -> None:
        self.calib_note = CalibrationNote("chip", file_path=kwargs["calib_note_path"])

    def connect(self) -> None: ...

    def disconnect(self) -> None: ...


def prepared(
    monkeypatch: pytest.MonkeyPatch, root: Path, store: NoteStore, **options: Any
) -> QubexBackend:
    """A backend with its own directory ``root``, ready to connect a :class:`Session`."""
    (root / "params").mkdir(parents=True)
    monkeypatch.setattr("qdash_qubex.backend.labels._get_chip_size", lambda *_: 64)
    monkeypatch.setattr("qdash_qubex.backend.adapter.experiment_class", lambda: Session)
    backend = QubexBackend(
        {
            "qids": ["0"],
            "chip_id": "chip",
            "config_dir": str(root),
            "params_dir": str(root / "params"),
            "classifier_dir": str(root / "classifier"),
            **options,
        },
        calibration_note_store=cast("Any", store),
        mux_mapping=MuxMapping.legacy(),
    )
    monkeypatch.setattr(backend, "_sync_qubit_params_from_db", MagicMock())
    config = SimpleNamespace(**SCOPE, calib_data_path=str(root / "exec"))
    backend.prepare_for_execution(cast("Any", config), "manager")
    return backend


def live_note(backend: QubexBackend) -> Any:
    """The real ``CalibrationNote`` of the session, untyped: the tests note partial entries."""
    return cast("Any", backend.get_instance()).calib_note


def update_note(backend: QubexBackend) -> None:
    backend.update_note(**SCOPE, calib_dir="", task_manager_id="manager", qid="0")


@pytest.mark.parametrize("cleared", [False, True], ids=["prior kept", "prior removed"])
@pytest.mark.parametrize("where", ["derived", "top level", "backend_options"])
def test_a_new_session_starts_from_the_master_note(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, where: str, cleared: bool
) -> None:
    """Qubex saves its note to the file after each task, with what QDash refused to publish."""
    own = tmp_path / "own" / "note.json"
    options: dict[str, Any] = {
        "derived": {},
        "top level": {"note_path": str(own)},
        "backend_options": {"backend_options": {"note_path": str(own)}},
    }[where]
    prior, other = {"amplitude": 0.4}, {"amplitude": 0.6}
    store = NoteStore({"pi_params": {"Q00": prior, "Q01": other}, "hpi_params": {"Q00": other}})
    backend = prepared(monkeypatch, tmp_path / "worker", store, **options)
    backend.connect()
    note = live_note(backend)
    assert note.pi_params["Q00"] == prior
    note.update_pi_param("Q00", {"amplitude": 0.5})
    note.save()
    assert own.exists() is (where != "derived")

    if cleared:
        QubexCalibrationNotes(backend=backend).clear_note(
            parameter_names=["pi_amplitude"], qid="0", **SCOPE
        )
    backend.disconnect()
    backend.connect()

    pi = {"Q01": other} if cleared else {"Q00": prior, "Q01": other}
    assert live_note(backend).pi_params == pi
    update_note(backend)
    assert store.note == {"pi_params": pi, "hpi_params": {"Q00": other}}


def test_a_session_publishes_only_the_entries_it_changed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = NoteStore({"rabi_params": {"Q00": {"r2": 0.9}}})
    first, second = (prepared(monkeypatch, tmp_path / name, store) for name in ("a", "b"))
    first.connect()
    second.connect()
    # Newer than what both sessions loaded.
    store.note["rabi_params"]["Q00"] = {"r2": 0.95}
    for backend, amplitude in ((first, 0.4), (second, 0.6)):
        live_note(backend).update_pi_param("Q00", {"amplitude": amplitude})
        update_note(backend)
    merge = MagicMock(wraps=store.merge_master_note)
    monkeypatch.setattr(store, "merge_master_note", merge)

    # The first session still holds the 0.4 it measured.
    update_note(first)
    merge.assert_not_called()
    live_note(first).update_hpi_param("Q00", {"amplitude": 0.2})
    update_note(first)
    assert merge.call_args.kwargs["note"].keys() == {"hpi_params"}
    assert store.note["pi_params"]["Q00"]["amplitude"] == 0.6
    assert store.note["rabi_params"] == {"Q00": {"r2": 0.95}}

    # Measuring the same value again publishes it again: Qubex notes the later time.
    again = {"amplitude": 0.4, "timestamp": "2099-01-01 00:00:00"}
    live_note(first).update_pi_param("Q00", again)
    update_note(first)
    assert store.note["pi_params"]["Q00"]["amplitude"] == 0.4
