"""Path resolution for workflow components.

This module provides project-scoped path management for workflow-related
directories and files. Path constants live in ``qdash.common.config.paths``;
import them from there directly.

Without an explicit base, the calibration data directory follows ``CALIB_DATA_PATH``
(``/app/calib_data`` when unset), read on every access, so a standalone worker on a lab
host writes under its own directory.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.common.config.paths import WORKFLOW_DIR, resolve_calib_data_base

if TYPE_CHECKING:
    from pathlib import Path


class PathResolver:
    """Resolve project-scoped paths for workflow infrastructure.

    This class provides methods to generate shared project-chip calibration
    paths and immutable execution artifact directories.

    Examples
    --------
    >>> resolver = PathResolver(calib_data_base=Path("/app/calib_data"))
    >>> resolver.execution_data_dir("proj-1", "chip-1", "20240101-001")
    PosixPath('/app/calib_data/projects/proj-1/chips/chip-1/executions/20240101/001')

    """

    def __init__(
        self,
        calib_data_base: Path | None = None,
        workflow_dir: Path | None = None,
    ) -> None:
        self._calib_data_base = calib_data_base
        self._workflow_dir = workflow_dir or WORKFLOW_DIR

    @property
    def calib_data_base(self) -> Path:
        """Base directory for calibration data: the explicit one, else ``CALIB_DATA_PATH``."""
        return self._calib_data_base or resolve_calib_data_base()

    @property
    def workflow_dir(self) -> Path:
        """Working directory for Prefect deployments."""
        return self._workflow_dir

    def project_chip_dir(self, project_id: str, chip_id: str) -> Path:
        """Get the shared calibration directory for a project chip."""
        return self.calib_data_base / "projects" / project_id / "chips" / chip_id

    def shared_data_dir(self, project_id: str, chip_id: str) -> Path:
        """Get the directory a project chip's executions share, such as backend artifacts."""
        return self.project_chip_dir(project_id, chip_id) / "shared"

    def execution_data_dir(self, project_id: str, chip_id: str, execution_id: str) -> Path:
        """Get the immutable artifact directory for an execution."""
        date_str, separator, index = execution_id.partition("-")
        if not separator or not date_str or not index:
            raise ValueError(f"Invalid execution_id: {execution_id!r}")
        return self.project_chip_dir(project_id, chip_id) / "executions" / date_str / index


# Default resolver instance
_default_resolver: PathResolver | None = None


def get_path_resolver() -> PathResolver:
    """Get the default PathResolver instance."""
    global _default_resolver
    if _default_resolver is None:
        _default_resolver = PathResolver()
    return _default_resolver
