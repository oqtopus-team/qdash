"""A Qubex ``wiring.yaml`` converts into the neutral ``WiringIR`` the scheduler plugins read."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
import yaml
from typing_extensions import override

from qdash.common.manual_rounds import mux_conflicts
from qdash.plugin_sdk import (
    BackendCapability,
    BaseBackend,
    OneQubitScheduleInput,
    ResourceConflictOneQubitScheduler,
    ResourceConflictTwoQubitScheduler,
    TwoQubitScheduleInput,
    WiringCapability,
    WiringIR,
)
from qdash.plugin_sdk.wiring import wiring_rows_to_ir
from qdash.workflow.engine.scheduler.wiring import load_backend_wiring_ir
from qdash_qubex.backend import QubexBackend

if TYPE_CHECKING:
    from pathlib import Path

# MUX 0 and 1 share readout module Q73A; MUX 2 mixes box A control with a box B readout.
ROWS: list[dict[str, Any]] = [
    {"mux": 0, "ctrl": ["Q73A-0", "Q73A-1"], "read_out": "Q73A-8"},
    {"mux": 1, "ctrl": ["R21B-0", "R21B-1"], "read_out": "Q73A-8"},
    {"mux": 2, "ctrl": ["S159A-0"], "read_out": "T7B-8", "read_in": "T7B-9"},
]
QID_TO_MUX = {"0": 0, "1": 0, "4": 1, "5": 1, "8": 2, "9": 2}


def _write(path: Path, data: dict[str, Any]) -> Path:
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return path


def test_rows_convert_to_module_claims_and_box_tags() -> None:
    wiring = wiring_rows_to_ir(ROWS)

    assert wiring.mux_resources == {
        0: {"module:read_out:Q73A", "module:ctrl:Q73A"},
        1: {"module:read_out:Q73A", "module:ctrl:R21B"},
        2: {"module:read_out:T7B", "module:ctrl:S159A"},
    }
    assert wiring.mux_tags == {0: {"A"}, 1: {"A", "B"}, 2: {"A", "B"}}
    assert wiring.qubit_resources == {}
    assert dict(wiring.metadata) == {"source_format": "wiring-rows"}


def test_rows_record_the_format_and_controller_family_a_caller_names() -> None:
    wiring = wiring_rows_to_ir(ROWS, source_format="lab-wiring", controller_family="lab1")

    assert dict(wiring.metadata) == {"source_format": "lab-wiring", "controller_family": "lab1"}


def test_ir_conflicts_match_the_existing_wiring_model() -> None:
    assert wiring_rows_to_ir(ROWS).mux_conflict_map() == mux_conflicts(ROWS)


def test_generic_plugins_respect_module_conflicts_from_the_ir() -> None:
    wiring = wiring_rows_to_ir(ROWS)

    one_qubit = ResourceConflictOneQubitScheduler().plan(
        OneQubitScheduleInput(
            chip_id="chip", qids=tuple(QID_TO_MUX), wiring=wiring, qid_to_mux=QID_TO_MUX
        )
    )
    two_qubit = ResourceConflictTwoQubitScheduler().plan(
        TwoQubitScheduleInput(
            chip_id="chip", pairs=("0-1", "4-5", "8-9"), wiring=wiring, qid_to_mux=QID_TO_MUX
        )
    )

    assert one_qubit.rounds == (("0", "8"), ("1", "9"), ("4",), ("5",))
    assert two_qubit.rounds == (("0-1", "8-9"), ("4-5",))


def test_explicit_path_is_read_as_a_qubex_wiring_file(tmp_path: Path) -> None:
    path = _write(tmp_path / "wiring.yaml", {"chip-x": ROWS, "other": [ROWS[0]]})

    assert load_backend_wiring_ir("chip-x", wiring_config_path=path) == wiring_rows_to_ir(ROWS)


def test_explicit_missing_path_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="Wiring config not found"):
        load_backend_wiring_ir("chip-x", wiring_config_path=tmp_path / "missing.yaml")


def test_backend_converts_its_own_wiring(monkeypatch: pytest.MonkeyPatch) -> None:
    custom = WiringIR(qubit_resources={"0": {"drive:a"}})

    class NeutralBackend(BaseBackend):
        @override
        @classmethod
        def load_wiring_ir(cls, chip_id: str) -> WiringIR:
            return custom

    monkeypatch.setattr(
        "qdash.workflow.backends.registry.backend_class",
        lambda name=None: NeutralBackend if name == "neutral" else BaseBackend,
    )

    assert load_backend_wiring_ir("chip-x", backend_name="neutral") is custom
    assert load_backend_wiring_ir("chip-x", backend_name="other") is None


@dataclass(frozen=True)
class _FixedWiring(WiringCapability):
    path: Path

    @override
    def wiring_config_path(self, chip_id: str) -> Path:
        return self.path


def test_qubex_backend_loads_its_wiring_file_as_ir(tmp_path: Path) -> None:
    path = _write(tmp_path / "wiring.yaml", {"chip-x": ROWS})

    class LocalQubex(QubexBackend):
        capabilities: ClassVar[tuple[BackendCapability, ...]] = (_FixedWiring(path),)

    assert LocalQubex.load_wiring_ir("chip-x") == wiring_rows_to_ir(
        ROWS, source_format="qubex-wiring-yaml", controller_family="quel1"
    )


def test_qubex_backend_without_a_wiring_file_raises(tmp_path: Path) -> None:
    class LocalQubex(QubexBackend):
        capabilities: ClassVar[tuple[BackendCapability, ...]] = (
            _FixedWiring(tmp_path / "missing.yaml"),
        )

    with pytest.raises(FileNotFoundError, match="Wiring config not found"):
        LocalQubex.load_wiring_ir("chip-x")
