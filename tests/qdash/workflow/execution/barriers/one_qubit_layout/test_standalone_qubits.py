"""Schedulers keep standalone (non-multiplexed) qubits and run them conservatively.

A standalone qubit is a known qubit that the chip topology lists in no MUX.
``wiring.yaml`` maps only MUXes to hardware, so the schedulers never drop
such a qubit, never put it in a MUX, and never run it in parallel with other
work.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
import yaml

from qdash.common.mux_mapping import MuxMapping, MuxMappingError
from qdash.workflow.execution.barriers.one_qubit_layout.scheduler import OneQubitScheduler
from qdash.workflow.execution.barriers.one_qubit_layout.types import BOX_STANDALONE

if TYPE_CHECKING:
    from pathlib import Path

# MUX 9 lists slots out of qubit order; 6, 1 and 20 are standalone.
GROUPS = {9: ["0", "17", "5", "2"], 4: ["12", "3"]}
KNOWN = ["0", "1", "2", "3", "5", "6", "12", "17", "20"]
STANDALONE = ["1", "6", "20"]


def _wiring() -> list[dict[str, Any]]:
    return [
        {"mux": 9, "ctrl": [f"Q73A-{i}" for i in range(4)], "read_out": "Q73A-8"},
        {"mux": 4, "ctrl": [f"S159A-{i}" for i in range(4)], "read_out": "S159A-8"},
    ]


def _mapping() -> MuxMapping:
    return MuxMapping.from_groups(GROUPS, known_qids=KNOWN)


def _scheduler(tmp_path: Path, mapping: MuxMapping | None = None) -> OneQubitScheduler:
    path = tmp_path / "wiring.yaml"
    path.write_text(yaml.safe_dump({"chip-x": _wiring()}))
    return OneQubitScheduler(
        chip_id="chip-x", wiring_config_path=path, mux_mapping=mapping or _mapping()
    )


# ------------------------------------------------------------------ 1-qubit


def test_mixed_targets_keep_standalone_qubits_in_a_final_sequential_stage(
    tmp_path: Path,
) -> None:
    schedule = _scheduler(tmp_path).generate(qids=["20", "17", "0", "6", "12"])

    assert [stage.box_type for stage in schedule.stages] == ["A", BOX_STANDALONE]
    mux_stage, standalone_stage = schedule.stages
    assert mux_stage.parallel_groups == [["12"], ["0", "17"]]
    # One group: the standalone qubits run one at a time, in qubit order.
    assert standalone_stage.qids == ["6", "20"]
    assert standalone_stage.parallel_groups == [["6", "20"]]
    assert standalone_stage.mux_ids == set()
    assert "6" not in schedule.qid_to_mux
    assert schedule.metadata["standalone_count"] == 2


def test_all_standalone_targets_need_no_wiring(tmp_path: Path) -> None:
    mapping = MuxMapping.from_groups({}, known_qids=["0", "1", "2"])
    scheduler = OneQubitScheduler(
        chip_id="chip-x",
        wiring_config_path=tmp_path / "missing-wiring.yaml",
        mux_mapping=mapping,
    )

    schedule = scheduler.generate(qids=["2", "0"])
    rounds = scheduler.generate_rounds(qids=["2", "0"])
    batches = scheduler.generate_simultaneous_spectroscopy_batches(qids=["2", "0"], mode="all")

    assert [(s.box_type, s.parallel_groups) for s in schedule.stages] == [
        (BOX_STANDALONE, [["0", "2"]])
    ]
    assert [(r.box_type, r.parallel_qids) for r in rounds.rounds] == [
        (BOX_STANDALONE, ["0"]),
        (BOX_STANDALONE, ["2"]),
    ]
    assert [s.parallel_batches for s in batches.steps] == [[["0"]], [["2"]]]


def test_from_mux_adds_standalone_qubits_and_rejects_multiplexed_ones(tmp_path: Path) -> None:
    scheduler = _scheduler(tmp_path)

    schedule = scheduler.generate_from_mux(
        mux_ids=[4], exclude_qids=["20"], standalone_qids=["20", "1"]
    )

    assert [stage.qids for stage in schedule.stages] == [["12", "3"], ["1"]]
    with pytest.raises(MuxMappingError, match="not standalone"):
        scheduler.generate_from_mux(mux_ids=[4], standalone_qids=["17"])
    # Standalone qubits alone are a valid target without any MUX.
    only_standalone = scheduler.generate_from_mux(mux_ids=[], standalone_qids=STANDALONE)
    assert [stage.box_type for stage in only_standalone.stages] == [BOX_STANDALONE]


def test_unknown_qubits_are_rejected_not_treated_as_standalone(tmp_path: Path) -> None:
    with pytest.raises(MuxMappingError, match="not defined"):
        _scheduler(tmp_path).generate(qids=["0", "99"])


def test_rounds_run_one_standalone_qubit_per_round_after_mux_rounds(
    tmp_path: Path,
) -> None:
    schedule = _scheduler(tmp_path).generate_rounds_from_mux(
        mux_ids=[4, 9], use_checkerboard=False, standalone_qids=["6", "1"]
    )

    assert [(round_.box_type, round_.parallel_qids) for round_ in schedule.rounds] == [
        ("A", ["12", "0"]),
        ("A", ["3", "17"]),
        ("A", ["5"]),
        ("A", ["2"]),
        (BOX_STANDALONE, ["1"]),
        (BOX_STANDALONE, ["6"]),
    ]
    assert [round_.round_index for round_ in schedule.rounds] == list(range(6))


@pytest.mark.parametrize("mode", ["local_index", "all"])
def test_spectroscopy_batches_isolate_standalone_qubits(tmp_path: Path, mode: str) -> None:
    schedule = _scheduler(tmp_path).generate_simultaneous_spectroscopy_batches(
        qids=["17", "6", "12", "20"], mode=mode
    )

    standalone_steps = [step for step in schedule.steps if step.box_type == BOX_STANDALONE]
    assert [step.parallel_batches for step in standalone_steps] == [[["6"]], [["20"]]]
    mux_qids = [
        qid
        for step in schedule.steps
        if step.box_type != BOX_STANDALONE
        for batch in step.parallel_batches
        for qid in batch
    ]
    assert sorted(mux_qids, key=int) == ["12", "17"]
    indices = [step.step_index for step in schedule.steps]
    assert len(set(indices)) == len(indices)


def test_targeted_mux_without_a_wiring_row_is_rejected(tmp_path: Path) -> None:
    """A topology MUX missing from wiring.yaml fails instead of dropping its qubits."""
    # MUX 7 owns qubit 1 in the topology, but the wiring only lists MUXes 9 and 4.
    mapping = MuxMapping.from_groups({**GROUPS, 7: ["1"]}, known_qids=KNOWN)
    scheduler = _scheduler(tmp_path, mapping)

    for generate in (
        lambda: scheduler.generate(["1"]),
        lambda: scheduler.generate(["0", "1"]),
        lambda: scheduler.generate_rounds(["1"]),
        lambda: scheduler.generate_simultaneous_spectroscopy_batches(["1"]),
        lambda: scheduler.generate_from_mux([7]),
    ):
        with pytest.raises(MuxMappingError, match=r"MUXes \[7\].*no row in the wiring"):
            generate()
    # A wired selection of the same topology still schedules.
    assert scheduler.generate(["0"]).stages[0].qids == ["0"]


def test_legacy_mapping_keeps_skipping_unwired_muxes(tmp_path: Path) -> None:
    """Chips without a topology keep the historical drop of MUXes outside the wiring."""
    path = tmp_path / "wiring.yaml"
    path.write_text(yaml.safe_dump({"chip-x": [{"mux": 0, "ctrl": ["A-0"], "read_out": "A-8"}]}))
    scheduler = OneQubitScheduler(chip_id="chip-x", wiring_config_path=path)

    schedule = scheduler.generate(["0", "9"])

    assert [qid for stage in schedule.stages for qid in stage.qids] == ["0"]


def test_accepted_qubit_aliases_are_scheduled_by_canonical_id(tmp_path: Path) -> None:
    """``Q17`` and ``Q06`` are accepted as 17 and 6, so they are scheduled, not lost."""
    scheduler = _scheduler(tmp_path)

    schedule = scheduler.generate(["Q17", "Q06", "17"])

    assert [stage.qids for stage in schedule.stages] == [["17"], ["6"]]
    assert scheduler.generate_rounds(["Q06"]).rounds[0].parallel_qids == ["6"]
    batches = scheduler.generate_simultaneous_spectroscopy_batches(["Q17", "Q06"])
    assert [batch for step in batches.steps for batch in step.parallel_batches] == [
        ["17"],
        ["6"],
    ]
