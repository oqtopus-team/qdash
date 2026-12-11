"""Read seed parameters from a chip's Qubex ``params/`` YAML.

QDash imports seed values through the ``SeedImportSpec`` of the Qubex manifests. Each
``params/<parameter>.yaml`` holds ``meta.unit`` and a ``data`` mapping keyed by Qubex
label: ``Q00`` for a qubit and ``Q00-Q01`` for a coupling.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import yaml

from qdash.plugin_sdk import ChipSetupError, SeedImportSpec, SeedParameterFile

if TYPE_CHECKING:
    from pathlib import Path

# params.yaml and props.yaml are legacy aggregate files, not one parameter each.
_AGGREGATE_FILES: Final = frozenset({"params", "props"})


def qubex_params_dir(tree_root: Path, chip_id: str) -> Path:
    """The chip's ``params/`` directory in the Qubex configuration tree."""
    return tree_root / chip_id / "params"


def list_qubex_parameters(params_dir: Path) -> list[str]:
    """The parameters with a YAML file in ``params_dir``, without the aggregate files."""
    return sorted(
        path.stem for path in params_dir.glob("*.yaml") if path.stem not in _AGGREGATE_FILES
    )


def read_qubex_parameter(params_dir: Path, name: str) -> SeedParameterFile | None:
    """The seed values of ``<name>.yaml``, or ``None`` when the file does not exist.

    Raises:
        ChipSetupError: The file is not a mapping with a ``data`` mapping.
    """
    path = params_dir / f"{name}.yaml"
    if not path.is_file():
        return None
    with path.open(encoding="utf-8") as f:
        payload = yaml.safe_load(f)
    if not isinstance(payload, dict):
        raise ChipSetupError(f"{path.name} is not a parameter file")
    meta = payload.get("meta") or {}
    data = payload.get("data") or {}
    if not isinstance(meta, dict) or not isinstance(data, dict):
        raise ChipSetupError(f"{path.name} has a malformed meta or data section")
    return SeedParameterFile(
        unit=str(meta.get("unit") or ""),
        values={str(label): value for label, value in data.items()},
    )


def parse_qubex_label(label: str) -> str | None:
    """QDash's qubit ID of a Qubex label (``Q024`` -> ``24``); ``None`` for a coupling."""
    if "-" in label:
        return None
    stripped = label.removeprefix("Q")
    return str(int(stripped)) if stripped.isdigit() else stripped


QUBEX_SEED_IMPORT: Final = SeedImportSpec(
    params_dir_resolver=qubex_params_dir,
    parameter_lister=list_qubex_parameters,
    parameter_reader=read_qubex_parameter,
    qid_parser=parse_qubex_label,
)
"""The ``SeedImportSpec`` of the Qubex manifests."""

__all__ = [
    "QUBEX_SEED_IMPORT",
    "list_qubex_parameters",
    "parse_qubex_label",
    "qubex_params_dir",
    "read_qubex_parameter",
]
