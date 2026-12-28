"""A stored chip's ``topology_id`` resolves to its MUX mapping."""

from __future__ import annotations

from typing import Any

import pytest

from qdash.common.config.loader import ConfigLoader
from qdash.common.config.topology import load_topology
from qdash.common.mux_mapping import MuxMappingError
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.repository.chip_mux_mapping import resolve_chip_mux_mapping

pytestmark = pytest.mark.usefixtures("reset_topology_config_caches")


@pytest.fixture
def bundled_topologies(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", ConfigLoader.LOCAL_CONFIG_DIR)
    load_topology.cache_clear()
    yield
    load_topology.cache_clear()


class _Query:
    def __init__(self, result: Any) -> None:
        self._result = result

    def run(self) -> Any:
        return self._result


def _patch_chip(monkeypatch: pytest.MonkeyPatch, chip: Any) -> list[dict[str, Any]]:
    queries: list[dict[str, Any]] = []

    def find_one(query: dict[str, Any]) -> _Query:
        queries.append(query)
        return _Query(chip)

    monkeypatch.setattr(ChipDocument, "find_one", staticmethod(find_one))
    return queries


def test_chip_resolution_is_project_scoped(monkeypatch, bundled_topologies) -> None:
    class Chip:
        topology_id = "square-lattice-mux-16"

    queries = _patch_chip(monkeypatch, Chip())

    mapping = resolve_chip_mux_mapping("project-1", "chip-16")

    assert queries == [{"project_id": "project-1", "chip_id": "chip-16"}]
    assert mapping.is_explicit
    assert mapping.mux_ids == list(range(4))


def test_chip_with_missing_configured_topology_raises(monkeypatch, bundled_topologies) -> None:
    class Chip:
        topology_id = "deleted-template"

    _patch_chip(monkeypatch, Chip())

    with pytest.raises(MuxMappingError):
        resolve_chip_mux_mapping("project-1", "chip-1")


def test_unknown_chip_or_missing_project_keeps_legacy(monkeypatch) -> None:
    _patch_chip(monkeypatch, None)

    assert resolve_chip_mux_mapping("project-1", "chip-1").unbounded
    assert resolve_chip_mux_mapping(None, "chip-1").unbounded


def test_chip_lookup_failure_raises(monkeypatch) -> None:
    def find_one(_query: dict[str, Any]) -> Any:
        raise RuntimeError("database down")

    monkeypatch.setattr(ChipDocument, "find_one", staticmethod(find_one))

    with pytest.raises(MuxMappingError, match="database down"):
        resolve_chip_mux_mapping("project-1", "chip-1")
