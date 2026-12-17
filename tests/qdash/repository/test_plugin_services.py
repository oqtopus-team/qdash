"""The server services QDash installs for plugins."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock

from qdash.plugin_sdk import get_services
from qdash.plugin_sdk.runtime import clear_services, install_services
from qdash.repository import plugin_services
from qdash.repository.plugin_services import ServerServices, ensure_server_services

if TYPE_CHECKING:
    from collections.abc import Iterator

import pytest


@pytest.fixture
def no_services() -> Iterator[None]:
    previous = get_services() if _installed() else None
    clear_services()
    yield
    if previous is None:
        clear_services()
    else:
        install_services(previous)


def _installed() -> bool:
    try:
        get_services()
    except RuntimeError:
        return False
    return True


@pytest.mark.usefixtures("no_services")
def test_ensure_installs_server_services_once() -> None:
    ensure_server_services()
    first = get_services()
    ensure_server_services()

    assert isinstance(first, ServerServices)
    assert get_services() is first


@pytest.mark.usefixtures("no_services")
def test_ensure_keeps_services_a_caller_installed() -> None:
    custom = MagicMock()
    install_services(custom)

    ensure_server_services()

    assert get_services() is custom


def test_mux_mapping_prefers_the_topology_then_the_chip(monkeypatch: pytest.MonkeyPatch) -> None:
    topology = MagicMock(return_value="topology mapping")
    chip = MagicMock(return_value="chip mapping")
    monkeypatch.setattr(plugin_services, "resolve_topology_mux_mapping", topology)
    monkeypatch.setattr(plugin_services, "resolve_chip_mux_mapping", chip)
    services = ServerServices()

    assert services.resolve_mux_mapping(project_id="p", chip_id="c", topology_id="t") == (
        "topology mapping"
    )
    assert services.resolve_mux_mapping(project_id="p", chip_id="c", topology_id="") == (
        "chip mapping"
    )
    topology.assert_called_once_with("t")
    chip.assert_called_once_with("p", "c")
    assert services.resolve_mux_mapping(chip_id="c").unbounded


def test_chip_size_reads_the_chip_document(monkeypatch: pytest.MonkeyPatch) -> None:
    repository = MagicMock()
    repository.return_value.find_by_id.side_effect = [MagicMock(size=144), None]
    monkeypatch.setattr(plugin_services, "MongoChipRepository", repository)
    services = ServerServices()

    assert services.chip_size(project_id="p", chip_id="c") == 144
    assert services.chip_size(project_id="p", chip_id="missing") is None


def test_master_note_store_scopes_the_merge_to_the_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = MagicMock()
    monkeypatch.setattr(plugin_services, "MongoCalibrationNoteRepository", repository)

    ServerServices().calibration_notes.merge_master_note(
        project_id="p", username="u", chip_id="c", execution_id="e", note={"x": {"Q00": 1}}
    )

    repository.return_value.merge_note_fields.assert_called_once_with(
        query_filter={
            "task_id": "master",
            "chip_id": "c",
            "project_id": "p",
            "username": "u",
            "execution_id": "e",
        },
        calib_note={"x": {"Q00": 1}},
    )
