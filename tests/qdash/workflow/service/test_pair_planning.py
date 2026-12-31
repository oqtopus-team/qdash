"""The pairs a two-qubit step runs, planned on a chip as the database and its topology hold it.

The chip is stored in the in-memory MongoDB of ``tests/conftest.py`` with the bundled
``square-lattice-mux-16`` topology, which declares ``checkerboard_cr`` directions; the
production loader (:func:`chip_topology`) reads it, and the Qubex backend's ``qubex-cr``
planner selects the pairs.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.config.loader import ConfigLoader
from qdash.common.config.topology import load_topology
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.repository.chip_mux_mapping import resolve_chip_mux_mapping
from qdash.workflow.service._internal.pair_planning import chip_topology, plan_pairs

if TYPE_CHECKING:
    from collections.abc import Iterator

PROJECT, CHIP = "project-1", "chip-16"
TOPOLOGY_ID = "square-lattice-mux-16"


@pytest.fixture
def chip(init_db: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A 16-qubit chip on the bundled ``square-lattice-mux-16`` topology, with every
    coupling the topology lists stored in both directions."""
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", ConfigLoader.LOCAL_CONFIG_DIR)
    load_topology.cache_clear()
    topology = load_topology(TOPOLOGY_ID)
    ChipDocument(
        project_id=PROJECT,
        username="admin",
        chip_id=CHIP,
        size=16,
        topology_id=TOPOLOGY_ID,
        system_info=SystemInfoModel(),
    ).insert()
    for control, target in topology.couplings:
        for pair in (f"{control}-{target}", f"{target}-{control}"):
            CouplingDocument(
                project_id=PROJECT,
                username="admin",
                qid=pair,
                chip_id=CHIP,
                data={},
                system_info=SystemInfoModel(),
            ).insert()
    yield
    load_topology.cache_clear()


def _qubits(frequencies: dict[str, float]) -> None:
    for qid in range(16):
        value = frequencies.get(str(qid))
        data = {"qubit_frequency": {"value": value, "unit": "GHz"}} if value is not None else {}
        QubitDocument(
            project_id=PROJECT,
            username="admin",
            qid=str(qid),
            chip_id=CHIP,
            data=data,
            system_info=SystemInfoModel(),
        ).insert()


@pytest.mark.usefixtures("chip")
def test_the_loader_carries_the_topology_s_directions_and_positions() -> None:
    _qubits({})

    found = chip_topology(PROJECT, CHIP)

    assert ("0", "1") in found.couplings and ("1", "0") in found.couplings
    # checkerboard_cr lists each coupling as [control, target]: 0 -> 1, never 1 -> 0.
    assert found.design_directions[("0", "1")] == "checkerboard_cr"
    assert ("1", "0") not in found.design_directions
    assert found.coordinates["0"] == (0.0, 0.0)
    assert found.coordinates["1"] == (0.0, 1.0)


@pytest.mark.usefixtures("chip")
@pytest.mark.parametrize(
    "frequencies",
    [
        {},
        # Measured frequencies that would run it the other way.
        {"0": 5.6, "1": 5.1},
        # A frequency on one qubit only.
        {"0": 5.6},
    ],
    ids=["no_frequencies", "conflicting_frequencies", "partial_frequencies"],
)
def test_the_topology_s_direction_decides_the_cr_pair(frequencies: dict[str, float]) -> None:
    _qubits(frequencies)

    plan = plan_pairs(
        chip_id=CHIP,
        project_id=PROJECT,
        backend_name="qubex",
        mux_mapping=resolve_chip_mux_mapping(PROJECT, CHIP),
        candidates=["0", "1"],
    )

    assert plan.selected_targets == ("0-1",)
    assert plan.metadata["direction_method"] == "topology"


@pytest.mark.usefixtures("chip")
def test_inverse_runs_the_topology_s_pair_the_other_way() -> None:
    _qubits({"0": 5.1, "1": 5.6})

    plan = plan_pairs(
        chip_id=CHIP,
        project_id=PROJECT,
        backend_name="qubex",
        mux_mapping=resolve_chip_mux_mapping(PROJECT, CHIP),
        candidates=["0", "1"],
        inverse=True,
    )

    assert plan.selected_targets == ("1-0",)
