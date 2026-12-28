"""Locations of the Qubex configuration tree in containers and on the host.

``resolve_qubex_config_dir()`` finds the tree for the current process, and ``QubexPaths``
names the files of one chip inside it. Host-side locations are customized through ``.env``
and the ``compose.yaml`` volume mounts, or through ``QUBEX_CONFIG_PATH`` (the legacy
``CONFIG_PATH`` still works) and ``QDASH_HOME`` on a host.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from qdash.plugin_sdk.runtime import CONTAINER_CONFIG_DIR

QUBEX_PLUGIN_ID: Final = "qubex"
"""The plugin id that names the tree's directory under ``$QDASH_HOME/data/plugins``."""

QUBEX_CONFIG_PATH_ENV: Final = "QUBEX_CONFIG_PATH"
"""Environment variable naming an external Qubex configuration repository."""

CONFIG_PATH_ENV: Final = "CONFIG_PATH"
"""Legacy name of :data:`QUBEX_CONFIG_PATH_ENV`, read when that names no directory."""

CONFIG_PATH_ENVS: Final = (QUBEX_CONFIG_PATH_ENV, CONFIG_PATH_ENV)
"""The variables naming the tree, in precedence order."""

QUBEX_CONFIG_BASE: Path = CONTAINER_CONFIG_DIR / "qubex-config"
"""Container directory of the Qubex configuration tree."""

REPO_QUBEX_CONFIG_BASE = Path("config/qubex-config")
"""Repository-relative fallback of the Qubex configuration tree for host execution."""

DEFAULT_CALIB_NOTE_PATH = Path("/app/calib_note.json")
"""Default calibration note path (fallback)."""


def resolve_qubex_config_dir() -> Path:
    """Resolve the Qubex configuration tree for host and container execution.

    ``QUBEX_CONFIG_PATH`` wins when it names an existing directory, then the legacy
    ``CONFIG_PATH``, then ``$QDASH_HOME/data/plugins/qubex`` when ``QDASH_HOME`` is set, then the container path,
    then the repository-local tree (see ``qdash.plugin_sdk.resolve_plugin_data_dir``).
    """
    # Imported on first use, not with the plugin: an SDK older than contract 1.4.0 lacks it,
    # and QDash must reach the version handshake of the PluginSpec to reject the plugin with
    # an incompatibility error instead of an ImportError while loading its entry point.
    from qdash.plugin_sdk import resolve_plugin_data_dir

    return resolve_plugin_data_dir(
        QUBEX_PLUGIN_ID,
        env_name=CONFIG_PATH_ENVS,
        container_path=QUBEX_CONFIG_BASE,
        repo_local_path=REPO_QUBEX_CONFIG_BASE,
    )


def qubex_wiring_path(chip_id: str) -> Path:
    """The chip's ``wiring.yaml`` in the resolved Qubex configuration tree."""
    return resolve_qubex_config_dir() / chip_id / "config" / "wiring.yaml"


class QubexPaths:
    """Resolves paths for Qubex backend configuration files.

    Examples
    --------
    >>> paths = QubexPaths()
    >>> paths.config_dir("64Q")
    PosixPath('/app/config/qubex-config/64Q/config')

    >>> paths.wiring_yaml("64Q")
    PosixPath('/app/config/qubex-config/64Q/config/wiring.yaml')

    """

    def __init__(self, config_base: Path | None = None) -> None:
        self._config_base = config_base or QUBEX_CONFIG_BASE

    @property
    def config_base(self) -> Path:
        """Base directory for Qubex configurations."""
        return self._config_base

    @property
    def default_calib_note_path(self) -> Path:
        """Default calibration note path (fallback)."""
        return DEFAULT_CALIB_NOTE_PATH

    def chip_dir(self, chip_id: str) -> Path:
        """Get the base directory for a chip's configuration."""
        return self._config_base / chip_id

    def config_dir(self, chip_id: str) -> Path:
        """Get the config directory for a chip."""
        return self.chip_dir(chip_id) / "config"

    def params_dir(self, chip_id: str) -> Path:
        """Get the params directory for a chip."""
        return self.chip_dir(chip_id) / "params"

    def calibration_dir(self, chip_id: str) -> Path:
        """Get the calibration directory for a chip."""
        return self.chip_dir(chip_id) / "calibration"

    def wiring_yaml(self, chip_id: str) -> Path:
        """Get the wiring configuration file path."""
        return self.config_dir(chip_id) / "wiring.yaml"

    def box_yaml(self, chip_id: str) -> Path:
        """Get the box configuration file path."""
        return self.config_dir(chip_id) / "box.yaml"

    def params_yaml(self, chip_id: str) -> Path:
        """Get the params.yaml file path."""
        return self.params_dir(chip_id) / "params.yaml"

    def props_yaml(self, chip_id: str) -> Path:
        """Get the props.yaml file path."""
        return self.params_dir(chip_id) / "props.yaml"

    def calib_note_json(self, chip_id: str) -> Path:
        """Get the calibration note JSON file path."""
        return self.calibration_dir(chip_id) / "calib_note.json"


_default_qubex_paths: QubexPaths | None = None


def get_qubex_paths() -> QubexPaths:
    """Get the default QubexPaths instance, rooted at :func:`resolve_qubex_config_dir`.

    The worker then reads the same tree the API writes chips to: the container tree in Docker
    Compose, and ``QUBEX_CONFIG_PATH``, such as the home of ``qdash server start``, on a host.
    """
    global _default_qubex_paths
    if _default_qubex_paths is None:
        _default_qubex_paths = QubexPaths(resolve_qubex_config_dir())
    return _default_qubex_paths
