"""Read seed parameters from a chip's Qubex ``params/`` YAML.

QDash imports seed values through the ``SeedImportSpec`` of the Qubex manifests. Each
``params/<parameter>.yaml`` holds ``meta.unit`` and a ``data`` mapping keyed by Qubex
label: ``Q00`` for a qubit and ``Q00-Q01`` for a coupling.

Qubex reads a file without ``meta.unit`` in its base units, ``GHz`` for a frequency and
``ns`` for a time. The reader reports that unit, found from the parameter's registered unit
in :mod:`qdash_qubex.tasks.params`, so QDash never takes such a value to be in the storage
unit.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path
from typing import Final

import yaml

from qdash.plugin_sdk import (
    CANONICAL_PARAMETERS,
    ChipSetupError,
    SeedImportSpec,
    SeedParameterFile,
    Unit,
    normalize_unit_label,
    unit_family,
)

# params.yaml and props.yaml are legacy aggregate files, not one parameter each.
_AGGREGATE_FILES: Final = frozenset({"params", "props"})

# The parameter registry, read statically: importing ``qdash_qubex.tasks`` would import every
# task and Qubex itself, which the API process that imports seeds does not install.
_PARAMS_MODULE: Final = Path(__file__).resolve().parent.parent / "tasks" / "params.py"
_PARAMETER_DEF: Final = "ParameterDef"
_CANONICAL_PARAMS_MODULE: Final = "qdash.plugin_sdk.canonical_params"


def _literal_unit(node: ast.expr) -> str | None:
    """The unit label of a ``Unit.<MEMBER>`` or string literal ``unit`` argument."""
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == Unit.__name__
    ):
        member = getattr(Unit, node.attr, None)
        return member.value if isinstance(member, Unit) else None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return str(normalize_unit_label(node.value))
    return None


def _bound_names(node: ast.stmt) -> set[str]:
    """The module-level names a statement binds or deletes.

    Keep in step with ``bound_names`` in ``qdash.api.lib.task_catalog.registry``, which
    the plugin boundary forbids importing; both decide which definitions a registry binds.
    """
    if isinstance(node, ast.Import | ast.ImportFrom):
        # A star import binds names that cannot be read statically, so it binds none here.
        return {
            alias.asname or alias.name.partition(".")[0]
            for alias in node.names
            if alias.name != "*"
        }
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return {node.name}
    targets: list[ast.expr] = []
    if isinstance(node, ast.Assign | ast.Delete):
        targets = list(node.targets)
    elif isinstance(node, ast.AugAssign) or (
        isinstance(node, ast.AnnAssign) and node.value is not None
    ):
        targets = [node.target]
    return {
        target.id
        for root in targets
        for target in ast.walk(root)
        if isinstance(target, ast.Name) and isinstance(target.ctx, ast.Store | ast.Del)
    }


def _parameter_def(node: ast.stmt) -> tuple[str, str, str] | None:
    """``(attribute, name, unit)`` of a ``<attribute> = ParameterDef(...)`` with literals."""
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target, call = node.targets[0], node.value
    elif isinstance(node, ast.AnnAssign):
        target, call = node.target, node.value
    else:
        return None
    if not (
        isinstance(target, ast.Name)
        and isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == _PARAMETER_DEF
    ):
        return None
    arguments = {keyword.arg: keyword.value for keyword in call.keywords}
    name = arguments.get("name")
    unit = _literal_unit(arguments["unit"]) if "unit" in arguments else None
    if isinstance(name, ast.Constant) and isinstance(name.value, str) and unit is not None:
        return target.id, name.value, unit
    return None


def parameter_units_of(module: ast.Module) -> dict[str, str]:
    """The unit each ``ParameterDef`` a registry module binds stores, by parameter name.

    A definition imported with ``from qdash.plugin_sdk.canonical_params import <name>``
    stores the SDK's unit. Statements run in order, so a later statement that binds the same
    attribute to anything else removes the definition.
    """
    bindings: dict[str, tuple[str, str]] = {}
    for node in module.body:
        for bound in _bound_names(node):
            bindings.pop(bound, None)
        if isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module == _CANONICAL_PARAMS_MODULE:
                for alias in node.names:
                    canonical = CANONICAL_PARAMETERS.get(alias.name)
                    if canonical is not None:
                        bindings[alias.asname or alias.name] = (
                            canonical.name,
                            str(canonical.unit),
                        )
            continue
        definition = _parameter_def(node)
        if definition is not None:
            attribute, name, unit = definition
            bindings[attribute] = (name, unit)
    return dict(bindings.values())


@functools.cache
def registered_parameter_units() -> dict[str, str]:
    """The unit each ``ParameterDef`` in :mod:`qdash_qubex.tasks.params` stores, by name."""
    return parameter_units_of(ast.parse(_PARAMS_MODULE.read_text(encoding="utf-8")))


def implied_file_unit(name: str) -> str:
    """The unit Qubex reads ``<name>.yaml`` in when the file declares no ``meta.unit``.

    A registered frequency parameter is read in ``GHz`` and a time parameter in ``ns``, the
    Qubex base units; any other registered parameter in its registered unit. An unknown
    parameter's unit is unknown, so it is empty.
    """
    unit = registered_parameter_units().get(name)
    if unit is None:
        return ""
    family = unit_family(unit)
    if family == "frequency":
        return Unit.GHz.value
    if family == "time":
        return Unit.ns.value
    return unit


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

    A file without ``meta.unit`` reports the unit Qubex reads it in (see
    :func:`implied_file_unit`).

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
    declared_unit = str(meta.get("unit") or "").strip()
    return SeedParameterFile(
        unit=declared_unit or implied_file_unit(name),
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
    "implied_file_unit",
    "list_qubex_parameters",
    "parse_qubex_label",
    "qubex_params_dir",
    "read_qubex_parameter",
    "registered_parameter_units",
]
