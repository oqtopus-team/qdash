"""Both schedulers load ``wiring.yaml`` through one shared loader.

The loader supports the chip-keyed and the group-keyed formats, an explicit
path or the wiring file the backend declares, and each scheduler caches the result per
instance.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar
from unittest.mock import MagicMock

import pytest
import yaml
from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping
from qdash.plugin_sdk import BackendCapability, BaseBackend, WiringCapability
from qdash.workflow.engine.scheduler.cr_scheduler import CRScheduler
from qdash.workflow.engine.scheduler.cr_utils import build_qubit_to_mux_map
from qdash.workflow.engine.scheduler.one_qubit_scheduler import OneQubitScheduler
from qdash.workflow.engine.scheduler.wiring import (
    default_wiring_path,
    load_optional_wiring_config,
)

if TYPE_CHECKING:
    from pathlib import Path

MUX_0 = {"mux": 0, "ctrl": [f"Q73A-{i}" for i in range(4)], "read_out": "Q73A-8"}
MUX_1 = {"mux": 1, "ctrl": [f"R21B-{i}" for i in range(4)], "read_out": "R21B-8"}
MUX_2 = {"mux": 2, "ctrl": [f"S159A-{i}" for i in range(4)], "read_out": "S159A-8"}


def _write(path: Path, data: dict[str, Any]) -> Path:
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return path


def test_chip_keyed_format_selects_only_that_chip(tmp_path: Path) -> None:
    path = _write(tmp_path / "wiring.yaml", {"other": [MUX_2], "chip-x": [MUX_0, MUX_1]})

    assert load_optional_wiring_config("chip-x", path) == [MUX_0, MUX_1]
    assert load_optional_wiring_config("chip-x", str(path)) == [MUX_0, MUX_1]


def test_group_keyed_format_flattens_groups_in_file_order(tmp_path: Path) -> None:
    path = _write(tmp_path / "wiring.yaml", {"B1": [MUX_2], "A2": [MUX_0, MUX_1]})

    assert load_optional_wiring_config("chip-x", path) == [MUX_2, MUX_0, MUX_1]


def test_default_path_comes_from_the_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(tmp_path / "wiring.yaml", {"chip-x": [MUX_0]})
    requested: list[str] = []

    @dataclass(frozen=True)
    class RecordingWiring(WiringCapability):
        @override
        def wiring_config_path(self, chip_id: str) -> Path:
            requested.append(chip_id)
            return path

    class WiredBackend(BaseBackend):
        capabilities: ClassVar[tuple[BackendCapability, ...]] = (RecordingWiring(),)

    monkeypatch.setattr(
        "qdash.workflow.backends.registry.backend_class",
        lambda name=None: WiredBackend if name == "wired" else BaseBackend,
    )

    assert default_wiring_path("chip-x", backend_name="wired") == path
    assert load_optional_wiring_config("chip-x", None, backend_name="wired") == [MUX_0]
    assert requested == ["chip-x", "chip-x"]


def test_backend_without_wiring_raises_file_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "qdash.workflow.backends.registry.backend_class", lambda name=None: BaseBackend
    )

    with pytest.raises(FileNotFoundError, match="'custom' declares no wiring configuration"):
        default_wiring_path("chip-x", backend_name="custom")
    assert load_optional_wiring_config("chip-x", None, backend_name="custom") is None


def test_qubex_and_fake_default_to_the_qubex_wiring_file() -> None:
    from qdash.workflow.backends.adapters import resolve_backend_class_capability
    from qdash_qubex.backend import QubexBackend
    from qdash_qubex.config.paths import get_qubex_paths
    from qdash_qubex_emulator.backend import QubexEmulatorBackend

    expected = get_qubex_paths().wiring_yaml("chip-x")
    for backend in (QubexBackend, QubexEmulatorBackend):
        wiring = resolve_backend_class_capability(backend, WiringCapability)
        assert wiring is not None
        assert wiring.wiring_config_path("chip-x") == expected


def test_missing_file_raises_file_not_found(tmp_path: Path) -> None:
    missing = tmp_path / "absent.yaml"

    with pytest.raises(FileNotFoundError, match="Wiring config not found"):
        load_optional_wiring_config("chip-x", missing)


def _cr_scheduler(path: Path) -> CRScheduler:
    return CRScheduler(
        username="u",
        chip_id="chip-x",
        wiring_config_path=path,
        chip_repo=MagicMock(),
        mux_mapping=MuxMapping.legacy(),
    )


@pytest.mark.parametrize(
    "make",
    [
        lambda path: OneQubitScheduler(chip_id="chip-x", wiring_config_path=path),
        _cr_scheduler,
    ],
    ids=["one_qubit", "cr"],
)
def test_schedulers_cache_wiring_per_instance(tmp_path: Path, make: Any) -> None:
    path = _write(tmp_path / "wiring.yaml", {"A2": [MUX_0], "B1": [MUX_1]})
    scheduler = make(path)

    first = scheduler._load_wiring_config()
    path.unlink()

    assert first == [MUX_0, MUX_1]
    assert scheduler._load_wiring_config() is first
    with pytest.raises(FileNotFoundError):
        make(path)._load_wiring_config()


def test_one_qubit_mux_map_matches_cr_mux_map(tmp_path: Path) -> None:
    """The 1-qubit scheduler joins wiring to MUX membership like the CR scheduler."""
    mapping = MuxMapping.from_groups({0: ["0", "1", "2", "3"], 1: ["4", "5", "6", "7"]})
    path = _write(tmp_path / "wiring.yaml", {"chip-x": [MUX_0, MUX_1, MUX_2]})
    scheduler = OneQubitScheduler(chip_id="chip-x", wiring_config_path=path, mux_mapping=mapping)
    wiring = scheduler._load_wiring_config()

    qid_to_mux = scheduler._build_qubit_to_mux_map(wiring)

    assert qid_to_mux == build_qubit_to_mux_map(wiring, mapping)
    # MUX 2 is wired but not defined by the topology, so it has no qubits.
    assert set(qid_to_mux.values()) == {0, 1}
    assert scheduler._build_qubit_to_mux_map([]) is qid_to_mux
