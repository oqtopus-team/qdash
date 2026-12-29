"""Synchronize locally applied manual calibration values to the config repository."""

from __future__ import annotations

import logging
import time
from contextlib import nullcontext
from typing import TYPE_CHECKING, Any, Final

from filelock import FileLock

from qdash.api.lib.backend_leases import REQUEST_WAIT_SECONDS
from qdash.api.schemas.calibration import CalibrationGitHubSync
from qdash.api.services.backend_parameter_files import BackendParameterFiles, calibration_target
from qdash.common.infrastructure.config_github import (
    config_github_credentials_available,
    config_github_settings,
    configured_branch,
    push_config_files,
)
from qdash.repository.backend_apply_lease import LeaseHolder, hold_backend_resources
from qdash.repository.calibration_state import MongoCalibrationStateStore
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.repository.backend_apply_lease import HeldBackendResources
    from qdash.repository.calibration_state import CalibrationStateStore
    from qdash.repository.task_result_history import TaskResultHistoryRecord

logger = logging.getLogger(__name__)

# Attempts to publish while other writers keep changing the parameters.
_MAX_ATTEMPTS: Final = 3
_SETTLE_SECONDS: Final = 0.5


class CalibrationGitHubService:
    """Push only mapped files; a remote failure never undoes local calibration."""

    def __init__(self, calibration_state: CalibrationStateStore | None = None) -> None:
        """``calibration_state`` holds the authoritative values; None reads MongoDB."""
        self._calibration_state = calibration_state or MongoCalibrationStateStore()

    def sync(
        self,
        result: TaskResultHistoryRecord,
        backend: str | None = None,
        *,
        resources: HeldBackendResources | None = None,
    ) -> CalibrationGitHubSync:
        """Publish the parameter files ``result`` changed in ``backend``'s configuration tree.

        ``backend`` defaults to the deployment's default backend. ``resources`` are the leases
        the edit that wrote the files still holds; a later retry passes none and takes its
        own. Either way, the files are published only with the values the calibration database
        holds now, which may be newer than those of ``result``.
        """
        sync = CalibrationGitHubSync()
        try:
            settings = config_github_settings()
            files = BackendParameterFiles.find(
                project_id=result.project_id or "",
                chip_id=result.chip_id,
                qid=result.qid,
                parameters=result.output_parameters,
                backend=backend,
            )
            if (
                settings.get("enabled", True) is not True
                or files is None
                or not config_github_credentials_available()
            ):
                return sync
            held = (
                hold_backend_resources(
                    files.claims(),
                    LeaseHolder(
                        holder_id=f"manual-publication:{result.task_id}",
                        description=f"the publication of manual edit {result.task_id}",
                    ),
                    wait_seconds=REQUEST_WAIT_SECONDS,
                )
                if resources is None
                else nullcontext(resources)
            )
            with held as leases:
                commit = self._publish(files, result, leases, settings)
            sync = CalibrationGitHubSync(status="synced", commit=commit)
        except Exception as error:
            sync = CalibrationGitHubSync(
                status="failed",
                message="Calibration values are applied. GitHub synchronization failed; retry synchronization.",
            )
            logger.warning(
                "GitHub synchronization failed for manual edit %s: %s",
                result.task_id,
                # Git errors are already redacted by push_config_files.
                error,
            )
        try:
            MongoTaskResultHistoryRepository().record_github_sync(result, sync.model_dump())
        except Exception:
            logger.warning("Could not record GitHub sync status for manual edit %s", result.task_id)
        return sync

    def _publish(
        self,
        files: BackendParameterFiles,
        result: TaskResultHistoryRecord,
        leases: HeldBackendResources,
        settings: Mapping[str, Any],
    ) -> str:
        """Push the files with the stored values of the edited parameters; the commit's SHA.

        What an earlier write left in the files is never trusted. A starting session or a task
        export takes no lease on the chip and may have written an older value since, which it
        corrects only later.
        """
        names = sorted(result.output_parameters)
        directory = files.directory()
        for _ in range(_MAX_ATTEMPTS):
            stored = self._stored(files, names)
            if stored is None:
                time.sleep(_SETTLE_SECONDS)
                continue
            leases.renew()
            with FileLock(directory / ".github-sync.lock", timeout=10):
                # The backend keeps the files locked for the block, so the snapshot holds the
                # values it just wrote.
                with files.updated(stored, leases):
                    contents = {
                        (directory / name).relative_to(files.config_base).as_posix(): (
                            directory / name
                        ).read_bytes()
                        for name in sorted(files.file_names)
                    }
                    leases.renew()
                # A value stored before this check is in the snapshot or discards it; the writer
                # of a later one publishes it itself.
                current = self._stored(files, names)
                if current is None or _published(current) != _published(stored):
                    continue
                leases.renew()
                return push_config_files(
                    contents,
                    f"Sync calibration params after {result.task_id}",
                    branch=configured_branch(settings),
                )
        raise RuntimeError("the stored calibration kept changing; nothing was published")

    def _stored(self, files: BackendParameterFiles, names: list[str]) -> dict[str, Any] | None:
        """The stored parameters ``names``, or None while one of them is not settled.

        Raises ``ValueError`` when one is no longer stored: the files still hold its old value.
        """
        state = self._calibration_state.read_state(
            calibration_target(files.project_id, files.chip_id, files.qid)
        )
        parameters = {} if state is None else state.parameters
        missing = [name for name in names if name not in parameters]
        if state is None or missing:
            raise ValueError(f"The calibration database no longer holds {', '.join(missing)}")
        if state.unsettled.intersection(names):
            return None
        return {name: parameters[name] for name in names}


def _published(parameters: Mapping[str, Any]) -> dict[str, Any]:
    """The part of each parameter that reaches its file: the value and its unit."""
    return {
        name: (item.get("value"), item.get("unit") or "") if isinstance(item, dict) else (item, "")
        for name, item in parameters.items()
    }
