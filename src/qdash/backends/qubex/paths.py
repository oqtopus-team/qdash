"""Locations of the Qubex configuration tree in containers and on the host."""

from __future__ import annotations

from pathlib import Path

from qdash.common.config.path_resolver import resolve_runtime_base_path
from qdash.common.config.paths import CONFIG_DIR

QUBEX_CONFIG_BASE: Path = CONFIG_DIR / "qubex-config"
"""Container directory of the Qubex configuration tree."""

REPO_QUBEX_CONFIG_BASE = Path("config/qubex-config")
"""Repository-relative fallback of the Qubex configuration tree for host execution."""


def resolve_qubex_config_dir() -> Path:
    """Resolve the Qubex configuration tree for host and container execution.

    ``CONFIG_PATH`` wins when it names an existing directory, then the container path,
    then the repository-local tree.
    """
    return resolve_runtime_base_path(
        env_name="CONFIG_PATH",
        container_path=QUBEX_CONFIG_BASE,
        repo_local_path=REPO_QUBEX_CONFIG_BASE,
    )


def qubex_wiring_path(chip_id: str) -> Path:
    """The chip's ``wiring.yaml`` in the resolved Qubex configuration tree."""
    return resolve_qubex_config_dir() / chip_id / "config" / "wiring.yaml"
