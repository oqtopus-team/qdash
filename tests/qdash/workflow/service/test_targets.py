from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar
from unittest.mock import MagicMock, patch

import pytest
import yaml
from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping
from qdash.plugin_sdk import BackendCapability, BaseBackend, WiringCapability
from qdash.workflow.service.targets import AllQubitTargets, MuxTargets, QubitTargets

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize("targets", [MuxTargets([0]), QubitTargets(["0", "1"])])
def test_database_backed_coupling_targets_require_project_id(targets) -> None:
    with pytest.raises(ValueError, match="project_id is required"):
        targets.to_coupling_ids("chip-1")


def test_qubit_targets_pass_project_id_to_cr_scheduler() -> None:
    scheduler = MagicMock()
    scheduler.generate.return_value.parallel_groups = [[("0", "1")]]

    with patch("qdash.workflow.engine.CRScheduler", return_value=scheduler) as scheduler_cls:
        result = QubitTargets(["0", "1"]).to_coupling_ids("chip-1", project_id="proj-1")

    assert result == ["0-1"]
    scheduler_cls.assert_called_once_with(
        username="",
        chip_id="chip-1",
        project_id="proj-1",
        mux_mapping=None,
        backend_name=None,
    )


def test_mux_targets_schedule_pairs_among_resolved_qids_on_given_mapping() -> None:
    scheduler = MagicMock()
    scheduler.generate.return_value.parallel_groups = [[("0", "1"), ("2", "3")], [("1", "2")]]
    mapping = MagicMock()

    with (
        patch.object(MuxTargets, "to_qids", return_value=["0", "1", "2", "3"]) as to_qids,
        patch("qdash.workflow.engine.CRScheduler", return_value=scheduler) as scheduler_cls,
    ):
        result = MuxTargets([0]).to_coupling_ids(
            "chip-1", project_id="proj-1", mux_mapping=mapping, backend_name="lab"
        )

    assert result == ["0-1", "2-3", "1-2"]
    to_qids.assert_called_once_with("chip-1", mux_mapping=mapping, backend_name="lab")
    assert scheduler_cls.call_args.kwargs["mux_mapping"] is mapping
    assert scheduler_cls.call_args.kwargs["backend_name"] == "lab"
    scheduler.generate.assert_called_once_with(
        candidate_qubits=["0", "1", "2", "3"], max_parallel_ops=100
    )


def _wiring(path: Path, mux: int) -> Path:
    path.write_text(
        yaml.safe_dump(
            {"chip-1": [{"mux": mux, "ctrl": ["A-0", "A-1", "A-2", "A-3"], "read_out": "RA"}]}
        )
    )
    return path


@pytest.fixture
def lab_wiring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """``lab`` wires only MUX 1; the default backend wires only MUX 0."""
    lab_path = _wiring(tmp_path / "lab.yaml", 1)
    default_path = _wiring(tmp_path / "default.yaml", 0)
    asked: list[str | None] = []

    @dataclass(frozen=True)
    class FixedWiring(WiringCapability):
        path: Path

        @override
        def wiring_config_path(self, chip_id: str) -> Path:
            return self.path

    def wiring_backend(path: Path) -> type[BaseBackend]:
        class Wired(BaseBackend):
            capabilities: ClassVar[tuple[BackendCapability, ...]] = (FixedWiring(path),)

        return Wired

    lab, default = wiring_backend(lab_path), wiring_backend(default_path)

    def backend_class(name: str | None = None) -> type[BaseBackend]:
        asked.append(name)
        return lab if name == "lab" else default

    monkeypatch.setattr("qdash.workflow.backends.registry.backend_class", backend_class)
    return asked


def test_mux_targets_resolve_through_the_given_backends_wiring(
    lab_wiring: list[str | None],
) -> None:
    mapping = MuxMapping.from_groups({0: [0, 1, 2, 3], 1: [4, 5, 6, 7]})

    assert MuxTargets([1]).to_qids("chip-1", mux_mapping=mapping, backend_name="lab") == [
        "4",
        "5",
        "6",
        "7",
    ]
    assert AllQubitTargets(exclude_qids=["0", "1", "2", "3"]).to_qids(
        "chip-1", mux_mapping=mapping, backend_name="lab"
    ) == ["4", "5", "6", "7"]
    assert lab_wiring == ["lab", "lab"]


def test_mux_targets_without_a_backend_keep_the_default_wiring(
    lab_wiring: list[str | None],
) -> None:
    mapping = MuxMapping.from_groups({0: [0, 1, 2, 3], 1: [4, 5, 6, 7]})

    assert MuxTargets([0]).to_qids("chip-1", mux_mapping=mapping) == ["0", "1", "2", "3"]
    assert lab_wiring == [None]
