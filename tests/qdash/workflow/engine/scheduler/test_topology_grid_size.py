"""Schedulers read the qubit grid size from the chip topology before the chip ID."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from qdash.common.config.loader import ConfigLoader
from qdash.common.config.topology import load_topology
from qdash.common.mux_mapping import MuxMapping
from qdash.workflow.engine.scheduler.cr_scheduler import CRScheduler
from qdash.workflow.engine.scheduler.one_qubit_scheduler import OneQubitScheduler


@pytest.fixture
def bundled_topologies(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", ConfigLoader.LOCAL_CONFIG_DIR)
    load_topology.cache_clear()
    yield
    load_topology.cache_clear()


def _cr_scheduler(chip_id: str, topology_id: str | None) -> CRScheduler:
    scheduler = CRScheduler(username="alice", chip_id=chip_id, wiring_config_path="unused")
    scheduler._chip = cast("Any", SimpleNamespace(topology_id=topology_id))
    return scheduler


@pytest.mark.usefixtures("bundled_topologies")
def test_cr_scheduler_grid_size_follows_the_topology() -> None:
    """A 144-qubit chip ID does not override a topology of another size."""
    assert _cr_scheduler("144Qv2", "square-lattice-mux-16")._grid_size == 4
    assert _cr_scheduler("custom-chip", "square-lattice-mux-144")._grid_size == 12


@pytest.mark.parametrize(("chip_id", "grid_size"), [("144Qv2", 12), ("64Qv3", 8)])
def test_cr_scheduler_grid_size_without_topology_keeps_the_chip_id_rule(
    chip_id: str, grid_size: int
) -> None:
    assert _cr_scheduler(chip_id, None)._grid_size == grid_size


@pytest.mark.usefixtures("bundled_topologies")
def test_one_qubit_scheduler_grid_size_follows_the_topology() -> None:
    mapping = MuxMapping.from_topology(load_topology("square-lattice-mux-16"))
    scheduler = OneQubitScheduler("144Qv2", wiring_config_path="unused", mux_mapping=mapping)

    context = scheduler._ordering_context({})

    assert (context.grid_size, context.mux_grid_size) == (4, 2)


@pytest.mark.parametrize(("chip_id", "grid_size"), [("144Qv2", 12), ("64Qv3", 8)])
def test_one_qubit_scheduler_grid_size_without_topology_keeps_the_chip_id_rule(
    chip_id: str, grid_size: int
) -> None:
    scheduler = OneQubitScheduler(chip_id, wiring_config_path="unused")

    assert scheduler._ordering_context({}).grid_size == grid_size
