"""Which qubits a spec's targets name on the chip."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar

import pytest
import yaml
from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.calibration_spec import CalibrationSpecTargets
from qdash.plugin_sdk import BackendCapability, BaseBackend, WiringCapability
from qdash.workflow.service.spec_conversion import resolve_target_qids

if TYPE_CHECKING:
    from pathlib import Path

MAPPING = MuxMapping.from_groups({0: [0, 1, 2, 3], 1: [4, 5, 6, 7]})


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


@pytest.mark.parametrize(
    ("targets", "expected"),
    [
        # Listed qubits keep their order.
        ({"qids": ["3", "0"]}, ["3", "0"]),
        ({"pairs": [["2", "1"], ["1", "0"]]}, ["0", "1", "2"]),
    ],
    ids=["qids", "pairs"],
)
def test_listed_targets_name_their_qubits_without_any_wiring(
    lab_wiring: list[str | None], targets: dict[str, object], expected: list[str]
) -> None:
    parsed = CalibrationSpecTargets.model_validate(targets)

    assert resolve_target_qids(parsed, "chip-1", mux_mapping=MAPPING) == expected
    assert lab_wiring == []


@pytest.mark.parametrize(
    ("mux", "excluded", "backend", "expected"),
    [
        (1, [], "lab", ["4", "5", "6", "7"]),
        (1, ["5"], "lab", ["4", "6", "7"]),
        # Without a backend, the default one's wiring.
        (0, [], None, ["0", "1", "2", "3"]),
    ],
)
def test_mux_targets_resolve_through_the_given_backends_wiring(
    lab_wiring: list[str | None],
    mux: int,
    excluded: list[str],
    backend: str | None,
    expected: list[str],
) -> None:
    targets = CalibrationSpecTargets(mux_ids=[mux], exclude_qids=excluded)

    qids = resolve_target_qids(targets, "chip-1", mux_mapping=MAPPING, backend_name=backend)

    assert qids == expected
    assert lab_wiring == [backend]
