"""The parameter files a manual edit of one qubit or coupling is written to and published from."""

from __future__ import annotations

import logging
import re
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from qdash.api.lib.backend_manifest import (
    BackendManifest,
    chip_params_directory,
    get_backend_manifest,
    manifest_in_config_repository,
)
from qdash.common.config.plugins import get_default_backend
from qdash.plugin_sdk.qubit import qid_to_label
from qdash.repository.backend_apply_lease import BackendApplyLeaseLostError, chip_claims
from qdash.repository.calibration_state import CalibrationTarget
from qdash.repository.chip import MongoChipRepository

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping
    from contextlib import AbstractContextManager
    from pathlib import Path

    from qdash.repository.backend_apply_lease import HeldBackendResources, ResourceClaim

logger = logging.getLogger(__name__)


def calibration_target(project_id: str, chip_id: str, qid: str) -> CalibrationTarget:
    """The qubit, or the coupling when ``qid`` names two qubits, a manual edit writes."""
    return CalibrationTarget(
        project_id=project_id,
        chip_id=chip_id,
        qid=qid,
        target_type="coupling" if "-" in qid else "qubit",
    )


def _may_restore(failure: Exception, resources: HeldBackendResources) -> bool:
    """Whether the files may be put back after ``failure``: only while the leases are held.

    A lost lease is final, and a check that fails for any reason does not confirm them.
    """
    if isinstance(failure, BackendApplyLeaseLostError):
        return False
    try:
        resources.renew()
    except Exception:
        logger.warning("Could not confirm the leases after a failed update", exc_info=True)
        return False
    return True


@dataclass(frozen=True)
class BackendParameterFiles:
    """The mapped parameter files of one qubit or coupling in a backend's configuration tree."""

    manifest: BackendManifest
    config_base: Path
    project_id: str
    chip_id: str
    qid: str
    file_names: frozenset[str]

    @classmethod
    def find(
        cls,
        *,
        project_id: str,
        chip_id: str,
        qid: str,
        parameters: Mapping[str, Any],
        backend: str | None = None,
    ) -> BackendParameterFiles | None:
        """The files ``parameters`` are kept in, or None when the backend maps none of them.

        ``backend`` defaults to the deployment's default backend.
        """
        manifest = get_backend_manifest(backend or get_default_backend())
        if manifest.parameter_yaml_sync is None:
            return None
        config_base = manifest.config_tree_base()
        if config_base is None:
            return None
        names = manifest.resolve_parameter_yaml_file_names(dict(parameters))
        if not names:
            return None
        return cls(manifest, config_base, project_id, chip_id, qid, frozenset(names))

    def claims(self) -> tuple[ResourceClaim, ...]:
        """What to lease while these files are written or published.

        Publishing goes through a temporary clone, so the checkout is only shared.
        """
        in_repository = manifest_in_config_repository(self.manifest)
        return chip_claims(self.chip_id, repository="shared" if in_repository else None)

    def directory(self) -> Path:
        """The chip's parameter directory; HTTP 400 for a chip ID that is no directory name."""
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", self.chip_id):
            raise HTTPException(status_code=400, detail="Invalid chip ID")
        return chip_params_directory(self.manifest, self.config_base, self.chip_id)

    @contextmanager
    def updated(
        self, parameters: Mapping[str, Any], resources: HeldBackendResources
    ) -> Generator[None]:
        """Write ``parameters`` with the backend's own mapping for the caller's block.

        The files stay locked against their other writers during the block. When it raises, the
        backend restores them, but only when ``resources`` are confirmed to be still held: a
        holder that took over, such as a save on the Config page, may have written them since.
        """
        failure: Exception | None = None
        with self._backend_update(parameters):
            try:
                yield
            except Exception as exc:
                if _may_restore(exc, resources):
                    raise
                # Leaving the backend's block normally is what keeps it from restoring.
                failure = exc
        if failure is not None:
            logger.warning(
                "The parameter files of qid=%s on chip %s are left as they are after a failed "
                "update, because its leases are not confirmed to be held",
                self.qid,
                self.chip_id,
            )
            raise failure

    def _backend_update(self, parameters: Mapping[str, Any]) -> AbstractContextManager[None]:
        """The backend's own update, which restores the files when its block raises."""
        directory = self.directory()
        chip = MongoChipRepository().find_by_id(project_id=self.project_id, chip_id=self.chip_id)
        if chip is None:
            raise HTTPException(status_code=404, detail="Chip not found in this project")
        label = "-".join(qid_to_label(qid, chip.size) for qid in self.qid.split("-"))
        return self.manifest.apply_parameter_yaml_update(
            directory, self.qid, label, dict(parameters)
        )
