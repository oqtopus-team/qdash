"""The Qubex ``SeedImportSpec`` reads a chip's ``params/`` YAML."""

import ast
from pathlib import Path

import pytest
import yaml

from qdash.plugin_sdk import ChipSetupError, SeedParameterFile, unit_family
from qdash_qubex.config.seed_import import (
    QUBEX_SEED_IMPORT,
    _bound_names,
    implied_file_unit,
    list_qubex_parameters,
    parameter_units_of,
    parse_qubex_label,
    qubex_params_dir,
    read_qubex_parameter,
    registered_parameter_units,
)
from qdash_qubex.manifest import MANIFEST
from qdash_qubex.tasks.params import ALL_PARAMS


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


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("qubit_anharmonicity", "GHz"),
        ("qubit_frequency", "GHz"),
        ("control_frequency", "GHz"),
        ("readout_frequency", "GHz"),
        ("resonator_frequency", "GHz"),
        ("t1", "ns"),
        ("t2_echo", "ns"),
        ("t2_star", "ns"),
        ("readout_amplitude", "a.u."),
        ("not_a_registered_parameter", ""),
    ],
)
@pytest.mark.parametrize("meta", [{}, {"unit": ""}, {"unit": "  "}, None])
def test_a_file_without_a_unit_reports_the_unit_qubex_reads_it_in(
    tmp_path: Path, name: str, expected: str, meta: dict[str, str] | None
) -> None:
    # Qubex reads a unitless frequency in GHz and time in ns, whatever unit QDash stores.
    document: dict[str, object] = {"data": {"Q00": -0.35953}}
    if meta is not None:
        document["meta"] = meta
    (tmp_path / f"{name}.yaml").write_text(yaml.safe_dump(document))

    parameter = read_qubex_parameter(tmp_path, name)

    assert parameter == SeedParameterFile(unit=expected, values={"Q00": -0.35953})


def test_a_declared_unit_wins_over_the_implied_one(tmp_path: Path) -> None:
    (tmp_path / "qubit_anharmonicity.yaml").write_text(
        yaml.safe_dump({"meta": {"unit": "MHz"}, "data": {"Q00": -190.26}})
    )

    parameter = read_qubex_parameter(tmp_path, "qubit_anharmonicity")

    assert parameter is not None
    assert parameter.unit == "MHz"


def test_the_static_registry_read_matches_every_parameter_definition() -> None:
    assert registered_parameter_units() == {
        name: str(definition.unit) for name, definition in ALL_PARAMS.items()
    }


def test_only_absolute_sdk_imports_and_live_bindings_register_a_unit() -> None:
    module = ast.parse(
        "from qdash.plugin_sdk.canonical_params import t1 as decay, t2_echo, pi_amplitude\n"
        "from .qdash.plugin_sdk.canonical_params import qubit_frequency\n"
        "from qdash.plugin_sdk.canonical_params import not_canonical\n"
        'local = ParameterDef(name="local", unit=Unit.ns, description="Local")\n'
        "t2_echo = None\n"
        'stale = ParameterDef(name="stale", unit=Unit.ns, description="Stale")\n'
        "del stale\n"
    )

    assert parameter_units_of(module) == {"t1": "μs", "pi_amplitude": "a.u.", "local": "ns"}


@pytest.mark.parametrize(
    ("source", "bound"),
    [
        ("from lab.params import *\n", set()),
        ("from lab.params import t1 as decay\n", {"decay"}),
        ("import lab.params\n", {"lab"}),
    ],
)
def test_a_star_import_binds_no_name_as_the_task_catalog_reads_it(
    source: str, bound: set[str]
) -> None:
    [statement] = ast.parse(source).body
    assert _bound_names(statement) == bound


def test_every_registered_frequency_and_time_implies_a_qubex_base_unit() -> None:
    for name, definition in ALL_PARAMS.items():
        family = unit_family(definition.unit)
        expected = {"frequency": "GHz", "time": "ns"}.get(family or "", str(definition.unit))
        assert implied_file_unit(name) == expected, name
