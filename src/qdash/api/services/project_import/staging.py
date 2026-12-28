"""Short-lived private storage of uploaded calibration archives.

An upload is stored between its preview and its import, under
``<calib_data>/projects/<project_id>/import-staging/``: ``<archive_id>.zip`` holds the upload
and ``<archive_id>.meta.json`` who uploaded it and when it expires. The metadata is written
last, so an archive without it is not yet, or no longer, usable.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import uuid
from dataclasses import dataclass
from datetime import timedelta
from pathlib import PurePath
from typing import TYPE_CHECKING, BinaryIO

from pydantic import AwareDatetime, BaseModel
from pydantic import ValidationError as PydanticValidationError

from qdash.api.services.project_import import archive as archive_module
from qdash.common.config.paths import (
    IMPORT_STAGING_DIR_NAME,
    PROJECTS_DATA_DIR_NAME,
    resolve_calib_data_base,
)
from qdash.common.errors import (
    NotFoundError,
    OperationFailedError,
    PayloadTooLargeError,
    ValidationError,
)
from qdash.common.utils.datetime import now

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.api.services.project_import.archive import CalibrationArchive

logger = logging.getLogger(__name__)

STAGED_ARCHIVE_TTL = timedelta(minutes=30)
MAX_STAGED_PER_PROJECT = 20

_CHUNK = 64 * 1024
_ARCHIVE_ID_RE = re.compile(r"[0-9a-f]{32}")
_PROJECT_ID_RE = re.compile(r"[A-Za-z0-9_.-]+")
_META_SUFFIX = ".meta.json"


class StagedArchiveMetadata(BaseModel):
    """Who staged an archive, for which project, and until when."""

    project_id: str
    actor: str
    actor_user_id: str | None = None
    archive_digest: str
    filename: str = ""
    created_at: AwareDatetime
    expires_at: AwareDatetime


@dataclass(frozen=True)
class StagedArchive:
    """A validated archive in the staging directory."""

    archive_id: str
    digest: str
    archive: CalibrationArchive


class ArchiveStagingStore:
    """Stage uploads for the user and destination project they were uploaded to."""

    def __init__(self, base_dir: Path | None = None) -> None:
        self._base_dir = base_dir

    def stage(
        self,
        *,
        project_id: str,
        actor: str,
        actor_user_id: str | None,
        stream: BinaryIO,
        filename: str,
    ) -> StagedArchive:
        """Store an upload once it proves to be a valid archive.

        Past ``MAX_STAGED_PER_PROJECT``, the project's oldest staged archives are dropped, but
        only once the new one is stored: a refused upload never costs another user theirs.

        Raises:
            PayloadTooLargeError: The upload, or what it expands to, is too large.
            ValidationError: The upload is not a valid archive.
            OperationFailedError: The staging directory is reached through a symlink.
        """
        directory = self._directory(project_id)
        directory.parent.mkdir(parents=True, exist_ok=True)
        directory.mkdir(mode=0o700, exist_ok=True)
        # Check what the directory really is, now that it exists, before anything is written.
        _require_unlinked(directory)
        self._remove_expired(directory)
        archive_id = uuid.uuid4().hex
        temporary = directory / f".{archive_id}.tmp"
        try:
            digest = _copy_bounded(stream, temporary)
            archive = archive_module.read_archive(temporary)
            temporary.replace(directory / f"{archive_id}.zip")
            created_at = now()
            metadata = StagedArchiveMetadata(
                project_id=project_id,
                actor=actor,
                actor_user_id=actor_user_id,
                archive_digest=digest,
                filename=PurePath(filename).name[:255],
                created_at=created_at,
                expires_at=created_at + STAGED_ARCHIVE_TTL,
            )
            with _create_private(temporary) as file:
                file.write(metadata.model_dump_json().encode())
            temporary.replace(directory / f"{archive_id}{_META_SUFFIX}")
        except BaseException:
            temporary.unlink(missing_ok=True)
            _remove(directory, archive_id)
            raise
        self._enforce_quota(directory)
        return StagedArchive(archive_id=archive_id, digest=digest, archive=archive)

    def load(
        self, *, project_id: str, archive_id: str, actor: str, actor_user_id: str | None
    ) -> StagedArchive:
        """Read back an archive the same user staged for the same project.

        Raises:
            NotFoundError: The project has no such archive, it expired, or another user
                staged it. The cases are not told apart.
        """
        missing = NotFoundError("The uploaded archive was not found or expired; upload it again")
        if not _ARCHIVE_ID_RE.fullmatch(archive_id):
            raise missing
        directory = self._directory(project_id)
        self._remove_expired(directory)
        metadata = _read_metadata(directory / f"{archive_id}{_META_SUFFIX}")
        if (
            metadata is None
            or metadata.project_id != project_id
            or metadata.expires_at <= now()
            or not _owned_by(metadata, actor, actor_user_id)
        ):
            raise missing
        path = directory / f"{archive_id}.zip"
        try:
            with path.open("rb") as file:
                digest = hashlib.file_digest(file, "sha256").hexdigest()
            if digest != metadata.archive_digest:
                raise missing
            archive = archive_module.read_archive(path)
        except FileNotFoundError as exc:
            raise missing from exc
        return StagedArchive(archive_id=archive_id, digest=digest, archive=archive)

    def delete(self, *, project_id: str, archive_id: str) -> None:
        """Remove a staged archive; a file that cannot be removed is left to expire."""
        if not _ARCHIVE_ID_RE.fullmatch(archive_id):
            return
        try:
            _remove(self._directory(project_id), archive_id)
        except (OSError, OperationFailedError):
            logger.warning("Could not remove a staged archive of project %s", project_id)

    def _directory(self, project_id: str) -> Path:
        if not _PROJECT_ID_RE.fullmatch(project_id) or project_id in {".", ".."}:
            raise ValidationError("The project ID cannot name a staging directory")
        # The root itself may be a link; nothing below it may.
        base = (self._base_dir or resolve_calib_data_base()).resolve()
        directory = base / PROJECTS_DATA_DIR_NAME / project_id / IMPORT_STAGING_DIR_NAME
        _require_unlinked(directory)
        return directory

    @staticmethod
    def _enforce_quota(directory: Path) -> None:
        """Drop the oldest archives beyond ``MAX_STAGED_PER_PROJECT``."""
        staged = sorted(
            (metadata.created_at, path.name.removesuffix(_META_SUFFIX))
            for path in directory.glob(f"*{_META_SUFFIX}")
            if (metadata := _read_metadata(path)) is not None
        )
        for _, archive_id in staged[: max(0, len(staged) - MAX_STAGED_PER_PROJECT)]:
            _remove(directory, archive_id)

    @staticmethod
    def _remove_expired(directory: Path) -> None:
        """Drop expired archives and what interrupted uploads left behind."""
        current = now()
        for path in directory.glob(f"*{_META_SUFFIX}"):
            metadata = _read_metadata(path)
            if metadata is None or metadata.expires_at <= current:
                _remove(directory, path.name.removesuffix(_META_SUFFIX))
        # A process that stopped mid-upload leaves a file no metadata refers to.
        cutoff = (current - STAGED_ARCHIVE_TTL).timestamp()
        for pattern in (".*.tmp", "*.zip"):
            for path in directory.glob(pattern):
                if path.with_suffix(_META_SUFFIX).exists():
                    continue
                try:
                    if path.stat().st_mtime < cutoff:
                        path.unlink()
                except FileNotFoundError:
                    # Another request pruned it first.
                    continue


def _require_unlinked(directory: Path) -> None:
    """Refuse a staging directory that a symlink redirects elsewhere.

    ``resolve_served_calib_data_path`` keeps staged archives private by their resolved path, so
    files written through a link to another calibration data directory would be served to anyone.
    ``directory`` is the staging directory under an already resolved root.

    Raises:
        OperationFailedError: ``projects``, the project's directory, or the staging directory is
            a symlink.
    """
    # Three levels: projects, the project, and its staging directory. A dangling link counts.
    components = (directory, *directory.parents[:2])
    if any(path.is_symlink() for path in components) or directory.resolve() != directory:
        logger.error("Refusing import staging directory %s: it is behind a symlink", directory)
        raise OperationFailedError(
            code="import_staging_unavailable",
            message="Uploaded archives cannot be stored on this server",
        )


def _owned_by(metadata: StagedArchiveMetadata, actor: str, actor_user_id: str | None) -> bool:
    if metadata.actor_user_id is not None:
        return metadata.actor_user_id == actor_user_id
    return metadata.actor == actor


def _create_private(path: Path) -> BinaryIO:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return os.fdopen(descriptor, "wb")


def _copy_bounded(stream: BinaryIO, path: Path) -> str:
    """Copy an upload to ``path`` in chunks and return its SHA-256."""
    limit = archive_module.MAX_ARCHIVE_BYTES
    digest = hashlib.sha256()
    written = 0
    with _create_private(path) as file:
        while chunk := stream.read(_CHUNK):
            written += len(chunk)
            if written > limit:
                raise PayloadTooLargeError(f"The archive is larger than {limit // 2**20} MB")
            digest.update(chunk)
            file.write(chunk)
    return digest.hexdigest()


def _read_metadata(path: Path) -> StagedArchiveMetadata | None:
    try:
        return StagedArchiveMetadata.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, PydanticValidationError):
        return None


def _remove(directory: Path, archive_id: str) -> None:
    # Metadata first: without it the archive can no longer be loaded.
    (directory / f"{archive_id}{_META_SUFFIX}").unlink(missing_ok=True)
    (directory / f"{archive_id}.zip").unlink(missing_ok=True)
