"""1-qubit stages are waves of MUXes that share no physical controller module.

One module accepts commands from one process at a time, so two MUXes may run
in one stage only when their ``ctrl``, ``read_out``, ``read_in`` and ``pump``
channels use disjoint modules. Box A, Box B and MIXED MUXes may share a stage.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.task_call import StepCalls, TaskCall, normalize_calls
from qdash.workflow.execution.barriers import one_qubit_strategy
from qdash.workflow.execution.barriers.one_qubit_layout.grouping import (
    build_mux_module_map,
    channel_physical_module,
    partition_muxes_by_module_conflict,
)
from qdash.workflow.execution.barriers.one_qubit_layout.scheduler import OneQubitScheduler
from qdash.workflow.execution.barriers.one_qubit_layout.types import (
    BOX_A,
    BOX_B,
    BOX_MIXED,
    BOX_STANDALONE,
    OneQubitScheduleResult,
    OneQubitStageInfo,
)
from qdash.workflow.execution.barriers.one_qubit_strategy import OneQubitStageRunner

if TYPE_CHECKING:
    from pathlib import Path

_CHANNEL_KEYS = ("read_out", "read_in", "pump")


def _mux(mux_id: int, ctrl: str, read: str | None = None) -> dict[str, Any]:
    """A MUX whose 4 ctrl ports sit on ``ctrl`` and whose read/pump ports sit on ``read``."""
    read = read or ctrl
    return {
        "mux": mux_id,
        "ctrl": [f"{ctrl}-{port}" for port in (2, 4, 9, 11)],
        "read_out": f"{read}-1",
        "read_in": f"{read}-0",
        "pump": f"{read}-3",
    }


# 64Qv3-like wiring. Box B ctrl modules drive two MUXes each (R21B: 0, 4;
# U10B: 3, 7; U13B: 10, 14) whose readout sits on a Box A module of a
# neighboring Box A MUX, so the conflict graph is the paths 1-0-4-5, 2-3-7-6
# and 8-10-14-9 plus isolated MUXes.
WIRING_64QV3 = [
    _mux(0, "R21B", "Q73A"),
    _mux(1, "Q73A"),
    _mux(2, "S159A"),
    _mux(3, "U10B", "S159A"),
    _mux(4, "R21B", "Q2A"),
    _mux(5, "Q2A"),
    _mux(6, "R20A"),
    _mux(7, "U10B", "R20A"),
    _mux(8, "U15A"),
    _mux(9, "R19A"),
    _mux(10, "U13B", "U15A"),
    _mux(11, "Q5A"),
    _mux(12, "S160A"),
    _mux(13, "R18A"),
    _mux(14, "U13B", "R19A"),
    _mux(15, "Q6A"),
]


def _scheduler(tmp_path: Path, wiring: list[dict[str, Any]]) -> OneQubitScheduler:
    path = tmp_path / "wiring.yaml"
    path.write_text(yaml.safe_dump({"chip-x": wiring}))
    return OneQubitScheduler(chip_id="chip-x", wiring_config_path=path)


def _modules(entry: dict[str, Any]) -> list[str]:
    """Module IDs of every channel, parsed independently of the scheduler."""
    channels = [*entry.get("ctrl", []), *(entry.get(key) for key in _CHANNEL_KEYS)]
    return [channel.split("-", 1)[0] for channel in channels if channel]


def _assert_no_shared_module(mux_ids: set[int], wiring: list[dict[str, Any]]) -> None:
    owners: dict[str, int] = {}
    for entry in wiring:
        if entry["mux"] not in mux_ids:
            continue
        for module_id in set(_modules(entry)):
            assert module_id not in owners, (
                f"MUXes {owners[module_id]} and {entry['mux']} share {module_id}"
            )
            owners[module_id] = entry["mux"]


def _assert_conflict_free(schedule: OneQubitScheduleResult, wiring: list[dict[str, Any]]) -> None:
    for stage in schedule.stages:
        _assert_no_shared_module(stage.mux_ids, wiring)


def _mux_range(mux_ids: range) -> list[str]:
    return [str(4 * mux_id + slot) for mux_id in mux_ids for slot in range(4)]


# ------------------------------------------------------------------ helpers


def test_physical_module_of_known_and_fallback_channel_forms() -> None:
    assert channel_physical_module("R21B-5") == "R21B"
    assert channel_physical_module("Q73A") == "Q73A"
    assert channel_physical_module("quel3-01:trx_p04") == "quel3-01"
    assert channel_physical_module("box_x-3") == "box_x"
    assert channel_physical_module("odd.name") == "odd.name"


def test_module_map_reads_every_channel_and_ignores_blank_ones() -> None:
    wiring = [
        _mux(0, "R21B", "Q73A"),
        {
            "mux": 1,
            "ctrl": ["quel3-01:trx_p04", "quel3-01:trx_p05"],
            "read_out": "quel3-02:trx_p00",
            "read_in": "",
            "pump": None,
        },
        {"mux": 2, "ctrl": []},
    ]

    assert build_mux_module_map(wiring) == {
        0: {"R21B", "Q73A"},
        1: {"quel3-01", "quel3-02"},
        2: set(),
    }


def test_whitespace_before_a_separator_names_the_same_module() -> None:
    assert channel_physical_module("quel3-02-a01:1") == "quel3-02-a01"
    assert channel_physical_module("quel3-02-a01 :2") == "quel3-02-a01"
    assert channel_physical_module(" :3") is None
    assert channel_physical_module(" - ") is None

    module_map = build_mux_module_map(
        [
            {"mux": 0, "ctrl": ["quel3-02-a01:1"]},
            {"mux": 1, "ctrl": ["quel3-02-a01 :2"], "read_out": " :3"},
        ]
    )

    assert module_map == {0: {"quel3-02-a01"}, 1: {"quel3-02-a01"}}
    assert partition_muxes_by_module_conflict([0, 1], module_map) == [[0], [1]]


def test_repeated_mux_rows_keep_the_modules_of_every_row() -> None:
    module_map = build_mux_module_map(
        [
            {"mux": 0, "ctrl": ["Q73A-1"]},
            {"mux": 1, "ctrl": ["R20A-2"]},
            {"mux": 0, "read_out": "R20A-1"},
        ]
    )

    assert module_map == {0: {"Q73A", "R20A"}, 1: {"R20A"}}
    assert partition_muxes_by_module_conflict([0, 1], module_map) == [[0], [1]]


def test_partition_balances_components_and_isolates_unknown_muxes() -> None:
    module_map = {
        0: {"Q73A", "R21B"},
        1: {"Q73A"},
        4: {"R21B", "Q2A"},
        5: {"Q2A"},
        6: {"R20A"},
        7: {"R20A"},
        9: {"S159A"},
        3: set(),
    }

    # Path 1-0-4-5 gives [0, 5] / [1, 4]; pair 6-7 and the isolated 9 fill the
    # lighter wave first; the unknown MUX 3 (also passed twice) runs last, alone.
    assert partition_muxes_by_module_conflict([9, 7, 6, 5, 4, 3, 3, 1, 0], module_map) == [
        [0, 5, 6, 9],
        [1, 4, 7],
        [3],
    ]
    assert partition_muxes_by_module_conflict([8], module_map) == [[8]]
    assert partition_muxes_by_module_conflict([], module_map) == []


def test_partition_colors_a_non_bipartite_component_with_dsatur() -> None:
    # Triangle 0-1-2 plus MUX 3 hanging off MUX 0. DSATUR colors 0, 1, 2, then
    # 3 like 1; the largest class [1, 3] takes the first wave.
    module_map = {0: {"X", "Z", "W"}, 1: {"X", "Y"}, 2: {"Y", "Z"}, 3: {"W"}}

    waves = partition_muxes_by_module_conflict([0, 1, 2, 3], module_map)

    assert waves == [[1, 3], [0], [2]]


# ------------------------------------------------------------------ scheduler


@pytest.mark.parametrize("num_muxes", [8, 14, 16])
def test_64qv3_wiring_fits_in_two_conflict_free_stages(tmp_path: Path, num_muxes: int) -> None:
    wiring = WIRING_64QV3[:num_muxes]
    qids = _mux_range(range(num_muxes))

    schedule = _scheduler(tmp_path, wiring).generate(qids)

    assert len(schedule.stages) == 2
    assert schedule.metadata["num_stages"] == 2
    assert sorted((qid for stage in schedule.stages for qid in stage.qids), key=int) == qids
    _assert_conflict_free(schedule, wiring)


def test_full_64qv3_wiring_stage_layout(tmp_path: Path) -> None:
    schedule = _scheduler(tmp_path, WIRING_64QV3).generate_from_mux(list(range(16)))

    assert [(stage.box_type, sorted(stage.mux_ids)) for stage in schedule.stages] == [
        (BOX_MIXED, [0, 2, 5, 7, 8, 11, 13, 14]),
        (BOX_MIXED, [1, 3, 4, 6, 9, 10, 12, 15]),
    ]
    assert schedule.metadata | {"chip_id": None} == {
        "total_qubits": 64,
        "box_a_count": 40,
        "box_b_count": 0,
        "mixed_count": 24,
        "standalone_count": 0,
        "wired": True,
        "num_stages": 2,
        "chip_id": None,
    }


def test_box_a_muxes_sharing_a_module_run_in_separate_stages(tmp_path: Path) -> None:
    wiring = [
        _mux(0, "Q73A", "R20A"),
        {**_mux(1, "Q73A", "S159A"), "ctrl": ["Q73A-5", "Q73A-6", "Q73A-7", "Q73A-8"]},
    ]

    schedule = _scheduler(tmp_path, wiring).generate(_mux_range(range(2)))

    assert [(stage.box_type, stage.mux_ids) for stage in schedule.stages] == [
        (BOX_A, {0}),
        (BOX_A, {1}),
    ]


def test_triangle_of_shared_modules_needs_three_stages(tmp_path: Path) -> None:
    wiring = [_mux(0, "X1A", "X2A"), _mux(1, "X2A", "X3A"), _mux(2, "X3A", "X1A")]

    schedule = _scheduler(tmp_path, wiring).generate(_mux_range(range(3)))

    assert [stage.mux_ids for stage in schedule.stages] == [{0}, {1}, {2}]
    _assert_conflict_free(schedule, wiring)


def test_mux_without_known_modules_runs_alone(tmp_path: Path) -> None:
    wiring = [_mux(0, "Q73A"), _mux(1, "S159A"), {"mux": 2, "ctrl": [""] * 4}]

    schedule = _scheduler(tmp_path, wiring).generate(_mux_range(range(3)))

    assert [(stage.box_type, stage.mux_ids) for stage in schedule.stages] == [
        (BOX_A, {0, 1}),
        (BOX_MIXED, {2}),
    ]


def test_wave_with_a_mux_of_unknown_box_type_is_mixed(tmp_path: Path) -> None:
    # MUX 1's box IDs name no A/B box type, but it shares no module with MUX 0.
    wiring = [
        _mux(0, "Q73A"),
        {"mux": 1, "ctrl": [f"quel3-02-a01:{port}" for port in range(4)]},
    ]

    schedule = _scheduler(tmp_path, wiring).generate(_mux_range(range(2)))

    assert [(stage.box_type, stage.mux_ids) for stage in schedule.stages] == [(BOX_MIXED, {0, 1})]
    assert OneQubitScheduler._wave_box_type([0], {0: {BOX_A}}) == BOX_A
    assert OneQubitScheduler._wave_box_type([0, 1], {0: {BOX_B}, 1: {BOX_B}}) == BOX_B
    assert OneQubitScheduler._wave_box_type([0, 1], {0: {BOX_A}, 1: set()}) == BOX_MIXED
    assert OneQubitScheduler._wave_box_type([0, 1], {0: {BOX_A}}) == BOX_MIXED


def test_rounds_follow_the_conflict_free_stages(tmp_path: Path) -> None:
    schedule = _scheduler(tmp_path, WIRING_64QV3).generate_rounds_from_mux(list(range(16)))

    # 2 waves × 4 local slots.
    assert schedule.total_rounds == 8
    qid_to_mux = schedule.qid_to_mux
    for round_ in schedule.rounds:
        _assert_no_shared_module({qid_to_mux[qid] for qid in round_.parallel_qids}, WIRING_64QV3)
    assert sorted(qid for r in schedule.rounds for qid in r.parallel_qids) == sorted(
        _mux_range(range(16))
    )


def test_standalone_qubits_still_run_last_one_at_a_time(tmp_path: Path) -> None:
    path = tmp_path / "wiring.yaml"
    path.write_text(yaml.safe_dump({"chip-x": WIRING_64QV3[:2]}))
    mapping = MuxMapping.from_groups(
        {0: _mux_range(range(1)), 1: _mux_range(range(1, 2))},
        known_qids=[*_mux_range(range(2)), "90", "91"],
    )
    scheduler = OneQubitScheduler(chip_id="chip-x", wiring_config_path=path, mux_mapping=mapping)

    schedule = scheduler.generate(["91", "4", "0", "90"])
    rounds = scheduler.generate_rounds(["91", "4", "0", "90"], use_checkerboard=False)

    assert [
        (stage.box_type, stage.mux_ids, stage.parallel_groups) for stage in schedule.stages
    ] == [
        (BOX_MIXED, {0}, [["0"]]),
        (BOX_A, {1}, [["4"]]),
        (BOX_STANDALONE, set(), [["90", "91"]]),
    ]
    assert [(r.box_type, r.parallel_qids) for r in rounds.rounds] == [
        (BOX_MIXED, ["0"]),
        (BOX_A, ["4"]),
        (BOX_STANDALONE, ["90"]),
        (BOX_STANDALONE, ["91"]),
    ]


# ------------------------------------------------------------------ execution


def _record_runs(calls: list[list[list[str]]]) -> Any:
    def run_mux_calibrations_parallel(
        *, mux_groups: list[list[str]], plan: Any, worker: Any, open_session: Any
    ) -> dict[str, Any]:
        calls.append(mux_groups)
        return {qid: {"status": "success"} for group in mux_groups for qid in group}

    return run_mux_calibrations_parallel


def _plan() -> StepCalls:
    return StepCalls(step_id="step", calls=normalize_calls([TaskCall(name="CheckRabi")]))


def _session() -> Any:
    return SimpleNamespace(worker_session_opener=None)


def _wave_wiring() -> list[dict[str, Any]]:
    """Stages MIXED {0, 2}, A {1}: MUX 0 (R21B + Q73A) conflicts with MUX 1 (Q73A)."""
    return [_mux(0, "R21B", "Q73A"), _mux(1, "Q73A"), _mux(2, "S159A", "R20B")]


def test_stage_runner_keeps_schedule_order_across_box_types(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[list[str]]] = []
    monkeypatch.setattr(
        "qdash.workflow.execution.barriers.one_qubit_strategy.run_mux_calibrations_parallel",
        _record_runs(calls),
    )
    # A box type may label non-adjacent waves; the runner must not regroup them.
    schedule = OneQubitScheduleResult(
        stages=[
            OneQubitStageInfo(box_type=box_type, qids=qids, parallel_groups=[qids])
            for box_type, qids in [(BOX_MIXED, ["0"]), (BOX_A, ["4"]), (BOX_MIXED, ["8"])]
        ],
        metadata={},
        mux_box_map={},
        qid_to_mux={},
    )
    runner = OneQubitStageRunner(_session())
    worker: Any = object()

    result = runner.execute_parallel_by_mux_schedule(schedule, plan=_plan(), worker=worker)

    assert calls == [[["0"]], [["4"]], [["8"]]]
    assert result == {
        "Box_MIXED": {"0": {"status": "success"}, "8": {"status": "success"}},
        "Box_A": {"4": {"status": "success"}},
    }


def test_stage_runner_runs_generated_waves_conflict_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[list[str]]] = []
    monkeypatch.setattr(
        "qdash.workflow.execution.barriers.one_qubit_strategy.run_mux_calibrations_parallel",
        _record_runs(calls),
    )
    schedule = _scheduler(tmp_path, WIRING_64QV3).generate(_mux_range(range(16)))
    runner = OneQubitStageRunner(_session())
    worker: Any = object()

    result = runner.execute_parallel_by_mux_schedule(schedule, plan=_plan(), worker=worker)

    assert calls == [stage.parallel_groups for stage in schedule.stages]
    for groups in calls:
        _assert_no_shared_module({schedule.qid_to_mux[g[0]] for g in groups}, WIRING_64QV3)
    assert len(result["Box_MIXED"]) == 64


def test_parallel_by_mux_strategy_runs_conflict_free_stages_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[list[str]]] = []
    monkeypatch.setattr(
        "qdash.workflow.execution.barriers.one_qubit_strategy.run_mux_calibrations_parallel",
        _record_runs(calls),
    )
    scheduler = _scheduler(tmp_path, _wave_wiring())
    monkeypatch.setattr(
        one_qubit_strategy.OneQubitParallelByMuxStrategy,
        "_scheduler",
        lambda self, session: scheduler,
    )
    recorded: list[tuple[str, Any]] = []
    session: Any = SimpleNamespace(
        worker_spec=lambda: "worker",
        worker_session_opener=None,
        record_stage_result=lambda key, value: recorded.append((key, value)),
    )
    config = one_qubit_strategy.OneQubitConfig(
        mux_ids=[0, 1, 2], exclude_qids=["2", "3"], plan=_plan()
    )

    result = one_qubit_strategy.OneQubitParallelByMuxStrategy().execute(session, config)

    assert calls == [[["0", "1"], ["8", "9", "10", "11"]], [["4", "5", "6", "7"]]]
    for groups in calls:
        _assert_no_shared_module(
            {scheduler.mux_mapping.mux_of(group[0]) for group in groups}, _wave_wiring()
        )
    assert list(result) == ["Box_MIXED", "Box_A"]
    assert sorted(result["Box_MIXED"], key=int) == ["0", "1", "8", "9", "10", "11"]
    assert recorded == [("1q_parallel_by_mux", result)]
