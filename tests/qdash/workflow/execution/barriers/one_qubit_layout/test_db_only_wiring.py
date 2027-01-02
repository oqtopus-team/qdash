"""Schedulers run on a backend that declares no wiring file (database-only backends).

When ``wiring_config_path`` is None and the backend has no ``WiringCapability``, MUX membership comes from the chip
topology alone: every requested qubit and coupling is still scheduled, with no
hardware-derived module or cross-MUX conflicts. A wiring file that is named
(explicitly or by the backend) but missing still raises ``FileNotFoundError``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping
from qdash.plugin_sdk import BackendCapability, BaseBackend, WiringCapability
from qdash.workflow.execution.barriers.one_qubit_layout.scheduler import OneQubitScheduler
from qdash.workflow.execution.barriers.one_qubit_layout.types import BOX_MIXED, BOX_STANDALONE
from qdash.workflow.planning.wiring import (
    declared_wiring_path,
    load_optional_wiring_config,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from qdash.workflow.execution.barriers.one_qubit_layout.types import ParallelBatchStage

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


def _muxes(stage: ParallelBatchStage) -> set[int]:
    return {mux_id for chunk in stage.chunks for mux_id in chunk.mux_ids}


def _scheduled(groups: list[list[str]]) -> list[str]:
    return sorted((qid for group in groups for qid in group), key=int)


# ------------------------------------------------------------------- loader


@pytest.mark.usefixtures("db_only")
def test_optional_loader_returns_none_when_the_backend_declares_no_wiring() -> None:
    assert load_optional_wiring_config("chip-x", None) is None
    assert declared_wiring_path("chip-x") is None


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
    schedule = OneQubitScheduler(chip_id="chip-x").generate_parallel_batch(LEGACY_QIDS, 1)

    assert [(stage.box_type, _muxes(stage)) for stage in schedule.stages] == [
        (BOX_MIXED, {0, 1, 2, 3})
    ]
    # One group per MUX.
    assert schedule.stages[0].chunks[0].parallel_groups == [
        ["0", "1", "2", "3"],
        ["4", "5", "6", "7"],
        ["8", "9", "10", "11"],
        ["12", "13", "14", "15"],
    ]
    assert schedule.qid_to_mux == {qid: int(qid) // 4 for qid in LEGACY_QIDS}
    assert schedule.metadata | {"chip_id": None} == {
        "total_qubits": 16,
        "box_a_count": 0,
        "box_b_count": 0,
        "mixed_count": 16,
        "standalone_count": 0,
        "wired": False,
        "num_stages": 1,
        "num_chunks": 1,
        "max_workers": 1,
        "chip_id": None,
    }


@pytest.mark.usefixtures("db_only")
def test_topology_stage_schedule_keeps_mux_and_standalone_qubits() -> None:
    scheduler = OneQubitScheduler(chip_id="chip-x", mux_mapping=_topology())

    schedule = scheduler.generate_parallel_batch_from_mux(
        mux_ids=[4, 9], max_workers=1, standalone_qids=["20", "1"]
    )

    assert [(stage.box_type, _muxes(stage)) for stage in schedule.stages] == [
        (BOX_MIXED, {4, 9}),
        (BOX_STANDALONE, set()),
    ]
    mux_stage, standalone_stage = schedule.stages
    assert mux_stage.chunks[0].parallel_groups == [["12", "3"], ["0", "17", "5", "2"]]
    assert standalone_stage.chunks[0].parallel_groups == [["1", "20"]]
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

    stages = scheduler.generate_parallel_batch(qids, 4)
    results = [
        stages,
        scheduler.generate_simultaneous_spectroscopy_batches(qids=qids, mode="all"),
    ]

    for result in results:
        assert result.metadata["wired"] is False
        assert result.metadata["standalone_count"] == 3
        assert result.qid_to_mux == {}
    assert stages.stages[0].chunks[0].parallel_groups == [["1", "6", "20"]]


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

    assert scheduler.generate_parallel_batch(["0", "12", "20"], 4).metadata["wired"] is True
    # The same wired scheduler reads no wiring for standalone targets.
    assert scheduler.generate_parallel_batch(["20"], 4).metadata["wired"] is False


# --------------------------------------------------- missing files still fail


def _one_qubit(path: Path | None) -> Callable[[], object]:
    scheduler = OneQubitScheduler(chip_id="chip-x", wiring_config_path=path)
    return lambda: scheduler.generate_parallel_batch(["0", "1"], 4)


@pytest.mark.usefixtures("db_only")
@pytest.mark.parametrize("make", [_one_qubit], ids=["one_qubit"])
def test_explicit_missing_wiring_file_raises_even_on_a_db_only_backend(
    tmp_path: Path, make: Callable[[Path | None], Callable[[], object]]
) -> None:
    run = make(tmp_path / "absent.yaml")

    with pytest.raises(FileNotFoundError, match="Wiring config not found"):
        run()


@pytest.mark.parametrize("make", [_one_qubit], ids=["one_qubit"])
def test_backend_declared_missing_wiring_file_raises(
    declares_missing_file: Path, make: Callable[[Path | None], Callable[[], object]]
) -> None:
    run = make(None)

    with pytest.raises(FileNotFoundError, match=str(declares_missing_file)):
        run()
