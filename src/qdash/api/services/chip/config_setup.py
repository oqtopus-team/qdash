"""Create the configuration directory of a new chip in the backend's configuration tree.

QDash keeps one directory per chip in the deployment backend's configuration tree and runs
it with ``system_id == chip_id``. A backend whose manifest lists a ``ChipSetupSpec`` decides
what the directory holds; :class:`ChipConfigSetup` handles everything around it:

* it validates the chip ID, the source system and the controller backend;
* it lists the systems a new chip can copy hardware files from, through the spec's
  ``source_describer``;
* it resolves the configuration presets of the deployment backend;
* it has the spec's ``writer`` or ``preset_writer`` fill a staging directory inside the
  tree, then moves the directory into place, so a failed write leaves nothing behind;
* it gives the new files the tree's owner when the API runs as root.

An existing chip directory is never modified. A backend without a ``ChipSetupSpec`` keeps its
chips in the database only, and a new chip gets no directory.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from qdash.api.lib.backend_manifest import (
    get_backend_manifest,
    list_registered_backend_manifests,
)
from qdash.common.config.plugins import get_default_backend
from qdash.common.plugins import validate_backend_name
from qdash.common.utils.chip_id import CHIP_ID_PATTERN, RESERVED_CHIP_IDS, validate_chip_id
from qdash.plugin_sdk import ChipSetupError, ChipSetupRequest

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.plugin_sdk import BackendManifest, ChipSetupSource, ChipSetupSpec, ConfigPreset

__all__ = [
    "ChipConfigError",
    "ChipConfigOutcome",
    "ChipConfigSetup",
]

logger = logging.getLogger(__name__)

_DIR_NAME = re.compile(CHIP_ID_PATTERN)


class ChipConfigError(ChipSetupError):
    """The configuration cannot be created as asked; the message is for the user."""


@dataclass
class ChipConfigOutcome:
    """What :meth:`ChipConfigSetup.create` did."""

    status: Literal["created", "existing", "skipped"]
    path: str
    source_system_id: str | None = None
    backend: str | None = None
    preset: str | None = None
    files: list[str] = field(default_factory=list)
    message: str = ""


class ChipConfigSetup:
    """Create ``<config root>/<chip_id>/`` for a new chip through the backend's ``ChipSetupSpec``."""

    def __init__(
        self,
        config_base: Path | None = None,
        deployment_backend: Callable[[], str] = get_default_backend,
    ) -> None:
        self._config_base = config_base
        self._deployment_backend = deployment_backend

    def for_backend(self, backend: str | None) -> ChipConfigSetup:
        """This setup for ``backend``'s configuration tree and presets.

        None, "" or a whitespace-only name returns this setup unchanged, so it keeps its own
        deployment backend.

        Raises:
            ChipConfigError: ``backend`` is not a valid backend name.
        """
        stripped = "" if backend is None else backend.strip()
        if stripped == "":
            return self
        try:
            name = validate_backend_name(stripped)
        except ValueError as exc:
            raise ChipConfigError(str(exc)) from exc
        return ChipConfigSetup(config_base=self._config_base, deployment_backend=lambda: name)

    @property
    def deployment_backend(self) -> str:
        """The backend this deployment runs calibrations on (``DEFAULT_BACKEND``)."""
        return self._deployment_backend()

    @property
    def _manifest(self) -> BackendManifest:
        return get_backend_manifest(self.deployment_backend)

    @property
    def spec(self) -> ChipSetupSpec | None:
        """The deployment backend's ``ChipSetupSpec``, or ``None`` when it has none."""
        return self._manifest.chip_setup

    def _tree_root(self) -> Path | None:
        """The explicit ``config_base``, else the tree the deployment backend resolves.

        ``None`` when the backend has no tree or its tree resolves to no directory; another
        backend's tree is never used in its place.
        """
        if self._config_base is not None:
            return self._config_base
        return self._manifest.config_tree_base()

    @property
    def _base(self) -> Path:
        """The configuration tree root.

        Raises:
            ChipConfigError: The deployment backend resolves no configuration tree.
        """
        root = self._tree_root()
        if root is None:
            raise ChipConfigError(
                f"The '{self.deployment_backend}' backend resolves no configuration tree"
            )
        return root

    @property
    def uses_config_tree(self) -> bool:
        """Whether this deployment's backend sets up chips in a configuration tree."""
        return self.spec is not None

    @property
    def available(self) -> bool:
        """Whether the backend sets up chips in a configuration tree and one is mounted."""
        if not self.uses_config_tree:
            return False
        root = self._tree_root()
        return root is not None and root.is_dir()

    @property
    def controller_backends(self) -> tuple[str, ...]:
        """Controller backends a new chip of this deployment may run; empty when none."""
        spec = self.spec
        return () if spec is None else spec.controller_backends

    @property
    def default_controller_backend(self) -> str | None:
        """The controller backend a new chip runs when the request names none."""
        spec = self.spec
        return None if spec is None else spec.default_controller_backend

    def chip_dir(self, chip_id: str) -> Path:
        return self._base / chip_id

    # ------------------------------------------------------------------ sources

    def list_sources(self) -> list[ChipSetupSource]:
        """Systems in the tree a new chip can copy hardware files from, sorted by ID."""
        spec = self.spec
        if spec is None or spec.source_describer is None or not self.available:
            return []
        sources = []
        for directory in sorted(self._base.iterdir()):
            if (
                not directory.is_dir()
                or not _DIR_NAME.fullmatch(directory.name)
                or directory.name in RESERVED_CHIP_IDS
            ):
                continue
            try:
                source = spec.source_describer(directory)
            except Exception as exc:  # one broken directory must not hide the others
                logger.warning("Skipping config source %s: %s", directory.name, exc)
                continue
            if source is not None:
                sources.append(source)
        return sources

    # ------------------------------------------------------------------ presets

    def list_presets(self) -> list[ConfigPreset]:
        """Presets of this deployment's backend.

        They come from the backend's manifest and are listed even when no configuration tree
        is mounted, so a client can tell such a deployment apart and explain why a preset
        chip cannot be created yet.
        """
        backend = self.deployment_backend
        return [
            preset
            for preset in self._manifest.config_presets
            if preset.deployment_backend == backend
        ]

    def resolve_preset(self, preset_id: str) -> ConfigPreset:
        """The preset named ``preset_id``; an error when this deployment does not offer it."""
        for preset in self.list_presets():
            if preset.preset_id == preset_id:
                return preset
        for manifest in list_registered_backend_manifests().values():
            for preset in manifest.config_presets:
                if preset.preset_id == preset_id:
                    raise ChipConfigError(
                        f"The '{preset_id}' preset is available only when the deployment "
                        f"backend is '{preset.deployment_backend}'"
                    )
        raise ChipConfigError(f"Unknown configuration preset '{preset_id}'")

    # ------------------------------------------------------------------- create

    def create(
        self,
        *,
        chip_id: str,
        n_qubits: int,
        source_system_id: str | None = None,
        backend: str | None = None,
        preset: str | None = None,
    ) -> ChipConfigOutcome:
        """Write the chip directory; an existing one is left untouched.

        ``backend`` is the controller backend of the new chip, one of the deployment
        backend's ``controller_backends``.
        """
        try:
            validate_chip_id(chip_id)
        except ValueError as exc:
            raise ChipConfigError(str(exc)) from exc
        if preset is not None:
            return self._create_preset(chip_id, n_qubits, self.resolve_preset(preset))
        spec = self.spec
        if spec is None:
            return ChipConfigOutcome(
                status="skipped",
                path=chip_id,
                message=(
                    f"The '{self.deployment_backend}' backend keeps chip configuration in "
                    "the database; no files were created."
                ),
            )
        self._check_controller_backend(backend)
        if not self.available:
            return ChipConfigOutcome(
                status="skipped",
                path=chip_id,
                message=(
                    f"No {self._manifest.display_name} configuration tree is mounted; "
                    "no files were created."
                ),
            )
        if self.chip_dir(chip_id).exists():
            return self._existing(chip_id)
        source_dir = self._source_dir(source_system_id, spec)
        request = ChipSetupRequest(
            chip_id=chip_id,
            n_qubits=n_qubits,
            backend_label=self._manifest.display_name,
            controller_backend=backend,
            source_dir=source_dir,
        )
        committed = self._commit_tree(chip_id, lambda staging: spec.writer(staging, request))
        if committed is None:
            return self._existing(chip_id)
        controller_backend, files = committed
        logger.info(
            "Created configuration %s/ (controller backend=%s, wiring from %s)",
            chip_id,
            controller_backend,
            source_system_id or "none",
        )
        return ChipConfigOutcome(
            status="created",
            path=chip_id,
            source_system_id=source_system_id,
            backend=controller_backend,
            files=files,
            message=(
                f"Created {chip_id}/ in the configuration tree. "
                "Push it from the Config page to share it."
            ),
        )

    def _check_controller_backend(self, backend: str | None) -> None:
        if backend is None:
            return
        supported = self.controller_backends
        if backend not in supported:
            choices = ", ".join(supported) if supported else "none"
            raise ChipConfigError(
                f"The '{self.deployment_backend}' backend has no controller backend "
                f"'{backend}' (supported: {choices})"
            )

    def _source_dir(self, source_system_id: str | None, spec: ChipSetupSpec) -> Path | None:
        """The directory of the source system, after checking it can be one."""
        if source_system_id is None:
            return None
        if spec.source_describer is None:
            raise ChipConfigError(
                f"The '{self.deployment_backend}' backend cannot copy another system's files"
            )
        source = self.chip_dir(source_system_id)
        if (
            not _DIR_NAME.fullmatch(source_system_id)
            or source_system_id in RESERVED_CHIP_IDS
            or not source.is_dir()
        ):
            raise ChipConfigError(f"System '{source_system_id}' is not in the configuration tree")
        return source

    def _create_preset(
        self, chip_id: str, n_qubits: int, preset: ConfigPreset
    ) -> ChipConfigOutcome:
        if n_qubits != preset.n_qubits:
            raise ChipConfigError(
                f"The '{preset.preset_id}' preset describes a {preset.n_qubits}-qubit chip; "
                f"use the {preset.topology_id} topology"
            )
        spec = self.spec
        writer = None if spec is None else spec.preset_writer
        if writer is None:
            raise ChipConfigError(
                f"The '{self.deployment_backend}' backend cannot write the "
                f"'{preset.preset_id}' preset"
            )
        if not self.available:
            # A preset chip is only usable with its configuration, so never create it without.
            raise ChipConfigError(
                f"No {self._manifest.display_name} configuration tree is mounted, so the "
                f"{preset.name.lower()} configuration cannot be written. Mount the "
                "configuration tree and try again."
            )
        if self.chip_dir(chip_id).exists():
            return self._existing(chip_id, preset)
        request = ChipSetupRequest(
            chip_id=chip_id,
            n_qubits=preset.n_qubits,
            backend_label=get_backend_manifest(preset.deployment_backend).display_name,
        )
        committed = self._commit_tree(chip_id, lambda staging: writer(staging, request, preset))
        if committed is None:
            return self._existing(chip_id, preset)
        controller_backend, files = committed
        logger.info("Created configuration %s/ from preset %s", chip_id, preset.preset_id)
        return ChipConfigOutcome(
            status="created",
            path=chip_id,
            backend=controller_backend,
            preset=preset.preset_id,
            files=files,
            message=(
                f"Created {chip_id}/ from the {preset.name} preset "
                f"({preset.n_qubits} qubits, {preset.mux_count} MUXes). "
                f"Run the '{preset.workflow_template_id}' workflow template to bring it up."
            ),
        )

    @staticmethod
    def _existing(chip_id: str, preset: ConfigPreset | None = None) -> ChipConfigOutcome:
        message = f"{chip_id}/ already exists in the configuration tree and was kept as is."
        if preset is not None:
            message += f" The {preset.name.lower()} preset was not applied."
        return ChipConfigOutcome(status="existing", path=chip_id, message=message)

    def _commit_tree(
        self, chip_id: str, write: Callable[[Path], str | None]
    ) -> tuple[str | None, list[str]] | None:
        """Have ``write`` fill a staging directory and move it into place.

        Returns what ``write`` returned and the files written, relative to the tree, or
        ``None`` when another request created the directory first.
        """
        target = self.chip_dir(chip_id)
        staging = Path(tempfile.mkdtemp(prefix=f".{chip_id}.", dir=self._base))
        try:
            written_for = write(staging)
            files = [
                f"{chip_id}/{path.relative_to(staging).as_posix()}"
                for path in sorted(staging.rglob("*"))
                if path.is_file()
            ]
            staging.chmod(0o755)
            try:
                staging.rename(target)
            except OSError as exc:
                if exc.errno not in {errno.EEXIST, errno.ENOTEMPTY} or not target.is_dir():
                    raise
                shutil.rmtree(staging, ignore_errors=True)
                return None
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        self._match_owner(target)
        return written_for, files

    def remove(self, chip_id: str) -> None:
        """Delete a directory this service created (used to roll back)."""
        root = self._tree_root()
        if root is not None:
            shutil.rmtree(root / chip_id, ignore_errors=True)

    def _match_owner(self, root: Path) -> None:
        """Give the new files the tree's owner when running as root (bind mounts)."""
        if os.name != "posix" or os.geteuid() != 0:
            return
        try:
            owner = self._base.stat()
            for path in [root, *root.rglob("*")]:
                os.chown(path, owner.st_uid, owner.st_gid)
        except OSError as exc:
            logger.debug("Could not match owner for %s: %s", root, exc)
