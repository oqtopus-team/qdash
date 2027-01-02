"""MUX targets resolve to the qubits the one-qubit scheduler would place, without it.

``resolve_target_qids`` reads the chip topology and the backend's wiring directly. These
tests hold it to the qubits (and the errors) of
``OneQubitScheduler.generate_parallel_batch_from_mux`` on chips of 64, 144 and 1024 qubits.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
import yaml
from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping, MuxMappingError, resolve_topology_mux_mapping
from qdash.datamodel.calibration_spec import CalibrationSpec, CalibrationSpecTargets
from qdash.plugin_sdk import BackendCapability, BaseBackend, WiringCapability
from qdash.workflow.backends import registry
from qdash.workflow.execution.barriers.one_qubit_layout import OneQubitScheduler
from qdash.workflow.planning import wiring
from qdash.workflow.service import spec_conversion, spec_runner
from qdash.workflow.service.spec_conversion import plan_run_resources, resolve_target_qids

from . import test_spec_runner as runs

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

lab = runs.lab

CHIP = "chip-1"
SIZES = (64, 144, 1024)

Rows = list[dict[str, Any]]
UseWiring = Callable[[Rows | None], None]


def wiring_rows(mux_ids: Iterable[int], ports: int = 4) -> Rows:
    """One row per MUX: neighbours share a readout module, on boxes A, B and both in turn."""
    return [
        {
            "mux": mux,
            "ctrl": [f"Q{mux}{'AB'[mux % 2]}-{port}" for port in range(ports)],
            "read_out": f"R{mux // 2}{'ABA'[mux % 3]}-{mux % 2}",
        }
        for mux in mux_ids
    ]


def wired_backend(path: Path | None) -> type[BaseBackend]:
    """A backend that keeps its wiring in the file at ``path``; ``None``: in no file."""
    if path is None:
        return BaseBackend
    file = path

    @dataclass(frozen=True)
    class FileWiring(WiringCapability):
        @override
        def wiring_config_path(self, chip_id: str) -> Path:
            return file

        @override
        def resource_wiring_path(self, chip_id: str) -> Path:
            return file

    class Wired(BaseBackend):
        capabilities: ClassVar[tuple[BackendCapability, ...]] = (FileWiring(),)

    return Wired


@pytest.fixture
def use_wiring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> UseWiring:
    """Make the run's backend one wired by the given rows, or one without a wiring file."""

    def use(rows: Rows | None) -> None:
        path = None
        if rows is not None:
            path = tmp_path / "wiring.yaml"
            path.write_text(yaml.safe_dump({CHIP: rows}))
        found = wired_backend(path)
        monkeypatch.setattr(registry, "backend_class", lambda name=None: found)

    return use


