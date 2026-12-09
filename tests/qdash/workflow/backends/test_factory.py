"""Tests for building the session backend of a calibration execution."""

from typing import get_type_hints
from unittest.mock import MagicMock, patch

import pytest

from qdash.workflow.backends.base import BackendSessionConfig
from qdash.workflow.backends.factory import create_backend_for_execution
from qdash.workflow.backends.qubex import QubexBackend
from qdash.workflow.engine.config import CalibConfig

FACTORY = "qdash.workflow.backends.factory.create_backend"


def _config(
    backend_name: str,
    *,
    muxes: list[int] | None = None,
    configuration_mode: str | None = None,
) -> CalibConfig:
    return CalibConfig(
        username="alice",
        chip_id="chip-1",
        qids=["0", "1"],
        execution_id="exec-1",
        project_id="project-1",
        backend_name=backend_name,
        muxes=muxes,
        configuration_mode=configuration_mode,
    )


def test_session_config_carries_execution_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    config = _config("fake", muxes=[3], configuration_mode="ge-ef-cr")
    backend = MagicMock()
    backend.name = "fake"
    factory = MagicMock(return_value=backend)
    monkeypatch.setattr(FACTORY, factory)

    assert create_backend_for_execution(config, "manager-1") is backend

    kwargs = factory.call_args.kwargs
    assert kwargs["backend"] == "fake"
    assert kwargs["mux_mapping"] is config.mux_mapping
    session = kwargs["config"]
    assert session["task_type"] == "qubit"
    assert session["note_path"] == f"{config.calib_data_path}/calib_note/manager-1.json"
    assert session["classifier_dir"] == config.classifier_dir
    assert session["muxes"] == [3]
    assert session["configuration_mode"] == "ge-ef-cr"
    backend.prepare_for_execution.assert_called_once_with(config, "manager-1")


def test_optional_session_keys_are_omitted_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = MagicMock(return_value=MagicMock(name="backend"))
    monkeypatch.setattr(FACTORY, factory)

    create_backend_for_execution(_config("fake"), "manager-1")

    session = factory.call_args.kwargs["config"]
    assert "muxes" not in session
    assert "configuration_mode" not in session
    assert "backend_options" not in session


def test_backend_options_reach_the_session_config(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = MagicMock(return_value=MagicMock(name="backend"))
    monkeypatch.setattr(FACTORY, factory)
    config = _config("custom")
    config.backend_options = {"rack": "B", "shots_cap": 1024}

    create_backend_for_execution(config, "manager-1")

    session = factory.call_args.kwargs["config"]
    assert session["backend_options"] == {"rack": "B", "shots_cap": 1024}
    assert session["backend_options"] is not config.backend_options


def test_backend_is_prepared_before_it_is_returned(monkeypatch: pytest.MonkeyPatch) -> None:
    config = _config("qubex")
    backend = MagicMock()
    monkeypatch.setattr(FACTORY, MagicMock(return_value=backend))

    assert create_backend_for_execution(config, "manager-1") is backend

    backend.prepare_for_execution.assert_called_once_with(config, "manager-1")


def test_qubex_prepare_checks_mux_layout_then_saves_note() -> None:
    config = _config("qubex")
    backend = QubexBackend({"chip_id": "chip-1", "project_id": "project-1"})
    calls = MagicMock()

    with (
        patch.object(backend, "ensure_mux_mapping_compatible", calls.ensure_mux_mapping_compatible),
        patch.object(backend, "save_note", calls.save_note),
    ):
        backend.prepare_for_execution(config, "manager-1")

    calls.ensure_mux_mapping_compatible.assert_called_once_with()
    calls.save_note.assert_called_once_with(
        username="alice",
        chip_id="chip-1",
        calib_dir=config.calib_data_path,
        execution_id="exec-1",
        task_manager_id="manager-1",
        project_id="project-1",
    )
    assert [c[0] for c in calls.method_calls] == [
        "ensure_mux_mapping_compatible",
        "save_note",
    ]


def test_backend_session_config_keys_resolve_at_runtime() -> None:
    hints = get_type_hints(BackendSessionConfig, include_extras=True)

    assert (
        set(hints)
        == BackendSessionConfig.__required_keys__ | BackendSessionConfig.__optional_keys__
    )
    assert BackendSessionConfig.__optional_keys__ == {
        "muxes",
        "configuration_mode",
        "backend_options",
    }
    assert BackendSessionConfig.__required_keys__ == {
        "task_type",
        "username",
        "qids",
        "note_path",
        "chip_id",
        "classifier_dir",
        "project_id",
        "readout_duration",
    }
