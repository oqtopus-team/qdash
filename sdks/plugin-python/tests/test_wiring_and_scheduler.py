"""The neutral wiring model and the generic scheduler plugins of qdash.plugin_sdk."""

from __future__ import annotations

from types import MappingProxyType

import pytest

from qdash.plugin_sdk import (
    BaseBackend,
    WiringIR,
)

# MUX 0 and 1 share a readout module; MUX 2 has its own. Qubits 8 and 9 sit outside every
# MUX and share a drive line.
WIRING = WiringIR(
    qubit_resources={"8": {"drive:line8"}, "9": ["drive:line8"], "10": {"drive:line10"}},
    mux_resources={
        0: {"module:read_out:R0", "module:ctrl:C0"},
        1: {"module:read_out:R0", "module:ctrl:C1"},
        2: {"module:read_out:R2", "module:ctrl:C2"},
    },
    mux_tags={0: {"A"}, 1: {"A"}, 2: {"B"}},
    metadata={"source_format": "test"},
)
QID_TO_MUX = {"0": 0, "1": 0, "4": 1, "5": 1, "6": 2, "7": 2}


def _flatten(rounds: tuple[tuple[str, ...], ...]) -> list[str]:
    return [target for round_ in rounds for target in round_]


def test_wiring_ir_freezes_its_mappings() -> None:
    claims = {"0": {"drive:a"}}
    wiring = WiringIR(qubit_resources=claims)
    claims["0"].add("drive:b")

    assert wiring.qubit_resources == {"0": frozenset({"drive:a"})}
    assert isinstance(wiring.qubit_resources, MappingProxyType)
    assert isinstance(WIRING.mux_tags[0], frozenset)
    with pytest.raises(TypeError):
        wiring.qubit_resources["1"] = frozenset()  # ty: ignore[invalid-assignment]


def test_resources_for_qubit_adds_the_mux_claims() -> None:
    assert WIRING.resources_for_qubit("8") == {"drive:line8"}
    assert WIRING.resources_for_qubit("0") == frozenset()
    assert WIRING.resources_for_qubit("0", 0) == {"module:read_out:R0", "module:ctrl:C0"}
    assert WIRING.resources_for_qubit("8", 99) == {"drive:line8"}


def test_mux_conflict_map_lists_only_muxes_that_share_a_resource() -> None:
    assert WIRING.mux_conflict_map() == {0: {1}, 1: {0}}


def test_qubit_conflict_map_covers_every_requested_qubit() -> None:
    conflicts = WIRING.qubit_conflict_map(["0", "4", "6", "8", "9", "10"], QID_TO_MUX)

    assert conflicts == {
        "0": {"4"},
        "4": {"0"},
        "6": set(),
        "8": {"9"},
        "9": {"8"},
        "10": set(),
    }


def test_qubits_conflict() -> None:
    assert WIRING.qubits_conflict("0", "4", QID_TO_MUX)
    assert not WIRING.qubits_conflict("0", "6", QID_TO_MUX)
    assert not WIRING.qubits_conflict("0", "4")
    assert WIRING.qubits_conflict("8", "9")
    assert not WIRING.qubits_conflict("8", "8")


def test_base_backend_describes_no_wiring_ir_or_target_planner() -> None:
    assert BaseBackend.load_wiring_ir("chip") is None
    assert BaseBackend.default_target_planner("two_qubit") is None
    assert not hasattr(BaseBackend, "default_one_qubit_scheduler_plugin")
    assert not hasattr(BaseBackend, "default_two_qubit_scheduler_plugin")