@pytest.fixture
def wiring_reads(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Every wiring file read to resolve targets, in order."""
    reads: list[Path] = []
    read = wiring._read_wiring_file

    def counted(chip_id: str, path: Path) -> Rows:
        reads.append(path)
        return read(chip_id, path)

    monkeypatch.setattr(wiring, "_read_wiring_file", counted)
    return reads


def scheduled(mapping: MuxMapping | None, mux_ids: list[int], excluded: list[str]) -> list[str]:
    """The qubits a ``parallel_batch`` schedule places."""
    schedule = OneQubitScheduler(
        chip_id=CHIP, mux_mapping=mapping
    ).generate_parallel_batch_from_mux(mux_ids, max_workers=4, exclude_qids=excluded)
    return sorted({qid for stage in schedule.stages for qid in stage.qids})


def resolved(mapping: MuxMapping | None, mux_ids: list[int], excluded: list[str]) -> list[str]:
    targets = CalibrationSpecTargets(mux_ids=mux_ids, exclude_qids=excluded)
    return resolve_target_qids(targets, CHIP, mux_mapping=mapping)


def template(size: int) -> MuxMapping:
    return resolve_topology_mux_mapping(f"square-lattice-mux-{size}")


def scattered(size: int) -> MuxMapping:
    """MUXes with ID gaps whose members are neither contiguous nor in order, and three
    standalone qubits outside every MUX."""
    muxes = size // 4
    groups = {
        3 * mux + 1: [7 * (mux + muxes * slot) + 3 for slot in (2, 0, 3, 1)] for mux in range(muxes)
    }
    members = [qid for group in groups.values() for qid in group]
    return MuxMapping.from_groups(groups, known_qids=[*members, 0, 1, 2])


@pytest.mark.parametrize("wired", [True, False], ids=["wired", "no-wiring-file"])
@pytest.mark.parametrize("build", [template, scattered], ids=["template", "scattered"])
@pytest.mark.parametrize("size", SIZES)
def test_resolved_qubits_are_the_scheduled_ones(
    use_wiring: UseWiring, size: int, build: Callable[[int], MuxMapping], wired: bool
) -> None:
    mapping = build(size)
    use_wiring(wiring_rows(mapping.mux_ids) if wired else None)
    every = mapping.mux_ids
    # One qubit of every third MUX, and the whole of the last one.
    excluded = [mapping.qids_of(mux)[1] for mux in every[::3]] + list(mapping.qids_of(every[-1]))

    found = resolved(mapping, every, [])
    kept = resolved(mapping, every, excluded)

    assert len(found) == size and not set(found) & set(mapping.standalone_qids)
    assert found == scheduled(mapping, every, [])
    assert set(kept) == set(found) - set(excluded)
    assert kept == scheduled(mapping, every, excluded)
    # A part of the chip, its MUXes listed backwards.
    part = every[1::2][::-1]
    assert resolved(mapping, part, excluded) == scheduled(mapping, part, excluded)


@pytest.mark.parametrize("size", SIZES)
def test_a_legacy_chip_keeps_only_its_wired_qubits(use_wiring: UseWiring, size: int) -> None:
    muxes = list(range(size // 4))
    use_wiring(wiring_rows(muxes[::2]))

    found = resolved(None, muxes, ["0"])

    assert found == sorted(str(4 * m + s) for m in muxes[::2] for s in range(4) if 4 * m + s)
    assert found == scheduled(None, muxes, ["0"])
    # Nothing left is no error on such a chip.
    assert resolved(None, [1], []) == scheduled(None, [1], []) == []


@pytest.mark.parametrize("size", SIZES)
def test_directed_pairs_name_their_qubits_without_wiring(
    use_wiring: UseWiring, wiring_reads: list[Path], size: int
) -> None:
    use_wiring([])
    # Every other pair runs from its higher qubit to its lower one.
    pairs = [(str(q + 1), str(q)) if q % 4 else (str(q), str(q + 1)) for q in range(0, size, 2)]

    found = resolve_target_qids(
        CalibrationSpecTargets(pairs=pairs), CHIP, mux_mapping=template(size)
    )

    assert set(found) == {str(q) for q in range(size)} and len(found) == size
    assert wiring_reads == []


TWO_MUXES = MuxMapping.from_groups({0: [0, 1, 2, 3], 1: [4, 5, 6, 7]}, known_qids=range(9))


@pytest.mark.parametrize(
    ("rows", "mapping", "mux_ids", "excluded", "message"),
    [
        (wiring_rows([0, 1]), TWO_MUXES, [0, 9], [], "9"),
        (wiring_rows([0]), TWO_MUXES, [0, 1], [], r"MUXes \[1\] .* have no row"),
        (wiring_rows([0, 1], ports=3), TWO_MUXES, [0], [], "uses slot 3 but"),
        (wiring_rows([0, 1]), TWO_MUXES, [0], ["0", "1", "2", "3"], "All qubits were excluded"),
        (None, TWO_MUXES, [0, 9], [], "9"),
    ],
    ids=["unknown-mux", "unwired-mux", "missing-port", "all-excluded", "unknown-mux-no-file"],
)
def test_targets_the_chip_cannot_run_are_refused_as_the_scheduler_does(
    use_wiring: UseWiring,
    rows: Rows | None,
    mapping: MuxMapping,
    mux_ids: list[int],
    excluded: list[str],
    message: str,
) -> None:
    use_wiring(rows)

    with pytest.raises(ValueError, match=message) as direct:
        resolved(mapping, mux_ids, excluded)
    with pytest.raises(ValueError, match=message) as by_scheduler:
        scheduled(mapping, mux_ids, excluded)

    assert type(direct.value) is type(by_scheduler.value)
    assert str(direct.value) == str(by_scheduler.value)


def test_an_empty_mux_list_is_refused_as_the_scheduler_does() -> None:
    with pytest.raises(ValueError, match="No MUX IDs provided"):
        wiring.resolve_mux_targets(CHIP, [], mux_mapping=TWO_MUXES)
    with pytest.raises(ValueError, match="No MUX IDs provided"):
        scheduled(TWO_MUXES, [], [])


def test_a_declared_wiring_file_must_exist(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    missing = wired_backend(tmp_path / "missing.yaml")
    monkeypatch.setattr(registry, "backend_class", lambda name=None: missing)

    with pytest.raises(FileNotFoundError, match=r"missing\.yaml"):
        resolved(TWO_MUXES, [0], [])
    with pytest.raises(FileNotFoundError, match=r"missing\.yaml"):
        scheduled(TWO_MUXES, [0], [])


def test_a_schedule_still_refuses_qubits_the_topology_does_not_define(
    use_wiring: UseWiring,
) -> None:
    use_wiring(wiring_rows([0, 1]))

    with pytest.raises(MuxMappingError, match=r"Qubits \['99'\] are not defined"):
        OneQubitScheduler(chip_id=CHIP, mux_mapping=TWO_MUXES).generate_parallel_batch(
            ["0", "99"], max_workers=4
        )


def _refuse_scheduling(*args: Any, **kwargs: Any) -> None:
    raise AssertionError("resolving targets must not build a schedule")


@pytest.mark.parametrize("size", SIZES)
def test_resolving_targets_never_builds_a_schedule(
    use_wiring: UseWiring, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    mapping = template(size)
    use_wiring(wiring_rows(mapping.mux_ids))
    for method in ("__init__", "generate_parallel_batch", "generate_parallel_batch_from_mux"):
        monkeypatch.setattr(OneQubitScheduler, method, _refuse_scheduling)
    spec = _mux_spec(mapping.mux_ids)

    assert len(resolved(mapping, mapping.mux_ids, [])) == size
    assert plan_run_resources(CHIP, spec, mux_mapping=mapping).resources


def _mux_spec(mux_ids: list[int]) -> CalibrationSpec:
    return CalibrationSpec.model_validate(
        {
            "spec_version": 4,
            "targets": {"mux_ids": mux_ids},
            "steps": [{"type": "OneQubit", "step_id": "freq", "tasks": [{"name": "CheckFreq"}]}],
        }
    )


@pytest.mark.parametrize("size", SIZES)
def test_resolved_qubits_reserve_the_same_hardware_without_another_read(
    use_wiring: UseWiring, wiring_reads: list[Path], size: int
) -> None:
    mapping = template(size)
    use_wiring(wiring_rows(mapping.mux_ids))
    part = mapping.mux_ids[: size // 8]
    spec = _mux_spec(part)

    alone = plan_run_resources(CHIP, spec, mux_mapping=mapping)
    assert len(wiring_reads) == 1
    qids = resolved(mapping, part, [])
    wiring_reads.clear()
    reused = plan_run_resources(CHIP, spec, mux_mapping=mapping, resolved_qids=qids)

    assert reused == alone and reused.resources and not reused.exclusive
    assert wiring_reads == []


def test_a_run_resolves_its_targets_and_reads_their_wiring_once(
    lab: runs.Lab,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    wiring_reads: list[Path],
) -> None:
    path = tmp_path / "wiring.yaml"
    path.write_text(yaml.safe_dump({runs.CHIP: wiring_rows([0, 1], ports=2)}))

    class WiredParityBackend(runs.ParityBackend):
        capabilities: ClassVar[tuple[Any, ...]] = (
            *runs.ParityBackend.capabilities,
            *wired_backend(path).capabilities,
        )

    registry.register_backend(runs.BACKEND, WiredParityBackend, overwrite=True)
    asked: list[CalibrationSpecTargets] = []

    def counted(targets: CalibrationSpecTargets, chip_id: str, **kwargs: Any) -> list[str]:
        asked.append(targets)
        return resolve_target_qids(targets, chip_id, **kwargs)

    monkeypatch.setattr(spec_runner, "resolve_target_qids", counted)
    monkeypatch.setattr(spec_conversion, "resolve_target_qids", counted)
    raw = _mux_spec([0, 1]).model_dump(mode="json", exclude_none=True)

    run = runs.run_pipeline(lab, raw)

    assert run.results["steps"]["freq"].successful_qids() == runs.QUBITS
    assert len(asked) == 1
    assert wiring_reads == [path]


@pytest.mark.parametrize("size", SIZES)
def test_schedules_still_keep_shared_modules_apart(use_wiring: UseWiring, size: int) -> None:
    mapping = template(size)
    rows = wiring_rows(mapping.mux_ids)
    use_wiring(rows)
    modules = {
        row["mux"]: {channel.rsplit("-", 1)[0] for channel in (*row["ctrl"], row["read_out"])}
        for row in rows
    }

    schedule = OneQubitScheduler(
        chip_id=CHIP, mux_mapping=mapping
    ).generate_parallel_batch_from_mux(mapping.mux_ids, max_workers=4)

    placed = [qid for stage in schedule.stages for qid in stage.qids]
    assert sorted(placed) == sorted(mapping.all_qids)
    for stage in schedule.stages:
        muxes = {mux for chunk in stage.chunks for mux in chunk.mux_ids}
        used = [module for mux in muxes for module in modules[mux]]
        assert len(used) == len(set(used)), stage.box_type
        assert {mapping.mux_of(qid) for qid in stage.qids} == muxes
