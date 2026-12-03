"""Tests for building the session backend of a calibration execution."""

from unittest.mock import MagicMock

import pytest

from qdash.workflow.engine.backend.factory import create_backend_for_execution
from qdash.workflow.engine.config import CalibConfig

FACTORY = "qdash.workflow.engine.backend.factory.create_backend"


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
    backend.save_note.assert_not_called()


def test_optional_session_keys_are_omitted_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = MagicMock(return_value=MagicMock(name="backend"))
    monkeypatch.setattr(FACTORY, factory)

    create_backend_for_execution(_config("fake"), "manager-1")

    session = factory.call_args.kwargs["config"]
    assert "muxes" not in session
    assert "configuration_mode" not in session


def test_qubex_checks_mux_layout_then_saves_note(monkeypatch: pytest.MonkeyPatch) -> None:
    config = _config("qubex")
    backend = MagicMock()
    backend.name = "qubex"
    monkeypatch.setattr(FACTORY, MagicMock(return_value=backend))

    create_backend_for_execution(config, "manager-1")

    backend.ensure_mux_mapping_compatible.assert_called_once_with()
    backend.save_note.assert_called_once_with(
        username="alice",
        chip_id="chip-1",
        calib_dir=config.calib_data_path,
        execution_id="exec-1",
        task_manager_id="manager-1",
        project_id="project-1",
    )
    assert [c[0] for c in backend.method_calls] == [
        "ensure_mux_mapping_compatible",
        "save_note",
    ]
