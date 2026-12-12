"""The Qubex ``SeedImportSpec`` reads a chip's ``params/`` YAML."""

from pathlib import Path

import pytest
import yaml

from qdash.plugin_sdk import ChipSetupError, SeedParameterFile
from qdash_qubex.config.seed_import import (
    QUBEX_SEED_IMPORT,
    list_qubex_parameters,
    parse_qubex_label,
    qubex_params_dir,
    read_qubex_parameter,
)
from qdash_qubex.manifest import MANIFEST


def test_the_manifest_imports_seeds_with_the_qubex_spec() -> None:
    assert MANIFEST.seed_import is QUBEX_SEED_IMPORT


def test_the_params_dir_is_the_chip_params_directory(tmp_path: Path) -> None:
    assert qubex_params_dir(tmp_path, "64Qv3") == tmp_path / "64Qv3" / "params"


def test_the_lister_skips_the_aggregate_files(tmp_path: Path) -> None:
    for name in ("t1.yaml", "qubit_frequency.yaml", "params.yaml", "props.yaml", "notes.txt"):
        (tmp_path / name).touch()

    assert list_qubex_parameters(tmp_path) == ["qubit_frequency", "t1"]


def test_the_reader_returns_the_unit_and_values_by_label(tmp_path: Path) -> None:
    (tmp_path / "qubit_frequency.yaml").write_text(
        yaml.safe_dump(
            {"meta": {"unit": "GHz", "description": "f"}, "data": {"Q00": 5.0, 24: None}}
        )
    )

    assert read_qubex_parameter(tmp_path, "qubit_frequency") == SeedParameterFile(
        unit="GHz", values={"Q00": 5.0, "24": None}
    )
    assert read_qubex_parameter(tmp_path, "t1") is None


@pytest.mark.parametrize("content", ["", "data: {}\n", "meta:\n  unit: ns\n"])
def test_a_file_without_values_reads_as_empty(tmp_path: Path, content: str) -> None:
    (tmp_path / "t1.yaml").write_text(content)

    if content == "":
        with pytest.raises(ChipSetupError, match="not a parameter file"):
            read_qubex_parameter(tmp_path, "t1")
        return
    parameter = read_qubex_parameter(tmp_path, "t1")
    assert parameter is not None
    assert parameter.values == {}


def test_a_malformed_file_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "t1.yaml").write_text("data: [1, 2]\n")
    with pytest.raises(ChipSetupError, match="malformed"):
        read_qubex_parameter(tmp_path, "t1")

    (tmp_path / "t2.yaml").write_text("invalid: yaml: content: [")
    with pytest.raises(yaml.YAMLError):
        read_qubex_parameter(tmp_path, "t2")


@pytest.mark.parametrize(
    ("label", "qid"),
    [("Q024", "24"), ("Q000", "0"), ("24", "24"), ("Q024-Q025", None), ("custom", "custom")],
)
def test_labels_map_to_qdash_qubit_ids(label: str, qid: str | None) -> None:
    assert parse_qubex_label(label) == qid
