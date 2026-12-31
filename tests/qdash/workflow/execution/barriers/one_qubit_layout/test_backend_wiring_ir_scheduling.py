"""Schedulers honor a backend ``WiringIR`` when the backend declares no ``wiring.yaml``.

A backend such as a Qibolab plugin declares no ``WiringCapability`` wiring file but
describes its hardware through ``load_wiring_ir``. MUX membership still follows the chip
topology; MUXes or qubits that claim a common IR resource must not run together. A
``wiring.yaml``, explicit or declared, keeps the schedulers on the rows and never consults
the IR; a backend with neither keeps the topology-only schedule (``test_db_only_wiring``).
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, ClassVar

import pytest
from typing_extensions import override

from qdash.plugin_sdk import BaseBackend, WiringIR
from qdash.workflow.execution.barriers.one_qubit_layout.grouping import (
    partition_muxes_by_conflict_map,
    wiring_ir_mux_box_map,
    wiring_ir_mux_conflicts,
)
from qdash.workflow.execution.barriers.one_qubit_layout.scheduler import OneQubitScheduler
from qdash.workflow.execution.barriers.one_qubit_layout.types import BOX_A, BOX_B, BOX_MIXED

if TYPE_CHECKING:
    from pathlib import Path

LEGACY_QIDS = [str(qid) for qid in range(16)]
QUBIT_CONFLICT = WiringIR(qubit_resources={"1": {"drive:shared"}, "6": {"drive:shared"}})


class IrBackend(BaseBackend):
    """Declares no wiring file and describes its hardware as ``wiring_ir``."""

    name = "ir-only"
    wiring_ir: ClassVar[WiringIR | None] = None
    ir_loads: ClassVar[int] = 0

    @override
    @classmethod
    def load_wiring_ir(cls, chip_id: str) -> WiringIR | None:
        cls.ir_loads += 1
        return cls.wiring_ir


@pytest.fixture
def ir_backend(monkeypatch: pytest.MonkeyPatch) -> type[IrBackend]:
    backend = type("IrBackendUnderTest", (IrBackend,), {"ir_loads": 0})
    monkeypatch.setattr("qdash.workflow.backends.registry.backend_class", lambda name=None: backend)
    return backend


def _stage_muxes(scheduler: OneQubitScheduler, qids: list[str]) -> list[set[int]]:
    return [stage.mux_ids for stage in scheduler.generate(qids=qids).stages]


def test_qubit_conflicts_lift_to_the_muxes_of_targeted_qubits() -> None:
    qid_to_mux = {qid: int(qid) // 4 for qid in LEGACY_QIDS}

    assert wiring_ir_mux_conflicts(QUBIT_CONFLICT, LEGACY_QIDS, qid_to_mux) == {0: {1}, 1: {0}}
    # Qubit 6 is not targeted, so MUX 1 holds no claim on the shared drive.
    assert wiring_ir_mux_conflicts(QUBIT_CONFLICT, ["0", "1", "4", "5"], qid_to_mux) == {}


def test_conflict_map_partition_separates_only_conflicting_muxes() -> None:
    assert partition_muxes_by_conflict_map([3, 1, 2, 0], {0: {1, 9}, 1: {0}}) == [[0, 2], [1, 3]]
    # A MUX the IR gives no resource conflicts with none, unlike an unknown wiring.yaml MUX.
    assert partition_muxes_by_conflict_map([0, 1, 2], {}) == [[0, 1, 2]]


def test_box_map_keeps_only_box_tags() -> None:
    ir = WiringIR(mux_tags={0: {"A", "lab"}, 1: {"A", "B"}, 2: {"lab"}})

    assert wiring_ir_mux_box_map(ir) == {0: {BOX_A}, 1: {BOX_A, BOX_B}}


def test_one_qubit_waves_follow_ir_mux_resources_and_box_tags(
    ir_backend: type[IrBackend],
) -> None:
    ir_backend.wiring_ir = WiringIR(
        mux_resources={0: {"module:ro:X"}, 1: {"module:ro:X"}, 2: {"module:ro:Y"}},
        mux_tags={0: {"A"}, 2: {"A"}, 1: {"B"}, 3: {"B"}},
    )

    schedule = OneQubitScheduler(chip_id="chip-x").generate(qids=LEGACY_QIDS)

    assert [(stage.box_type, stage.mux_ids) for stage in schedule.stages] == [
        (BOX_A, {0, 2}),
        (BOX_B, {1, 3}),
    ]
    assert schedule.metadata["wired"] is False
    assert schedule.metadata["box_a_count"] == 8
    assert schedule.metadata["box_b_count"] == 8
    assert schedule.qid_to_mux == {qid: int(qid) // 4 for qid in LEGACY_QIDS}


def test_one_qubit_waves_follow_ir_qubit_resources(ir_backend: type[IrBackend]) -> None:
    ir_backend.wiring_ir = QUBIT_CONFLICT
    scheduler = OneQubitScheduler(chip_id="chip-x")

    assert _stage_muxes(scheduler, LEGACY_QIDS) == [{0, 2}, {1, 3}]
    assert _stage_muxes(scheduler, ["0", "1", "4", "5", "8"]) == [{0, 1, 2}]
    # Untagged MUXes have no box, so every stage is MIXED.
    assert {stage.box_type for stage in scheduler.generate(qids=LEGACY_QIDS).stages} == {BOX_MIXED}
    assert ir_backend.ir_loads == 1


@pytest.mark.parametrize("use_checkerboard", [True, False])
def test_one_qubit_rounds_never_mix_conflicting_muxes(
    ir_backend: type[IrBackend], use_checkerboard: bool
) -> None:
    ir_backend.wiring_ir = QUBIT_CONFLICT

    rounds = (
        OneQubitScheduler(chip_id="chip-x")
        .generate_rounds(qids=LEGACY_QIDS, use_checkerboard=use_checkerboard)
        .rounds
    )

    for round_ in rounds:
        assert not {"1", "6"} <= {*round_.parallel_qids}
        assert not {0, 1} <= {int(qid) // 4 for qid in round_.parallel_qids}
    assert sorted((q for r in rounds for q in r.parallel_qids), key=int) == LEGACY_QIDS


def test_one_qubit_without_ir_keeps_a_single_unconstrained_wave(
    ir_backend: type[IrBackend],
) -> None:
    ir_backend.wiring_ir = None

    schedule = OneQubitScheduler(chip_id="chip-x").generate(qids=LEGACY_QIDS)

    assert [(stage.box_type, stage.mux_ids) for stage in schedule.stages] == [
        (BOX_MIXED, {0, 1, 2, 3})
    ]
    assert schedule.mux_box_map == {}


def test_failed_ir_load_propagates_and_is_retried(
    ir_backend: type[IrBackend], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(cls: type[IrBackend], chip_id: str) -> WiringIR | None:
        cls.ir_loads += 1
        raise FileNotFoundError("platform not found")

    monkeypatch.setattr(ir_backend, "load_wiring_ir", classmethod(broken))
    run = partial(OneQubitScheduler(chip_id="chip-x").generate, qids=["0", "4"])

    for _ in range(2):
        with pytest.raises(FileNotFoundError, match="platform not found"):
            run()
    assert ir_backend.ir_loads == 2


WIRING_YAML = (
    "chip-x:\n"
    "  - {mux: 0, ctrl: [R21B-0, R21B-1, R21B-2, R21B-3], read_out: Q73A-1}\n"
    "  - {mux: 1, ctrl: [S1A-0, S1A-1, S1A-2, S1A-3], read_out: Q73A-2}\n"
    "  - {mux: 2, ctrl: [S2A-0, S2A-1, S2A-2, S2A-3], read_out: Q2A-1}\n"
    "  - {mux: 3, ctrl: [R21B-4, R21B-5, R21B-6, R21B-7], read_out: Q3A-1}\n"
)


def test_wiring_yaml_schedules_never_consult_the_ir(
    ir_backend: type[IrBackend], tmp_path: Path
) -> None:
    """Rows win over the IR: an IR that would add conflicts changes nothing."""
    wiring = tmp_path / "wiring.yaml"
    wiring.write_text(WIRING_YAML)
    ir_backend.wiring_ir = WiringIR(qubit_resources={"0": {"x"}, "8": {"x"}})
    one_qubit = OneQubitScheduler(chip_id="chip-x", wiring_config_path=wiring)

    # Module sharing on the rows: MUX 0-1 (Q73A) and 0-3 (R21B).
    assert _stage_muxes(one_qubit, LEGACY_QIDS) == [{1, 3}, {0, 2}]
    assert one_qubit.generate(qids=LEGACY_QIDS).metadata["wired"] is True
    assert ir_backend.ir_loads == 0
