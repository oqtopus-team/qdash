"""The API-side behavior of the ``qubex`` backend.

``qdash-qubex`` publishes :data:`MANIFEST` in its ``qdash.plugins`` spec. The
API reads it without importing the backend adapter or the ``qubex`` library, so this module
imports only the configuration tree layer.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from qdash.plugin_sdk import (
    BackendManifest,
    ConfigTreeSpec,
    MuxLayoutSpec,
    ParameterYamlSyncSpec,
)
from qdash_qubex.config.chip_setup import qubex_chip_setup_spec
from qdash_qubex.config.mux_mapping import qubex_mux_mapping_errors
from qdash_qubex.config.params_updater import YamlParamsUpdater, resolve_param_yaml_file_names
from qdash_qubex.config.paths import qubex_wiring_path, resolve_qubex_config_dir
from qdash_qubex.config.preflight import QUBEX_SESSION_RUN_POLICY
from qdash_qubex.config.seed_import import QUBEX_SEED_IMPORT
from qdash_qubex.device_topology import DEVICE_TOPOLOGY_NOTE_READER
from qdash_qubex.reanalysis import REANALYSIS
from qdash_qubex.task_catalog_helpers import TASK_CATALOG_PARAMETER_HELPERS

if TYPE_CHECKING:
    from contextlib import AbstractContextManager


def _apply_qubex_parameter_yaml(
    params_dir: Path,
    qid: str,
    label: str,
    parameters: dict[str, Any],
) -> AbstractContextManager[None]:
    """Write ``parameters`` to the Qubex params YAML with the workflow worker's locks."""
    return YamlParamsUpdater(params_dir=params_dir, label=label).applied(qid, parameters)


FLOW_TEMPLATES_DIR: Final = Path(__file__).resolve().parent / "templates"
"""The Qubex flow templates and their ``templates.json`` index."""


def flow_templates_dir() -> Path:
    """Return the directory of the flow templates this backend contributes."""
    return FLOW_TEMPLATES_DIR


TASK_CATALOG_PATH: Final = Path(__file__).resolve().parent / "task_catalog.json"
"""The generated catalog of ``qdash_qubex.tasks`` that the API serves the Qubex tasks from."""


def task_catalog_path() -> Path:
    """Return the generated task catalog of this backend's bundled task package."""
    return TASK_CATALOG_PATH


MANIFEST: Final = BackendManifest(
    name="qubex",
    label="Qubex",
    source_dependencies=("qdash_qubex", "qubex", "qubecalib"),
    bundled_task_module="qdash_qubex.tasks",
    bundled_task_catalog_resolver=task_catalog_path,
    flow_templates_dir_resolver=flow_templates_dir,
    default_target_planners={"two_qubit": "qubex-cr"},
    capabilities=(
        ConfigTreeSpec(
            root_resolver=resolve_qubex_config_dir,
            wiring_path_resolver=qubex_wiring_path,
        ),
        qubex_chip_setup_spec(),
        QUBEX_SEED_IMPORT,
        ParameterYamlSyncSpec(
            file_names_resolver=resolve_param_yaml_file_names,
            applier=_apply_qubex_parameter_yaml,
        ),
        MuxLayoutSpec(
            validator=qubex_mux_mapping_errors,
            requirement=(
                "Qubex requires every qubit to be in a MUX, and MUX N to list qubits "
                "4N, 4N+1, 4N+2, 4N+3 in this order"
            ),
        ),
        QUBEX_SESSION_RUN_POLICY,
        REANALYSIS,
        DEVICE_TOPOLOGY_NOTE_READER,
        TASK_CATALOG_PARAMETER_HELPERS,
    ),
)
"""Manifest of the ``qubex`` backend: a Qubex configuration tree with params YAML sync."""

__all__ = [
    "FLOW_TEMPLATES_DIR",
    "MANIFEST",
    "TASK_CATALOG_PATH",
    "flow_templates_dir",
    "task_catalog_path",
]
