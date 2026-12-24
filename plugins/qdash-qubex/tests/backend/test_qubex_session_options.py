"""The Qubex backends derive their own session settings from QDash's generic session config."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from qdash_qubex_emulator.backend.adapter import QubexEmulatorBackend

if TYPE_CHECKING:
    from pathlib import Path

from qdash.plugin_sdk import RunParameterModel
from qdash_qubex.backend import QubexBackend
from qdash_qubex.backend.session_options import resolve_readout_duration, session_option
from qdash_qubex.config.constants import DEFAULT_READOUT_DURATION
from qdash_qubex.config.paths import get_qubex_paths


def _execution(tmp_path: Path) -> Any:
    return SimpleNamespace(
        username="alice",
        chip_id="chip-1",
        calib_data_path=str(tmp_path / "executions" / "exec-1"),
        execution_id="exec-1",
        project_id="project-1",
        shared_data_dir=str(tmp_path / "shared"),
    )


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({}, float(DEFAULT_READOUT_DURATION)),
        ({"readout_duration": 512, "default_run_parameters": {"readout_duration": 2048}}, 512.0),
        ({"default_run_parameters": {"readout_duration": {"value": 2048}}}, 2048.0),
        (
            {"default_run_parameters": {"readout_duration": RunParameterModel(value=384)}},
            384.0,
        ),
        ({"default_run_parameters": {"readout_duration": 768}}, 768.0),
        ({"default_run_parameters": {"readout_duration": {"unit": "ns"}}}, 1024.0),
        (
            {
                "default_run_parameters": {"shots": {"value": 1}},
                "backend_options": {"readout_duration": 256},
            },
            256.0,
        ),
    ],
)
def test_readout_duration_resolves_from_the_most_specific_source(
    config: dict[str, Any], expected: float
) -> None:
    assert resolve_readout_duration(config) == expected


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf"), "long"])
def test_a_shared_readout_duration_must_be_finite_and_positive(value: object) -> None:
    with pytest.raises(ValueError, match="readout_duration must be finite and positive"):
        resolve_readout_duration({"default_run_parameters": {"readout_duration": {"value": value}}})


@pytest.mark.parametrize("value", [0, float("nan"), "long", True, [1024]])
def test_an_explicit_readout_duration_must_be_finite_and_positive(value: object) -> None:
    with pytest.raises(ValueError, match="readout_duration must be finite and positive"):
        resolve_readout_duration({"readout_duration": value})


def test_top_level_keys_win_over_backend_options() -> None:
    config = {"muxes": None, "backend_options": {"muxes": [1], "note_path": "n.json"}}

    assert session_option(config, "muxes") is None
    assert session_option(config, "note_path") == "n.json"
    assert session_option({}, "muxes") is None


def test_qubex_prepare_derives_note_and_classifier_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = QubexBackend({"task_type": "qubit", "qids": ["0"], "chip_id": "chip-1"})
    monkeypatch.setattr(backend, "ensure_mux_mapping_compatible", MagicMock())
    monkeypatch.setattr(backend, "save_note", MagicMock())
    experiment = MagicMock()
    factory = MagicMock(return_value=experiment)
    monkeypatch.setattr("qubex.Experiment", factory)
    monkeypatch.setattr(
        "qdash_qubex.backend.adapter.prepare_qubex_params_overlay",
        MagicMock(return_value=SimpleNamespace(path=tmp_path / "overlay")),
    )

    backend.prepare_for_execution(_execution(tmp_path), "manager-1")
    backend.connect()

    kwargs = factory.call_args.kwargs
    assert (tmp_path / "shared" / "classifier").is_dir()
    assert kwargs["classifier_dir"] == str(tmp_path / "shared" / "classifier")
    assert kwargs["calib_note_path"] == str(
        tmp_path / "executions" / "exec-1" / "calib_note" / "manager-1.json"
    )
    assert kwargs["readout_duration"] == float(DEFAULT_READOUT_DURATION)
    assert kwargs["muxes"] is None


def test_qubex_explicit_settings_win_over_derived_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = QubexBackend(
        {
            "task_type": "qubit",
            "qids": ["0"],
            "chip_id": "chip-1",
            "default_run_parameters": {"readout_duration": {"value": 2048, "value_type": "float"}},
            "backend_options": {
                "classifier_dir": str(tmp_path / "own-classifiers"),
                "note_path": "own-note.json",
                "muxes": [0],
            },
        }
    )
    monkeypatch.setattr(backend, "ensure_mux_mapping_compatible", MagicMock())
    monkeypatch.setattr(backend, "save_note", MagicMock())
    factory = MagicMock(return_value=MagicMock())
    monkeypatch.setattr("qubex.Experiment", factory)
    monkeypatch.setattr(
        "qdash_qubex.backend.adapter.prepare_qubex_params_overlay",
        MagicMock(return_value=SimpleNamespace(path=tmp_path / "overlay")),
    )

    backend.prepare_for_execution(_execution(tmp_path), "manager-1")
    backend.connect()

    kwargs = factory.call_args.kwargs
    assert (tmp_path / "own-classifiers").is_dir()
    assert not (tmp_path / "shared").exists()
    assert kwargs["classifier_dir"] == str(tmp_path / "own-classifiers")
    assert kwargs["calib_note_path"] == "own-note.json"
    assert kwargs["readout_duration"] == 2048.0
    assert kwargs["muxes"] == [0]


def test_qubex_connect_without_execution_needs_a_classifier_dir() -> None:
    backend = QubexBackend({"task_type": "qubit", "qids": ["0"], "chip_id": "chip-1"})
    backend._mux_mapping = MagicMock()

    with pytest.raises(ValueError, match="classifier_dir must be provided in config"):
        backend.connect()


def test_emulator_prepare_derives_note_and_classifier_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    experiment = MagicMock()
    factory = MagicMock(return_value=experiment)
    monkeypatch.setattr("qdash_qubex_emulator.backend.simulator.QubexEmulatorExperiment", factory)
    backend = QubexEmulatorBackend(
        {
            "task_type": "qubit",
            "qids": ["0"],
            "chip_id": "chip-1",
            "backend_options": {"muxes": [0]},
        }
    )

    backend.prepare_for_execution(_execution(tmp_path), "manager-1")
    backend.connect()

    kwargs = factory.call_args.kwargs
    assert (tmp_path / "shared" / "classifier").is_dir()
    assert kwargs["classifier_dir"] == str(tmp_path / "shared" / "classifier")
    assert kwargs["calib_note_path"] == str(
        tmp_path / "executions" / "exec-1" / "calib_note" / "manager-1.json"
    )
    assert kwargs["readout_duration"] == float(DEFAULT_READOUT_DURATION)
    assert kwargs["muxes"] == [0]


def test_emulator_without_execution_keeps_its_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = MagicMock(return_value=MagicMock())
    monkeypatch.setattr("qdash_qubex_emulator.backend.simulator.QubexEmulatorExperiment", factory)

    QubexEmulatorBackend({"chip_id": "chip-1"}).connect()

    kwargs = factory.call_args.kwargs
    assert kwargs["classifier_dir"] == "."
    assert kwargs["calib_note_path"] == str(get_qubex_paths().default_calib_note_path)
