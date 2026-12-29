"""Tests for QubexBackend parameter synchronization."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

from qdash_qubex.backend import QubexBackend


class RecordingProvider:
    """Calibration data provider returning DB-shaped calibration data."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def get_qubit_calibration_data(self, qid: str) -> dict[str, Any]:
        self.calls.append(qid)
        return {"control_amplitude": {"value": float(qid)}}

    def get_coupling_calibration_data(self, qid: str) -> dict[str, Any]:
        return {}


class RecordingUpdater:
    """Record params updates requested by the backend."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def update(self, qid: str, output_parameters: dict[str, Any]) -> None:
        self.calls.append((qid, output_parameters))


def test_sync_params_before_connect_splits_coupling_qids(monkeypatch) -> None:
    """Coupling sessions must sync each participating qubit before Qubex connects."""
    provider = RecordingProvider()
    updater = RecordingUpdater()

    backend = QubexBackend(
        {
            "project_id": "project-1",
            "chip_id": "64Qv2",
            "qids": ["47-46", "44-45"],
        }
    )
    backend.bind_calibration_data_provider(provider)
    monkeypatch.setattr(backend, "create_params_updater", lambda chip_id=None: updater)

    backend.sync_params_before_connect(chip_id="64Qv2")

    assert sorted(set(provider.calls)) == ["44", "45", "46", "47"]
    assert updater.calls == [
        ("44", {"control_amplitude": {"value": 44.0}}),
        ("45", {"control_amplitude": {"value": 45.0}}),
        ("46", {"control_amplitude": {"value": 46.0}}),
        ("47", {"control_amplitude": {"value": 47.0}}),
    ]


def _syncing_backend(monkeypatch: Any, stored: list[float], updater: Any) -> QubexBackend:
    """A backend whose qubit 0 holds the first ``stored`` value, then each next one."""
    provider = MagicMock()
    provider.get_qubit_calibration_data.side_effect = [
        {"control_amplitude": {"value": value}} for value in stored
    ]
    backend = QubexBackend({"project_id": "project-1", "chip_id": "64Qv2", "qids": ["0"]})
    backend.bind_calibration_data_provider(provider)
    monkeypatch.setattr(backend, "create_params_updater", lambda chip_id=None: updater)
    return backend


def test_a_value_stored_during_the_sync_replaces_the_one_written(monkeypatch: Any) -> None:
    updater = RecordingUpdater()
    backend = _syncing_backend(monkeypatch, [1.0, 2.0, 2.0], updater)

    backend.sync_params_before_connect(chip_id="64Qv2")

    assert [params["control_amplitude"]["value"] for _, params in updater.calls] == [1.0, 2.0]


def test_the_sync_stops_and_warns_when_the_calibration_never_settles(
    monkeypatch: Any, caplog: Any
) -> None:
    updater = RecordingUpdater()
    backend = _syncing_backend(monkeypatch, [1.0, 2.0, 3.0, 4.0], updater)

    backend.sync_params_before_connect(chip_id="64Qv2")

    assert len(updater.calls) == 3
    assert "kept changing" in caplog.text


def test_saving_the_note_leaves_the_params_files_alone(monkeypatch: Any, tmp_path: Any) -> None:
    store = MagicMock()
    store.latest_master_note.return_value = None
    store.create_master_note.return_value = {}
    backend = QubexBackend({"chip_id": "64Qv2", "qids": ["0"]}, calibration_note_store=store)
    sync = MagicMock()
    monkeypatch.setattr(backend, "sync_params_before_connect", sync)
    monkeypatch.setattr(backend, "ensure_mux_mapping_compatible", MagicMock())

    backend.save_note("alice", "64Qv2", str(tmp_path), "exec-1", "manager", "project-1")
    sync.assert_not_called()

    config = MagicMock(
        chip_id="64Qv2", calib_data_path=str(tmp_path), shared_data_dir=str(tmp_path)
    )
    backend.prepare_for_execution(config, "manager")
    sync.assert_called_once_with(chip_id="64Qv2")


def test_connect_passes_readout_duration_to_experiment(monkeypatch: Any) -> None:
    experiment = MagicMock()
    factory = MagicMock(return_value=experiment)
    monkeypatch.setattr("qubex.Experiment", factory)
    backend = QubexBackend(
        {
            "task_type": "qubit",
            "qids": ["0"],
            "chip_id": "chip-1",
            "classifier_dir": "classifiers",
            "readout_duration": 2048.0,
        }
    )

    backend.connect()

    assert factory.call_args.kwargs["readout_duration"] == 2048.0
    experiment.connect.assert_called_once_with()
