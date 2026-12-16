"""Schedulers run on a backend that declares no wiring file (database-only backends).

When ``wiring_config_path`` is None and the backend has no ``WiringCapability``, MUX membership comes from the chip
topology alone: every requested qubit and coupling is still scheduled, with no
hardware-derived module or cross-MUX conflicts. A wiring file that is named
(explicitly or by the backend) but missing still raises ``FileNotFoundError``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar
from unittest.mock import MagicMock

import pytest
from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping
from qdash.plugin_sdk import BackendCapability, BaseBackend, WiringCapability
from qdash.workflow.engine.scheduler.cr_scheduler import CRScheduler
from qdash.workflow.engine.scheduler.one_qubit_scheduler import OneQubitScheduler
from qdash.workflow.engine.scheduler.one_qubit_types import BOX_MIXED, BOX_STANDALONE
from qdash.workflow.engine.scheduler.wiring import (
    default_wiring_path,
    load_optional_wiring_config,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

# MUX 9 lists slots out of qubit order; 1, 6 and 20 are standalone.
GROUPS = {9: ["0", "17", "5", "2"], 4: ["12", "3"]}
KNOWN = ["0", "1", "2", "3", "5", "6", "12", "17", "20"]
LEGACY_QIDS = [str(qid) for qid in range(16)]


class DbOnlyBackend(BaseBackend):
    """Keeps all chip data in the database; declares no wiring file."""

    name = "db-only"


def _topology() -> MuxMapping:
    return MuxMapping.from_groups(GROUPS, known_qids=KNOWN)


@pytest.fixture
def db_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "qdash.workflow.backends.registry.backend_class", lambda name=None: DbOnlyBackend
    )


@pytest.fixture
def declares_missing_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    missing = tmp_path / "absent" / "wiring.yaml"

    @dataclass(frozen=True)
    class MissingFileWiring(WiringCapability):
        @override
        def wiring_config_path(self, chip_id: str) -> Path:
            return missing

    class MissingFileBackend(BaseBackend):
        capabilities: ClassVar[tuple[BackendCapability, ...]] = (MissingFileWiring(),)

    monkeypatch.setattr(
        "qdash.workflow.backends.registry.backend_class", lambda name=None: MissingFileBackend
    )
    return missing


def _scheduled(groups: list[list[str]]) -> list[str]:
    return sorted((qid for group in groups for qid in group), key=int)


# ------------------------------------------------------------------- loader


@pytest.mark.usefixtures("db_only")
def test_optional_loader_returns_none_when_the_backend_declares_no_wiring() -> None:
    assert load_optional_wiring_config("chip-x", None) is None
    # The strict helper keeps its contract for callers that require a file.
    with pytest.raises(FileNotFoundError, match="'db-only' declares no wiring"):
        default_wiring_path("chip-x")


@pytest.mark.usefixtures("db_only")
def test_optional_loader_still_rejects_an_explicit_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="Wiring config not found"):
        load_optional_wiring_config("chip-x", tmp_path / "absent.yaml")


def test_optional_loader_still_rejects_a_declared_missing_file(
    declares_missing_file: Path,
) -> None:
    with pytest.raises(FileNotFoundError, match=str(declares_missing_file)):
        load_optional_wiring_config("chip-x", None)


# ------------------------------------------------------------------ 1-qubit


@pytest.mark.usefixtures("db_only")
def test_legacy_stage_schedule_runs_every_mux_in_one_unconstrained_stage() -> None:
    schedule = OneQubitScheduler(chip_id="chip-x").generate(qids=LEGACY_QIDS)

    assert [(stage.box_type, stage.mux_ids) for stage in schedule.stages] == [
        (BOX_MIXED, {0, 1, 2, 3})
    ]
    # One sequential group per MUX: qubits of a MUX never run together.
    assert schedule.stages[0].parallel_groups == [
        ["0", "1", "2", "3"],
        ["4", "5", "6", "7"],
        ["8", "9", "10", "11"],
        ["12", "13", "14", "15"],
    ]
    assert schedule.qid_to_mux == {qid: int(qid) // 4 for qid in LEGACY_QIDS}
    assert schedule.mux_box_map == {}
    assert schedule.metadata | {"chip_id": None} == {
        "total_qubits": 16,
        "box_a_count": 0,
        "box_b_count": 0,
        "mixed_count": 16,
        "standalone_count": 0,
        "wired": False,
        "num_stages": 1,
        "chip_id": None,
    }


@pytest.mark.usefixtures("db_only")
def test_topology_stage_schedule_keeps_mux_and_standalone_qubits() -> None:
    scheduler = OneQubitScheduler(chip_id="chip-x", mux_mapping=_topology())

    schedule = scheduler.generate_from_mux(mux_ids=[4, 9], standalone_qids=["20", "1"])

    assert [(stage.box_type, stage.mux_ids) for stage in schedule.stages] == [
        (BOX_MIXED, {4, 9}),
        (BOX_STANDALONE, set()),
    ]
    mux_stage, standalone_stage = schedule.stages
    assert mux_stage.parallel_groups == [["12", "3"], ["0", "17", "5", "2"]]
    assert standalone_stage.parallel_groups == [["1", "20"]]
    assert _scheduled([stage.qids for stage in schedule.stages]) == [
        "0",
        "1",
        "2",
        "3",
        "5",
        "12",
        "17",
        "20",
    ]
    assert schedule.metadata["wired"] is False
    assert schedule.metadata["standalone_count"] == 2


@pytest.mark.usefixtures("db_only")
@pytest.mark.parametrize("use_checkerboard", [True, False])
def test_round_schedules_cover_every_qubit_once(use_checkerboard: bool) -> None:
    legacy = OneQubitScheduler(chip_id="chip-x").generate_rounds(
        qids=LEGACY_QIDS, use_checkerboard=use_checkerboard
    )
    topology = OneQubitScheduler(
        chip_id="chip-x", mux_mapping=_topology()
    ).generate_rounds_from_mux(
        mux_ids=[9, 4], use_checkerboard=use_checkerboard, standalone_qids=["6"]
    )

    assert _scheduled([r.parallel_qids for r in legacy.rounds]) == LEGACY_QIDS
    # All four MUXes share every round: no module conflict splits them.
    assert len(legacy.rounds) == 4
    assert {r.box_type for r in legacy.rounds} == {BOX_MIXED}
    assert _scheduled([r.parallel_qids for r in topology.rounds]) == [
        "0",
        "2",
        "3",
        "5",
        "6",
        "12",
        "17",
    ]
    assert topology.rounds[-1].box_type == BOX_STANDALONE
    assert [r.round_index for r in topology.rounds] == list(range(len(topology.rounds)))


@pytest.mark.usefixtures("db_only")
@pytest.mark.parametrize("mode", ["local_index", "all"])
def test_spectroscopy_batches_cover_every_qubit_once(mode: str) -> None:
    legacy = OneQubitScheduler(chip_id="chip-x").generate_simultaneous_spectroscopy_batches(
        qids=LEGACY_QIDS, mode=mode
    )
    topology = OneQubitScheduler(
        chip_id="chip-x", mux_mapping=_topology()
    ).generate_simultaneous_spectroscopy_batches_from_mux(
        mux_ids=[4, 9], mode=mode, standalone_qids=["1"]
    )

    def batch_qids(steps: list[Any]) -> list[str]:
        return _scheduled([batch for step in steps for batch in step.parallel_batches])

    assert batch_qids(legacy.steps) == LEGACY_QIDS
    assert batch_qids(topology.steps) == ["0", "1", "2", "3", "5", "12", "17"]
    assert topology.steps[-1].box_type == BOX_STANDALONE
    assert topology.metadata["wired"] is False


@pytest.mark.parametrize("backend", ["db_only", "declares_missing_file"])
def test_standalone_only_targets_read_no_wiring_and_report_unwired(
    request: pytest.FixtureRequest, backend: str
) -> None:
    """Standalone targets never read the wiring, so ``wired`` is False on any backend.

    A backend that declares a missing file does not fail either: nothing loads it.
    """
    request.getfixturevalue(backend)
    scheduler = OneQubitScheduler(chip_id="chip-x", mux_mapping=_topology())
    qids = ["20", "1", "6"]

    stages = scheduler.generate(qids=qids)
    results = [
        stages,
        scheduler.generate_rounds(qids=qids),
        scheduler.generate_simultaneous_spectroscopy_batches(qids=qids, mode="all"),
    ]

    for result in results:
        assert result.metadata["wired"] is False
        assert result.metadata["standalone_count"] == 3
        assert result.qid_to_mux == {}
    assert stages.stages[0].parallel_groups == [["1", "6", "20"]]


def test_mux_targets_on_a_wired_backend_report_wired(tmp_path: Path) -> None:
    wiring = tmp_path / "wiring.yaml"
    wiring.write_text(
        "chip-x:\n"
        "  - {mux: 9, ctrl: [Q73A-0, Q73A-1, Q73A-2, Q73A-3], read_out: Q73A-8}\n"
        "  - {mux: 4, ctrl: [S159A-0, S159A-1, S159A-2, S159A-3], read_out: S159A-8}\n"
    )
    scheduler = OneQubitScheduler(
        chip_id="chip-x", wiring_config_path=wiring, mux_mapping=_topology()
    )

    assert scheduler.generate(qids=["0", "12", "20"]).metadata["wired"] is True
    # The same wired scheduler reads no wiring for standalone targets.
    assert scheduler.generate(qids=["20"]).metadata["wired"] is False


# ------------------------------------------------------------------- CR pairs


def _cr_scheduler(
    mapping: MuxMapping, couplings: list[str], wiring_config_path: Path | None = None
) -> CRScheduler:
    scheduler = CRScheduler(
        username="alice",
        chip_id="chip-x",
        wiring_config_path=wiring_config_path,
        mux_mapping=mapping,
    )
    chip = MagicMock()
    chip.topology_id = None
    scheduler._chip = chip
    qids = sorted({qid for pair in couplings for qid in pair.split("-")}, key=int)
    # Increasing frequency with qubit ID: every listed control < target pair passes.
    scheduler._qubit_models = {
        qid: MagicMock(data={"qubit_frequency": {"value": 5.0 + int(qid) / 100}}) for qid in qids
    }
    scheduler._coupling_ids = couplings
    return scheduler


def _pair_set(groups: list[list[tuple[str, str]]]) -> set[str]:
    return {f"{control}-{target}" for group in groups for control, target in group}


LEGACY_COUPLINGS = ["0-1", "4-5", "12-13", "2-8", "6-9"]


@pytest.mark.usefixtures("db_only")
def test_cr_generate_schedules_every_pair_without_cross_mux_conflicts() -> None:
    schedule = _cr_scheduler(MuxMapping.legacy(), LEGACY_COUPLINGS).generate()

    assert _pair_set(schedule.parallel_groups) == set(LEGACY_COUPLINGS)
    assert schedule._mux_conflict_map == {}
    assert schedule._qid_to_mux == {
        qid: int(qid) // 4 for pair in LEGACY_COUPLINGS for qid in pair.split("-")
    }
    # Intra-MUX pairs on distinct MUXes share one group; inter-MUX pairs follow.
    assert sorted(schedule.parallel_groups[0]) == [("0", "1"), ("12", "13"), ("4", "5")]
    assert schedule.metadata["fast_pairs"] == 3
    assert schedule.metadata["slow_pairs"] == 2
    assert schedule.metadata["scheduled_pairs"] == len(LEGACY_COUPLINGS)
    assert schedule.filtering_stats["mux_filtered_out"] == 0


@pytest.mark.usefixtures("db_only")
def test_cr_pairs_sharing_a_mux_or_qubit_still_run_apart() -> None:
    schedule = _cr_scheduler(MuxMapping.legacy(), ["0-1", "2-3", "1-5"]).schedule_pairs(
        [("0", "1"), ("2", "3"), ("1", "5")]
    )

    group_of = {
        f"{c}-{t}": index for index, group in enumerate(schedule.parallel_groups) for c, t in group
    }
    assert set(group_of) == {"0-1", "2-3", "1-5"}
    assert group_of["0-1"] != group_of["2-3"]  # same MUX 0
    assert group_of["0-1"] != group_of["1-5"]  # shared qubit 1


@pytest.mark.usefixtures("db_only")
def test_cr_topology_schedule_keeps_standalone_pairs_and_drops_unknown_qubits() -> None:
    couplings = ["0-17", "3-12", "1-6", "5-20", "2-99"]
    scheduler = _cr_scheduler(_topology(), couplings)

    schedule = scheduler.generate()
    selected = scheduler.schedule_pairs([("0", "17"), ("3", "12"), ("1", "6")])
    plugin = scheduler.generate_with_plugins()

    assert _pair_set(schedule.parallel_groups) == {"0-17", "3-12", "1-6", "5-20"}
    assert schedule._mux_conflict_map == {}
    assert schedule.metadata["fast_pairs"] == 2
    groups = [sorted(f"{c}-{t}" for c, t in group) for group in schedule.parallel_groups]
    assert ["1-6"] in groups
    assert ["5-20"] in groups
    assert _pair_set(selected.parallel_groups) == {"0-17", "3-12", "1-6"}
    assert _pair_set(plugin.parallel_groups) == {"0-17", "3-12", "1-6", "5-20"}
    with pytest.raises(ValueError, match="missing from the wiring"):
        scheduler.schedule_pairs([("2", "99")])


# --------------------------------------------------- missing files still fail


def _one_qubit(path: Path | None) -> Callable[[], object]:
    scheduler = OneQubitScheduler(chip_id="chip-x", wiring_config_path=path)
    return lambda: scheduler.generate(qids=["0", "1"])


def _cr(path: Path | None) -> Callable[[], object]:
    return _cr_scheduler(MuxMapping.legacy(), ["0-1"], wiring_config_path=path).generate


@pytest.mark.usefixtures("db_only")
@pytest.mark.parametrize("make", [_one_qubit, _cr], ids=["one_qubit", "cr"])
def test_explicit_missing_wiring_file_raises_even_on_a_db_only_backend(
    tmp_path: Path, make: Callable[[Path | None], Callable[[], object]]
) -> None:
    run = make(tmp_path / "absent.yaml")

    with pytest.raises(FileNotFoundError, match="Wiring config not found"):
        run()


@pytest.mark.parametrize("make", [_one_qubit, _cr], ids=["one_qubit", "cr"])
def test_backend_declared_missing_wiring_file_raises(
    declares_missing_file: Path, make: Callable[[Path | None], Callable[[], object]]
) -> None:
    run = make(None)

    with pytest.raises(FileNotFoundError, match=str(declares_missing_file)):
        run()
