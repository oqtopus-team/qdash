"""``parallel_batch`` stages: port-level waves of box-atomic, balanced MUX chunks.

On QuEL-3, channels name ``<box ID>:<port>``: MUXes on different ports of one
box may share a stage, but they must share a worker process too, so no box is
driven by two processes. Channels without a port (QuEL-1 ``Q73A-1``) keep the
module-level waves of ``parallel_by_mux``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
import yaml

from qdash.common.mux_mapping import MuxMapping
from qdash.workflow.execution.barriers.one_qubit_layout.grouping import (
    box_atomic_blocks,
    build_mux_module_map,
    build_mux_port_map,
    channel_physical_module,
    channel_port_resource,
    pack_blocks,
    partition_muxes_by_module_conflict,
)
from qdash.workflow.execution.barriers.one_qubit_layout.scheduler import OneQubitScheduler
from qdash.workflow.execution.barriers.one_qubit_layout.types import BOX_STANDALONE

if TYPE_CHECKING:
    from pathlib import Path


def _quel3_mux(mux_id: int, box: str, ports: tuple[int, int, int, int, int, int]) -> dict[str, Any]:
    """A QuEL-3 MUX: four ctrl ports, then the read-out and read-in ports, all on ``box``."""
    *ctrl, read_out, read_in = ports
    return {
        "mux": mux_id,
        "ctrl": [f"{box}:{port}" for port in ctrl],
        "read_out": f"{box}:{read_out}",
        "read_in": f"{box}:{read_in}",
    }


_LOWER_PORTS = (4, 2, 11, 9, 1, 0)
_UPPER_PORTS = (6, 5, 13, 12, 8, 7)

# 144Qv3-quel3: nine MUXes on seven boxes. MUXes 9 and 10 share quel3-02-a01 and
# MUXes 16 and 22 share quel3-02-a02, each pair on disjoint ports.
WIRING_144QV3_QUEL3 = [
    _quel3_mux(6, "quel3-01-a01", _LOWER_PORTS),
    _quel3_mux(8, "quel3-01-a02", _LOWER_PORTS),
    _quel3_mux(9, "quel3-02-a01", _LOWER_PORTS),
    _quel3_mux(10, "quel3-02-a01", _UPPER_PORTS),
    _quel3_mux(15, "quel3-03-a01", _LOWER_PORTS),
    _quel3_mux(16, "quel3-02-a02", _LOWER_PORTS),
    _quel3_mux(21, "quel3-03-a02", _LOWER_PORTS),
    _quel3_mux(22, "quel3-02-a02", _UPPER_PORTS),
    _quel3_mux(27, "quel3-04-a01", _LOWER_PORTS),
]
MUXES_144QV3_QUEL3 = [6, 8, 9, 10, 15, 16, 21, 22, 27]


def _scheduler(tmp_path: Path, wiring: list[dict[str, Any]]) -> OneQubitScheduler:
    path = tmp_path / "wiring.yaml"
    path.write_text(yaml.safe_dump({"chip-x": wiring}))
    return OneQubitScheduler(chip_id="chip-x", wiring_config_path=path)


def _chunk_muxes(tmp_path: Path, wiring: list[dict[str, Any]], muxes: list[int], workers: int):
    schedule = _scheduler(tmp_path, wiring).generate_parallel_batch_from_mux(
        mux_ids=muxes, max_workers=workers
    )
    return schedule, [[chunk.mux_ids for chunk in stage.chunks] for stage in schedule.stages]


def _assert_boxes_never_split(stage_chunks: list[list[int]], box_of: dict[int, str]) -> None:
    chunk_of_box: dict[str, int] = {}
    for index, chunk in enumerate(stage_chunks):
        for mux_id in chunk:
            assert chunk_of_box.setdefault(box_of[mux_id], index) == index


_BOX_OF_144QV3 = {entry["mux"]: entry["read_out"].split(":")[0] for entry in WIRING_144QV3_QUEL3}


def test_port_resources_split_quel3_boxes_by_port_and_keep_quel1_modules() -> None:
    assert channel_port_resource("quel3-02-a01:8") == "quel3-02-a01:8"
    assert channel_port_resource(" quel3-02-a01 : 8 ") == "quel3-02-a01:8"
    assert channel_port_resource("quel3-02-a01:") == "quel3-02-a01"
    assert channel_port_resource(" :3") is None
    assert channel_port_resource("Q73A-1") == "Q73A"
    assert channel_port_resource("R21B-5") == "R21B"
    port_map = build_mux_port_map(WIRING_144QV3_QUEL3)
    assert port_map[9].isdisjoint(port_map[10])
    assert build_mux_module_map(WIRING_144QV3_QUEL3)[9] == {"quel3-02-a01"}


def test_hyphenated_box_ids_split_at_the_rightmost_separator() -> None:
    assert channel_physical_module("quel3-02-a01-1") == "quel3-02-a01"
    assert channel_physical_module("quel3-02-a01:1") == "quel3-02-a01"
    assert channel_port_resource("quel3-02-a01-1") == "quel3-02-a01:1"
    # Qubex reads a trailing non-numeric token as part of the box ID.
    assert channel_physical_module("quel3-box") == "quel3-box"


def test_mixed_separators_and_zero_padded_ports_name_one_port() -> None:
    assert channel_port_resource("quel3-02-a01:8") == channel_port_resource("quel3-02-a01-8")
    assert channel_port_resource("quel3-02-a01:08") == "quel3-02-a01:8"
    assert channel_port_resource("quel3-02-a01-08") == "quel3-02-a01:8"


def test_quel1_boxes_in_colon_syntax_still_conflict_by_module() -> None:
    assert channel_port_resource("R21B:5") == "R21B"
    assert channel_port_resource("Q73A:1") == channel_port_resource("Q73A-0") == "Q73A"
    wiring = [
        {"mux": 0, "ctrl": ["R21B:2"], "read_out": "Q73A:1"},
        {"mux": 1, "ctrl": ["R21B-4"], "read_out": "S159A:1"},
    ]
    port_map = build_mux_port_map(wiring)
    assert port_map[0] & port_map[1] == {"R21B"}


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("a01-8", "a01:8"),
        ("quel3-02-a01:8", "quel3-02-a01:+8"),
        ("quel3-02-a01-8", "quel3-02-a01: 08"),
        ("BOX_A:4", "BOX_A:5"),
        ("BOX_B:4", "BOX_B-5"),
        ("S98R:1", "S98R-2"),
        ("QT1:1", "QT1:2"),
    ],
)
def test_channels_qubex_reads_as_one_resource_never_share_a_wave(first: str, second: str) -> None:
    rows = [{"mux": 0, "ctrl": [first]}, {"mux": 1, "ctrl": [second]}]

    port_map = build_mux_port_map(rows)

    assert port_map[0] == port_map[1]
    assert partition_muxes_by_module_conflict([0, 1], port_map) == [[0], [1]]


def test_quel1_template_boxes_and_legacy_ids_occupy_their_whole_module() -> None:
    assert channel_port_resource("BOX_A:4") == "BOX_A"
    assert channel_port_resource("S98R:1") == "S98R"
    assert channel_port_resource("a01-8") == channel_port_resource("a01:8") == "a01"
    # Only a box ID that is not a single legacy token allows port-level concurrency.
    assert channel_port_resource("custom-readout:4") == "custom-readout:4"
    assert channel_port_resource("quel3-000-4") == "quel3-000:4"


def test_mixed_separator_muxes_on_one_port_never_share_a_stage(tmp_path: Path) -> None:
    wiring = [
        _quel3_mux(0, "quel3-01-a01", _LOWER_PORTS),
        {
            "mux": 1,
            "ctrl": ["quel3-01-a01-06", "quel3-01-a01-05"],
            # Read-in port 0 written as "-00" is MUX 0's "quel3-01-a01:0".
            "read_out": "quel3-01-a01-08",
            "read_in": "quel3-01-a01-00",
        },
    ]

    _, chunks = _chunk_muxes(tmp_path, wiring, [0, 1], 16)

    assert chunks == [[[0]], [[1]]]


def test_box_atomic_blocks_group_muxes_of_one_box() -> None:
    blocks = box_atomic_blocks(MUXES_144QV3_QUEL3, build_mux_module_map(WIRING_144QV3_QUEL3))

    assert blocks == [[6], [8], [9, 10], [15], [16, 22], [21], [27]]


def test_pack_blocks_balances_whole_blocks() -> None:
    blocks = [[6], [8], [9, 10], [15], [16, 22], [21], [27]]

    assert pack_blocks(blocks, 16) == [[9, 10], [16, 22], [6], [8], [15], [21], [27]]
    assert pack_blocks(blocks, 3) == [[9, 10, 15], [16, 21, 22], [6, 8, 27]]
    assert pack_blocks(blocks, 1) == [MUXES_144QV3_QUEL3]
    assert pack_blocks([], 4) == []
    with pytest.raises(ValueError, match="max_chunks"):
        pack_blocks(blocks, 0)


def test_144qv3_quel3_runs_in_one_stage_with_one_chunk_per_box(tmp_path: Path) -> None:
    schedule, chunks = _chunk_muxes(tmp_path, WIRING_144QV3_QUEL3, MUXES_144QV3_QUEL3, 16)

    assert chunks == [[[9, 10], [16, 22], [6], [8], [15], [21], [27]]]
    assert schedule.max_workers == 16
    first = schedule.stages[0].chunks[0]
    assert first.boxes == ["quel3-02-a01"]
    assert first.parallel_groups == [["36", "37", "38", "39"], ["40", "41", "42", "43"]]
    assert sorted(schedule.stages[0].qids, key=int) == [
        str(4 * mux_id + slot) for mux_id in MUXES_144QV3_QUEL3 for slot in range(4)
    ]


def test_144qv3_quel3_with_three_workers_packs_three_muxes_each(tmp_path: Path) -> None:
    _, chunks = _chunk_muxes(tmp_path, WIRING_144QV3_QUEL3, MUXES_144QV3_QUEL3, 3)

    assert len(chunks) == 1
    assert [len(chunk) for chunk in chunks[0]] == [3, 3, 3]
    assert sorted(mux for chunk in chunks[0] for mux in chunk) == MUXES_144QV3_QUEL3
    _assert_boxes_never_split(chunks[0], _BOX_OF_144QV3)


def test_144qv3_quel3_with_one_worker_runs_every_mux_in_one_chunk(tmp_path: Path) -> None:
    schedule, chunks = _chunk_muxes(tmp_path, WIRING_144QV3_QUEL3, MUXES_144QV3_QUEL3, 1)

    assert chunks == [[MUXES_144QV3_QUEL3]]
    assert schedule.stages[0].chunks[0].boxes == sorted(set(_BOX_OF_144QV3.values()))


def test_256_muxes_on_128_boxes_run_in_one_stage_of_16_chunks(tmp_path: Path) -> None:
    wiring = [
        _quel3_mux(mux_id, f"quel3-{mux_id // 2:03d}", (_LOWER_PORTS, _UPPER_PORTS)[mux_id % 2])
        for mux_id in range(256)
    ]
    box_of = {mux_id: f"quel3-{mux_id // 2:03d}" for mux_id in range(256)}

    schedule, chunks = _chunk_muxes(tmp_path, wiring, list(range(256)), 16)

    assert len(chunks) == 1
    assert [len(chunk) for chunk in chunks[0]] == [16] * 16
    assert [len(chunk.boxes) for chunk in schedule.stages[0].chunks] == [8] * 16
    assert sorted(mux for chunk in chunks[0] for mux in chunk) == list(range(256))
    _assert_boxes_never_split(chunks[0], box_of)


def test_a_shared_port_still_splits_the_stage(tmp_path: Path) -> None:
    wiring = [
        _quel3_mux(0, "quel3-01-a01", _LOWER_PORTS),
        # Shares read-in port 0 with MUX 0.
        _quel3_mux(1, "quel3-01-a01", (6, 5, 13, 12, 8, 0)),
        _quel3_mux(2, "quel3-01-a02", _LOWER_PORTS),
    ]

    _, chunks = _chunk_muxes(tmp_path, wiring, [0, 1, 2], 16)

    assert chunks == [[[0], [2]], [[1]]]


def test_quel1_wiring_keeps_module_level_stages(tmp_path: Path) -> None:
    def quel1_mux(mux_id: int, ctrl: str, read: str) -> dict[str, Any]:
        return {
            "mux": mux_id,
            "ctrl": [f"{ctrl}-{port}" for port in (2, 4, 9, 11)],
            "read_out": f"{read}-1",
            "read_in": f"{read}-0",
        }

    # MUXes 0 and 1 share readout module Q73A on different ports; QuEL-1 cannot
    # drive one module from two MUXes at once, so they stay in separate stages.
    wiring = [
        quel1_mux(0, "R21B", "Q73A"),
        quel1_mux(1, "Q73A", "Q73A"),
        quel1_mux(2, "S159A", "S159A"),
    ]

    _, by_port = _chunk_muxes(tmp_path, wiring, [0, 1, 2], 16)
    by_module = [
        sorted(stage.mux_ids)
        for stage in _scheduler(tmp_path, wiring).generate_from_mux([0, 1, 2]).stages
    ]

    assert [sorted(mux for chunk in stage for mux in chunk) for stage in by_port] == by_module
    assert all(len(stage) == len(by_module[index]) for index, stage in enumerate(by_port))
    assert len(by_port) == 2


def test_filtered_qubits_are_packed_and_an_empty_filter_gives_no_stage(tmp_path: Path) -> None:
    scheduler = _scheduler(tmp_path, WIRING_144QV3_QUEL3)

    schedule = scheduler.generate_parallel_batch_from_mux(
        mux_ids=MUXES_144QV3_QUEL3, max_workers=16, allowed_qids=["36", "64", "65"]
    )
    assert [[chunk.mux_ids for chunk in stage.chunks] for stage in schedule.stages] == [[[9], [16]]]
    assert schedule.stages[0].chunks[1].parallel_groups == [["64", "65"]]

    empty = scheduler.generate_parallel_batch_from_mux(
        mux_ids=MUXES_144QV3_QUEL3, max_workers=16, allowed_qids=["999"]
    )
    assert empty.stages == []


def test_standalone_qubits_follow_in_a_stage_of_their_own(tmp_path: Path) -> None:
    path = tmp_path / "wiring.yaml"
    path.write_text(yaml.safe_dump({"chip-x": WIRING_144QV3_QUEL3}))
    mapping = MuxMapping.from_groups(
        {9: ["36", "37"], 10: ["40", "41"]}, known_qids=["36", "37", "40", "41", "900"]
    )
    scheduler = OneQubitScheduler(chip_id="chip-x", wiring_config_path=path, mux_mapping=mapping)

    schedule = scheduler.generate_parallel_batch(["900", "41", "36", "37", "40"], max_workers=4)

    assert [
        (stage.box_type, [chunk.parallel_groups for chunk in stage.chunks])
        for stage in schedule.stages
    ] == [
        ("MIXED", [[["36", "37"], ["40", "41"]]]),
        (BOX_STANDALONE, [[["900"]]]),
    ]


def test_max_workers_must_be_positive(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="max_workers"):
        _scheduler(tmp_path, WIRING_144QV3_QUEL3).generate_parallel_batch(["36"], 0)
