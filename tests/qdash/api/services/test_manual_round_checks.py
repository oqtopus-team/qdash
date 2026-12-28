"""Manual round checks read wiring.yaml only where the backend has a configuration tree."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from qdash.api.services import manual_round_checks
from qdash.api.services.manual_round_checks import check_rounds, load_chip_round_model
from qdash.common.manual_rounds import needs_wiring
from qdash.common.mux_mapping import MuxMapping

if TYPE_CHECKING:
    from pathlib import Path

MAPPING = MuxMapping.from_groups(
    {0: ["0", "1", "2", "3"], 1: ["4", "5", "6", "7"]},
    known_qids=[str(q) for q in range(8)],
)
WIRING_YAML = """
chip-1:
  - mux: 0
    ctrl: [Q0A-2, Q0A-3, Q0A-4, Q0A-5]
    read_out: Q0A-1
    read_in: Q0A-0
  - mux: 1
    ctrl: [Q1A-2, Q1A-3, Q1A-4, Q1A-5]
    read_out: Q1A-1
    read_in: Q1A-0
"""


@pytest.fixture
def config_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr("qdash_qubex.config.paths.resolve_qubex_config_dir", lambda: tmp_path)
    return tmp_path


def _write_wiring(config_dir: Path, text: str) -> None:
    path = config_dir / "chip-1" / "config" / "wiring.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(text)


def _load() -> manual_round_checks.ChipRoundModel:
    return load_chip_round_model("project", "chip-1", None, mux_mapping=lambda: MAPPING)


def _db_only_model(monkeypatch: pytest.MonkeyPatch) -> manual_round_checks.ChipRoundModel:
    monkeypatch.setenv("DEFAULT_BACKEND", "custom_sim")
    return load_chip_round_model(
        "project", "chip-1", lambda project, chip: ["0-1", "4-5"], mux_mapping=lambda: MAPPING
    )


def test_db_only_backend_reads_no_wiring(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "custom_sim")

    def no_tree() -> Path:
        raise AssertionError("a database-only backend must not read wiring.yaml")

    monkeypatch.setattr("qdash_qubex.config.paths.resolve_qubex_config_dir", no_tree)
    monkeypatch.setattr(manual_round_checks, "load_wiring_entries", no_tree)
    assert needs_wiring(MAPPING)

    model = _load()

    assert model.wiring == []
    assert model.wiring_error is None
    assert model.wiring_applicable is False
    assert model.mux_mapping is MAPPING


def test_db_only_backend_does_not_report_mux_qubits_as_unwired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = _db_only_model(monkeypatch)

    qubit = check_rounds("qubit", (("0", "4"), ("1",)), model, ["0", "1", "4"])
    pair = check_rounds("coupling", ((("0", "1"),),), model, ["0", "1"])

    assert qubit.issues == () and qubit.unchecked == ()
    assert pair.issues == () and pair.unchecked == ()


def test_db_only_backend_still_checks_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "custom_sim")
    result = check_rounds("qubit", (("0", "5"),), _load(), ["0"])
    assert any("5" in issue.targets for issue in result.issues)


@pytest.mark.parametrize("backend", ["qubex", "qubex_emulator"])
def test_config_tree_backend_checks_rounds_against_wiring(
    monkeypatch: pytest.MonkeyPatch, config_dir: Path, backend: str
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", backend)
    _write_wiring(config_dir, WIRING_YAML)

    model = _load()

    assert model.wiring_error is None and model.wiring_applicable is True
    assert [entry["mux"] for entry in model.wiring or []] == [0, 1]
    result = check_rounds("qubit", (("0", "1"),), model, ["0", "1"])
    assert any("share MUX 0" in issue.reason for issue in result.issues)


@pytest.mark.parametrize("backend", ["qubex", "qubex_emulator"])
def test_config_tree_backend_reports_missing_wiring(
    monkeypatch: pytest.MonkeyPatch, config_dir: Path, backend: str
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", backend)

    model = _load()

    assert model.wiring is None
    assert model.wiring_error is not None
    assert "could not be read" in model.wiring_error
    assert str(config_dir / "chip-1" / "config" / "wiring.yaml") in model.wiring_error
    result = check_rounds("qubit", (("0",),), model, ["0"])
    assert model.wiring_error in result.unchecked


def test_config_tree_backend_reports_unparseable_wiring(
    monkeypatch: pytest.MonkeyPatch, config_dir: Path
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "qubex")
    _write_wiring(config_dir, "chip-1: [unclosed")

    model = _load()

    assert model.wiring is None
    assert model.wiring_error is not None and "could not be read" in model.wiring_error


def test_db_only_backend_rejects_a_reversed_coupling(monkeypatch: pytest.MonkeyPatch) -> None:
    result = check_rounds("coupling", ((("1", "0"),),), _db_only_model(monkeypatch), ["0", "1"])
    assert [issue.reason for issue in result.issues] == [
        (
            "1-0 is not a coupling of the chip; 0-1 is, so swap control and target "
            "to run that direction"
        )
    ]


def test_db_only_backend_rejects_a_qubit_outside_the_topology(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "custom_sim")
    model = load_chip_round_model(
        "project", "chip-1", lambda project, chip: ["99-0"], mux_mapping=lambda: MAPPING
    )
    qubit = check_rounds("qubit", (("99",),), model, ["99"])
    pair = check_rounds("coupling", ((("99", "0"),),), model, ["99", "0"])
    assert [issue.reason for issue in qubit.issues] == [
        "qubit 99 is not defined by the chip topology"
    ]
    assert [issue.reason for issue in pair.issues] == [
        "99-0: qubit 99 is not defined by the chip topology"
    ]


def test_db_only_backend_runs_a_standalone_qubit_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "custom_sim")
    mapping = MuxMapping.from_groups(
        {0: ["0", "1", "2", "3"]}, known_qids=["0", "1", "2", "3", "8"]
    )
    model = load_chip_round_model(
        "project", "chip-1", lambda project, chip: ["0-1", "8-0"], mux_mapping=lambda: mapping
    )
    qubit = check_rounds("qubit", (("0", "8"),), model, ["0", "8"])
    pair = check_rounds("coupling", ((("8", "0"), ("0", "1")),), model, ["0", "1", "8"])
    assert [issue.targets for issue in qubit.issues] == [("8",)]
    assert [issue.targets for issue in pair.issues] == [("8-0",)]
