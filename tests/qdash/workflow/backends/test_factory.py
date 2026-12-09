"""Tests for building the session backend of a calibration execution."""

from collections.abc import Mapping
from typing import get_type_hints
from unittest.mock import MagicMock, patch

import pytest

from qdash.workflow.backends.base import BackendSessionConfig
from qdash.workflow.backends.factory import (
    build_session_config,
    create_backend,
    create_backend_for_execution,
)
from qdash.workflow.backends.qubex import QubexBackend
from qdash.workflow.engine.config import CalibConfig

FACTORY = "qdash.workflow.backends.factory.create_backend"
BACKEND_OPTIONS = "qdash.workflow.backends.factory.get_backend_options"
BUILD_BACKEND = "qdash.workflow.backends.factory.build_backend"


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


def _deployment_options(
    monkeypatch: pytest.MonkeyPatch, options: dict[str, dict[str, object]]
) -> None:
    monkeypatch.setattr(BACKEND_OPTIONS, lambda name: dict(options.get(name, {})))


def test_session_options_come_from_backend_yaml(monkeypatch: pytest.MonkeyPatch) -> None:
    _deployment_options(monkeypatch, {"custom": {"rack": "B"}})

    session = build_session_config(_config("custom"), "manager-1")

    assert session["backend_options"] == {"rack": "B"}


def test_session_options_come_from_calib_config(monkeypatch: pytest.MonkeyPatch) -> None:
    _deployment_options(monkeypatch, {})
    config = _config("custom")
    config.backend_options = {"shots_cap": 1024}

    session = build_session_config(config, "manager-1")

    assert session["backend_options"] == {"shots_cap": 1024}


def test_run_options_override_backend_yaml_options(monkeypatch: pytest.MonkeyPatch) -> None:
    _deployment_options(monkeypatch, {"custom": {"rack": "B", "shots_cap": 512}})
    config = _config("custom")
    config.backend_options = {"shots_cap": 1024}

    session = build_session_config(config, "manager-1")

    assert session["backend_options"] == {"rack": "B", "shots_cap": 1024}
    assert config.backend_options == {"shots_cap": 1024}


def test_session_options_are_omitted_without_any_source(monkeypatch: pytest.MonkeyPatch) -> None:
    _deployment_options(monkeypatch, {"other": {"rack": "B"}})

    session = build_session_config(_config("custom"), "manager-1")

    assert "backend_options" not in session


def _direct_session(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, object]
) -> dict[str, object]:
    built: list[dict[str, object]] = []

    def build(
        backend: str, session: Mapping[str, object], *, mux_mapping: object = None
    ) -> MagicMock:
        built.append(dict(session))
        return MagicMock(name=backend)

    monkeypatch.setattr(BUILD_BACKEND, build)
    create_backend("custom", config)
    return built[0]


def test_create_backend_applies_backend_yaml_options(monkeypatch: pytest.MonkeyPatch) -> None:
    _deployment_options(monkeypatch, {"custom": {"rack": "B"}})

    session = _direct_session(monkeypatch, {"username": "alice"})

    assert session == {"username": "alice", "backend_options": {"rack": "B"}}


def test_create_backend_caller_options_override_backend_yaml(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _deployment_options(monkeypatch, {"custom": {"rack": "B", "shots_cap": 512}})
    caller_options = {"shots_cap": 1024}
    config: dict[str, object] = {"username": "alice", "backend_options": caller_options}

    session = _direct_session(monkeypatch, config)

    assert session["backend_options"] == {"rack": "B", "shots_cap": 1024}
    assert config == {"username": "alice", "backend_options": {"shots_cap": 1024}}
    assert config["backend_options"] is caller_options


def test_create_backend_omits_options_without_any_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _deployment_options(monkeypatch, {})
    config: dict[str, object] = {"username": "alice", "backend_options": {}}

    session = _direct_session(monkeypatch, config)

    assert session == {"username": "alice"}
    assert config == {"username": "alice", "backend_options": {}}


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
