"""Synchronize locally applied manual calibration values to the config repository."""

from __future__ import annotations

import logging
import re
from contextlib import ExitStack
from typing import TYPE_CHECKING

from filelock import FileLock

from qdash.api.lib.backend_manifest import (
    BackendManifest,
    chip_params_directory,
    get_backend_manifest,
)
from qdash.api.schemas.calibration import CalibrationGitHubSync
from qdash.common.config.plugins import get_default_backend
from qdash.common.infrastructure.config_github import (
    config_github_credentials_available,
    config_github_settings,
    configured_branch,
    push_config_files,
)
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.repository.task_result_history import TaskResultHistoryRecord

logger = logging.getLogger(__name__)


def _params_directory(manifest: BackendManifest, config_base: Path, chip_id: str) -> Path:
    """Return the chip's params directory in the configuration tree, rejecting unsafe IDs."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", chip_id):
        raise ValueError("Invalid chip ID")
    return chip_params_directory(manifest, config_base, chip_id)


class CalibrationGitHubService:
    """Push only mapped files; a remote failure never undoes local calibration."""

    def sync(
        self, result: TaskResultHistoryRecord, backend: str | None = None
    ) -> CalibrationGitHubSync:
        """Publish the parameter files ``result`` changed in ``backend``'s configuration tree.

        ``backend`` defaults to the deployment's default backend.
        """
        sync = CalibrationGitHubSync()
        try:
            settings = config_github_settings()
            manifest = get_backend_manifest(backend or get_default_backend())
            if settings.get("enabled", True) is not True or manifest.parameter_yaml_sync is None:
                return sync
            config_base = manifest.config_tree_base()
            if config_base is None:
                return sync
            if not config_github_credentials_available():
                return sync
            names = sorted(manifest.resolve_parameter_yaml_file_names(result.output_parameters))
            if not names:
                return sync
            directory = _params_directory(manifest, config_base, result.chip_id)
            # Serialize publication and hold the same file locks as YAML writers.
            # Retries deliberately publish current accepted files, never old values.
            with FileLock(directory / ".github-sync.lock", timeout=10), ExitStack() as stack:
                for name in names:
                    stack.enter_context(FileLock(directory / (name + ".lock"), timeout=10))
                paths = [directory / name for name in names]
                files = {
                    path.relative_to(config_base).as_posix(): path.read_bytes() for path in paths
                }
                commit = push_config_files(
                    files,
                    f"Sync calibration params after {result.task_id}",
                    branch=configured_branch(settings),
                )
            sync = CalibrationGitHubSync(status="synced", commit=commit)
        except Exception:
            sync = CalibrationGitHubSync(
                status="failed",
                message="Calibration values are applied. GitHub synchronization failed; retry synchronization.",
            )
            logger.warning("GitHub synchronization failed for manual edit %s", result.task_id)
        try:
            MongoTaskResultHistoryRepository().record_github_sync(result, sync.model_dump())
        except Exception:
            logger.warning("Could not record GitHub sync status for manual edit %s", result.task_id)
        return sync
