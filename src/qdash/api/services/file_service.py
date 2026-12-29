"""Service for a git-backed file workspace: browsing, editing, pull, and push as a PR.

Two workspaces are served: the backend's config tree (``CONFIG_REPO_URL``) and the
task knowledge repository (``KNOWLEDGE_REPO_URL``). The same service drives
both; the workspace sets the directory, the repository, and what happens after
a save or a pull.
"""

from __future__ import annotations

import logging
import os
import re
import zipfile
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar
from uuid import uuid4

import yaml
from fastapi import BackgroundTasks
from fastapi.responses import FileResponse
from git import Repo
from git.exc import GitCommandError

from qdash.api.lib.backend_leases import hold_for_request
from qdash.api.lib.backend_manifest import (
    get_backend_manifest,
    list_registered_backend_manifests,
)
from qdash.api.lib.confined_tree import ConfinedTree
from qdash.api.lib.errors import (
    AppError,
    NotFoundError,
    OperationFailedError,
    PayloadTooLargeError,
    ValidationError,
)
from qdash.api.lib.file_utils import validate_relative_path
from qdash.api.schemas.file import (
    FileContentResponse,
    FileTreeNode,
    GitPullResponse,
    GitPushResponse,
    GitStatusResponse,
    SaveFileResponse,
    ValidateFileResponse,
)
from qdash.common.config.path_resolver import (
    PathOutsideCalibData,
    resolve_runtime_base_path,
    resolve_served_calib_data_path,
)
from qdash.common.config.paths import CONFIG_DIR
from qdash.common.config.plugins import get_default_backend
from qdash.common.infrastructure.config_github import (
    NO_CHANGES,
    NO_FILES,
    commit_staged_as_bot,
    commit_text,
    configured_branch,
    fetch_branch,
    git_credential_env,
    push_to_remote,
    redact_credentials,
    reset_to_remote,
    validated_repo_url,
)
from qdash.common.plugins import validate_backend_name
from qdash.common.utils.datetime import now_iso
from qdash.repository.backend_apply_lease import LeaseHolder, chip_claims, repository_claim

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from contextlib import AbstractContextManager

    from qdash.repository.backend_apply_lease import ResourceClaim

logger = logging.getLogger(__name__)

# Served for a database-only backend when QUBEX_CONFIG_PATH (or the legacy CONFIG_PATH) names
# no directory and no installed backend resolves a tree. It normally does not exist, so the
# Config page reports the workspace missing instead of exposing QDash's own config/.
_UNCONFIGURED_CONFIG_TREE = CONFIG_DIR / "backend-config"

CONFIG_TREE_ENVS = ("QUBEX_CONFIG_PATH", "CONFIG_PATH")
"""The variables naming the configuration tree, in precedence order; ``CONFIG_PATH`` is legacy."""


def _default_config_tree() -> Path:
    """The config workspace: the default backend's configuration tree.

    A database-only backend has no tree, so the workspace serves the directory
    ``QUBEX_CONFIG_PATH`` (else the legacy ``CONFIG_PATH``) names, else the tree another
    installed backend resolves (the same mount of the workspace plugins), instead of exposing
    QDash's own ``config/``.
    """
    base = get_backend_manifest(get_default_backend()).config_tree_base()
    if base is not None:
        return base
    configured = resolve_runtime_base_path(
        env_name=CONFIG_TREE_ENVS, container_path=_UNCONFIGURED_CONFIG_TREE
    )
    if configured.exists():
        return configured
    for manifest in list_registered_backend_manifests().values():
        tree = manifest.config_tree_base()
        if tree is not None:
            return tree
    return _UNCONFIGURED_CONFIG_TREE


def _config_tree_for_backend(backend: str | None = None) -> Path:
    """The configuration tree of ``backend``; None, "" or whitespace means the config workspace.

    A named database-only backend gets no other backend's tree: it is served the
    unconfigured tree, which the Config page reports as missing.

    Raises:
        ValidationError: ``backend`` is not a valid backend name.
    """
    name = "" if backend is None else backend.strip()
    if name == "":
        return _default_config_tree()
    try:
        validate_backend_name(name)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    base = get_backend_manifest(name).config_tree_base()
    return base if base is not None else _UNCONFIGURED_CONFIG_TREE


# Codes of unexpected workspace file failures; the handler logs the cause under an error ID.
FILE_READ_FAILED = "file_read_failed"
FILE_SAVE_FAILED = "file_save_failed"
FILE_ZIP_FAILED = "file_zip_failed"
FILE_VALIDATION_FAILED = "file_validation_failed"
WORKSPACE_HOOK_FAILED = "workspace_hook_failed"
GIT_CONFIG_INVALID = "git_config_invalid"
GIT_STATUS_FAILED = "git_status_failed"
GIT_PULL_FAILED = "git_pull_failed"
GIT_PUSH_FAILED = "git_push_failed"
GIT_PR_CREATE_FAILED = "git_pr_create_failed"


class FileService:
    """Service for config file browsing, editing, and Git operations."""

    def __init__(
        self,
        config_base_path: Path | None = None,
        *,
        label: str = "config",
        repo_url_env: str = "CONFIG_REPO_URL",
        after_save: Callable[[], None] | None = None,
        after_pull: Callable[[], None] | None = None,
        push_exclude: tuple[str, ...] = (),
        branch: str | None = None,
        backend: str | None = None,
        lease_checkout: bool = False,
    ) -> None:
        """Initialize the service.

        Parameters
        ----------
        config_base_path : Path | None
            Base path of the workspace. Defaults to the default backend's
            configuration tree; see :func:`_default_config_tree`.
        label : str
            Workspace name used in branch names, PR text, and messages.
        repo_url_env : str
            Environment variable holding the workspace's GitHub repository URL.
        after_save : Callable[[], None] | None
            Hook run after a file is saved (the knowledge workspace regenerates its JSON).
        after_pull : Callable[[], None] | None
            Hook run after a pull succeeds.
        push_exclude : tuple[str, ...]
            Workspace-relative paths left out of pushes (generated files CI rebuilds).
        branch : str | None
            Remote branch to pull from and open pull requests against. Defaults to
            ``github.branch`` in ``config/app/workflow.yaml``, else ``main``.
        backend : str | None
            Backend whose configuration tree is the workspace when ``config_base_path`` is
            not given; see :func:`_config_tree_for_backend`.
        lease_checkout : bool
            Whether the workspace is the configuration checkout that calibration runs, manual
            edits, and agent applies use too. A save then shares it and leases the chip whose
            directory it writes to; a pull leases the whole checkout.

        Raises
        ------
        ValidationError
            ``backend`` is not a valid backend name.

        """
        self._base_path = config_base_path or _config_tree_for_backend(backend)
        self._label = label
        self._repo_url_env = repo_url_env
        self._after_save = after_save
        self._after_pull = after_pull
        self._push_exclude = set(push_exclude)
        self._branch = branch
        self._lease_checkout = lease_checkout

    @property
    def label(self) -> str:
        """Workspace name."""
        return self._label

    def _git_env(self) -> dict[str, str]:
        """Environment for git commands on this workspace.

        The directory is a bind mount owned by the host user while the API runs
        as root, which git refuses as "dubious ownership"; mark it safe for this
        process only instead of writing a global git config. GitHub credentials
        go through a one-shot credential helper so the token never lands in the
        remote URL (which ``.git/config`` would keep in plain text on the mount).
        """
        return git_credential_env(self._base_path)

    def _remote_branch(self) -> str:
        """The remote branch of this workspace, or raise a 500 if the setting is invalid."""
        if self._branch is not None:
            return self._branch
        try:
            return configured_branch()
        except ValueError as e:
            raise OperationFailedError(
                code=GIT_CONFIG_INVALID,
                message=f"The {self._label} Git repository is not configured",
            ) from e

    def _github_settings(self) -> tuple[str, str]:
        """Return the GitHub token and repository URL, or raise a 500 if one is unset."""
        github_user = os.getenv("GITHUB_USER", "")
        github_token = os.getenv("GITHUB_TOKEN", "")
        repo_url = os.getenv(self._repo_url_env, "")
        if not (github_user and github_token and repo_url):
            # The cause names the variables in the server log only.
            raise OperationFailedError(
                code=GIT_CONFIG_INVALID,
                message=f"The {self._label} Git repository is not configured",
            ) from RuntimeError(
                "Missing required environment variables:"
                f" GITHUB_USER, GITHUB_TOKEN, {self._repo_url_env}"
            )
        try:
            # The credential helper must never send the token over plain HTTP.
            safe_url = validated_repo_url(repo_url, name=self._repo_url_env)
        except ValueError as e:
            raise OperationFailedError(
                code=GIT_CONFIG_INVALID,
                message=f"The {self._label} Git repository is not configured",
            ) from e
        return github_token, safe_url

    def _github_repository(self, repo_url: str) -> tuple[str, str]:
        """Return the ``(owner, name)`` of a GitHub repository URL, or raise a 500."""
        match = re.match(r"https://[^/]+/([^/]+)/([^/]+?)(?:\.git)?$", repo_url)
        if not match:
            raise OperationFailedError(
                code=GIT_CONFIG_INVALID,
                message=f"The {self._label} Git repository is not configured",
            ) from ValueError(f"Invalid {self._repo_url_env} format")
        owner, name = match.group(1, 2)
        return str(owner), str(name)

    def _git_command_failed(
        self,
        exc: GitCommandError,
        error: OperationFailedError,
        *,
        action: str,
        repo_url: str,
        token: str,
    ) -> OperationFailedError:
        """Log a Git failure with credentials removed, under the ID of ``error``.

        No traceback is logged and the caller drops the cause: the command, its output, and
        the remote URL can all carry the token.
        """
        logger.error(
            "Git %s failed for %s (error_id=%s, code=%s): %s",
            action,
            redact_credentials(repo_url, token),
            error.error_id,
            error.code,
            redact_credentials(str(exc.stderr), token),
            extra={"error_id": error.error_id, "error_code": error.code},
        )
        return error

    def _open_repo(self) -> Repo:
        """Open the workspace repository with :meth:`_git_env` applied."""
        repo = Repo(self._base_path)
        repo.git.update_environment(**self._git_env())
        return repo

    def _match_owner(self, file_path: Path) -> None:
        """Give a file the owner of its directory when running as root.

        Files the API writes into a bind mount would otherwise be root-owned on
        the host and break the host-side pull.
        """
        if os.name != "posix" or os.geteuid() != 0:
            return
        try:
            parent = file_path.parent.stat()
            os.chown(file_path, parent.st_uid, parent.st_gid)
        except OSError as exc:
            logger.debug("Could not match owner for %s: %s", file_path, exc)

    def _run_hook(self, hook: Callable[[], None] | None, stage: str) -> None:
        """Run a workspace hook; a failing hook fails the request, the file change stays."""
        if hook is None:
            return
        try:
            hook()
        except Exception as e:
            raise OperationFailedError(
                code=WORKSPACE_HOOK_FAILED,
                message=f"{self._label.capitalize()} {stage} done, but applying it failed",
            ) from e

    def _workspace_files(self) -> Iterator[Path]:
        """Files to push, relative to the workspace, without git internals and excluded paths."""
        for item in sorted(self._base_path.rglob("*")):
            if ".git" in item.parts or not item.is_file():
                continue
            rel_path = item.relative_to(self._base_path)
            if rel_path.as_posix() in self._push_exclude:
                continue
            yield rel_path

    def download_file(self, path: str) -> FileResponse:
        """Download a raw data file from the calibration data tree.

        Parameters
        ----------
        path : str
            File path as a task result lists it: relative to the calibration data root, or
            absolute inside it.

        Returns
        -------
        FileResponse
            The file as a downloadable response.

        """
        try:
            resolved_path = resolve_served_calib_data_path(path)
        except PathOutsideCalibData:
            raise NotFoundError(f"File not found: {path}") from None
        if not resolved_path.is_file():
            raise NotFoundError(f"File not found: {path}")

        return FileResponse(path=resolved_path)

    def download_zip_file(self, path: str) -> FileResponse:
        """Download a file or directory as a ZIP archive.

        Parameters
        ----------
        path : str
            Absolute path to the file or directory.

        Returns
        -------
        FileResponse
            ZIP archive as a downloadable response.

        """
        import shutil
        import stat
        import tempfile

        base_path = self._base_path.resolve()
        source_path = self._resolve_download_path(path)
        source_parts = source_path.relative_to(base_path).parts
        try:
            tree = ConfinedTree(base_path)
        except OSError:
            raise NotFoundError(f"Path not found: {path}") from None

        with tree:
            # The resolved path is opened again below without following links, so a
            # component swapped for a link after resolution is refused here.
            try:
                source_mode = tree.lstat(source_parts).st_mode
            except OSError:
                source_mode = 0
            if not (stat.S_ISDIR(source_mode) or stat.S_ISREG(source_mode)):
                raise NotFoundError(f"Path not found: {path}")

            temp_dir = tempfile.mkdtemp()
            temp_dir_path = Path(temp_dir)
            timestamp = datetime.now(tz=UTC).strftime("%Y%m%d_%H%M%S")
            zip_filename = f"{source_path.name}_{timestamp}.zip"

            try:
                actual_zip_path = temp_dir_path / zip_filename
                self._write_zip(
                    actual_zip_path,
                    tree,
                    source_parts,
                    source_name=source_path.name,
                    is_dir=stat.S_ISDIR(source_mode),
                )
                logger.info("Created zip file: %s", actual_zip_path)

                def cleanup_temp_dir() -> None:
                    shutil.rmtree(temp_dir, ignore_errors=True)
                    logger.info("Cleaned up temp directory: %s", temp_dir)

                background_tasks = BackgroundTasks()
                background_tasks.add_task(cleanup_temp_dir)
                return FileResponse(
                    path=str(actual_zip_path),
                    filename=zip_filename,
                    media_type="application/zip",
                    background=background_tasks,
                )

            except Exception as e:
                shutil.rmtree(temp_dir, ignore_errors=True)
                raise OperationFailedError(
                    code=FILE_ZIP_FAILED, message="Failed to create the ZIP archive"
                ) from e

    def _write_zip(
        self,
        zip_path: Path,
        tree: ConfinedTree,
        source_parts: tuple[str, ...],
        *,
        source_name: str,
        is_dir: bool,
    ) -> None:
        """Archive a confined directory or file into ``zip_path``."""
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            if is_dir:
                self._archive_directory(zf, tree, source_parts)
            else:
                fd = tree.open_file(source_parts)
                try:
                    self._archive_file(zf, fd, source_name)
                finally:
                    os.close(fd)
        if not zip_path.is_file():
            raise OSError(f"Failed to create zip file at {zip_path}")

    def _archive_directory(
        self, zf: zipfile.ZipFile, tree: ConfinedTree, start: tuple[str, ...]
    ) -> None:
        """Archive the directory ``start`` of ``tree`` with paths relative to it.

        ``ConfinedTree`` walks without following directory links and reads every
        file from a descriptor opened without following links, so neither a link
        nor a directory swapped for a link during the walk can add content from
        outside the config tree. A file link is archived only when its target is a
        regular file inside the config tree; other links, link loops, and special
        files are skipped and logged.
        """
        for entry in tree.walk(start):
            arcname = "/".join(entry.parts)
            if entry.fd is None:
                info = zipfile.ZipInfo(f"{arcname}/", date_time=self._zip_date_time(entry.stat))
                info.external_attr = ((entry.stat.st_mode & 0xFFFF) << 16) | 0x10
                # ZipFile.mkdir() leaves these unset for a caller-built ZipInfo.
                info.file_size = info.compress_size = info.CRC = 0
                zf.mkdir(info)
            else:
                self._archive_file(zf, entry.fd, arcname)

    @classmethod
    def _archive_file(cls, zf: zipfile.ZipFile, fd: int, arcname: str) -> None:
        """Add the regular file open as ``fd``; the caller keeps ownership of ``fd``."""
        import shutil
        import stat

        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode):
            raise OSError(f"Not a regular file: {arcname}")
        info = zipfile.ZipInfo(arcname, date_time=cls._zip_date_time(file_stat))
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = (file_stat.st_mode & 0xFFFF) << 16
        info.file_size = file_stat.st_size
        with open(fd, "rb", closefd=False) as source, zf.open(info, "w") as target:
            shutil.copyfileobj(source, target)

    @staticmethod
    def _zip_date_time(file_stat: os.stat_result) -> tuple[int, int, int, int, int, int]:
        """Return the ZIP timestamp of ``file_stat``, clamped as ZipInfo.from_file does."""
        import time

        year, month, day, hour, minute, second = time.localtime(file_stat.st_mtime)[:6]
        if year < 1980:
            return (1980, 1, 1, 0, 0, 0)
        return (year, month, day, hour, minute, second)

    def _resolve_download_path(self, path: str) -> Path:
        """Resolve a download path inside the workspace root."""
        base_path = self._base_path.resolve()
        requested_path = Path(path).expanduser()

        try:
            if not requested_path.is_absolute():
                return validate_relative_path(path, base_path)
            resolved_path = requested_path.resolve()
        except RuntimeError:
            # Path.resolve() raises RuntimeError for a link loop on Python < 3.13.
            raise NotFoundError(f"Path not found: {path}") from None

        if resolved_path == base_path.parent:
            return base_path

        if not resolved_path.is_relative_to(base_path):
            raise ValidationError("Path outside config directory")

        return resolved_path

    def get_file_tree(self) -> list[FileTreeNode]:
        """Get file tree structure for entire config directory.

        Returns
        -------
        list[FileTreeNode]
            File tree structure.

        """
        if not self._base_path.exists():
            raise NotFoundError(f"Config directory not found: {self._base_path}")

        return self._build_file_tree(self._base_path, self._base_path)

    def get_file_content(self, path: str) -> FileContentResponse:
        """Get file content for editing.

        Parameters
        ----------
        path : str
            Relative path from config base path.

        Returns
        -------
        FileContentResponse
            File content and metadata.

        """
        file_path = validate_relative_path(path, self._base_path)

        if not file_path.exists():
            raise NotFoundError(f"File not found: {path}")

        if not file_path.is_file():
            raise ValidationError(f"Not a file: {path}")

        try:
            content = file_path.read_text(encoding="utf-8")
            base_content = content
            is_saved_change = False
            git_dir = self._base_path / ".git"
            if git_dir.exists():
                repo = self._open_repo()
                if repo.head.is_valid():
                    try:
                        blob = repo.head.commit.tree / Path(path).as_posix()
                        base_content = blob.data_stream.read().decode("utf-8")
                    except KeyError:
                        # An untracked text file has no content in HEAD.
                        base_content = ""
                else:
                    base_content = ""
                is_saved_change = content != base_content

            return FileContentResponse(
                content=content,
                base_content=base_content,
                is_saved_change=is_saved_change,
                path=path,
                name=file_path.name,
                size=file_path.stat().st_size,
                modified=datetime.fromtimestamp(file_path.stat().st_mtime, tz=UTC).isoformat(),
            )
        except UnicodeDecodeError:
            raise ValidationError("File is not a text file") from None
        except Exception as e:
            raise OperationFailedError(
                code=FILE_READ_FAILED, message="Failed to read the file"
            ) from e

    # Raster formats only: an SVG can carry script when opened directly.
    IMAGE_MEDIA_TYPES: ClassVar[dict[str, str]] = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
    }
    MAX_IMAGE_BYTES: ClassVar[int] = 10 * 1024 * 1024

    def get_image(self, path: str) -> FileResponse:
        """Return an image inside the workspace, as Markdown previews reference them.

        Parameters
        ----------
        path : str
            Relative path from the workspace base path.

        Returns
        -------
        FileResponse
            The image with its media type.

        """
        file_path = validate_relative_path(path, self._base_path)
        media_type = self.IMAGE_MEDIA_TYPES.get(file_path.suffix.lower())
        if media_type is None:
            raise ValidationError(f"Not an image: {path}")
        if not file_path.is_file():
            raise NotFoundError(f"File not found: {path}")
        if file_path.stat().st_size > self.MAX_IMAGE_BYTES:
            raise PayloadTooLargeError(f"Image is too large: {path}")
        return FileResponse(file_path, media_type=media_type)

    def save_file_content(self, path: str, content: str) -> SaveFileResponse:
        """Save file content.

        Parameters
        ----------
        path : str
            Relative path from config base path.
        content : str
            File content to save.

        Returns
        -------
        SaveFileResponse
            Success message.

        """
        file_path = validate_relative_path(path, self._base_path)

        try:
            with self._leased(self._save_claims(file_path), f"the save of {path}"):
                file_path.parent.mkdir(parents=True, exist_ok=True)
                file_path.write_text(content, encoding="utf-8")
                self._match_owner(file_path)
            logger.info("File saved successfully: %s", file_path)
        except (OSError, UnicodeError) as e:
            raise OperationFailedError(
                code=FILE_SAVE_FAILED, message="Failed to save the file"
            ) from e
        self._run_hook(self._after_save, "save")
        return SaveFileResponse(message="File saved successfully", path=path)

    def _save_claims(self, file_path: Path) -> tuple[ResourceClaim, ...]:
        """The checkout, shared, and the chip whose ``<chip_id>/`` directory holds the file."""
        parts = file_path.resolve().relative_to(self._base_path.resolve()).parts
        if len(parts) > 1:
            return chip_claims(parts[0], repository="shared")
        return repository_claim("shared")

    def _leased(
        self, claims: tuple[ResourceClaim, ...], description: str
    ) -> AbstractContextManager[object]:
        """Hold ``claims`` when the workspace is the configuration checkout.

        Raises ``ConflictError`` when another transaction does not finish in time.
        """
        if not self._lease_checkout:
            return nullcontext()
        return hold_for_request(claims, LeaseHolder(f"config-page:{uuid4().hex}", description))

    def validate_file_content(self, content: str, file_type: str) -> ValidateFileResponse:
        """Validate YAML or JSON content.

        Parameters
        ----------
        content : str
            File content to validate.
        file_type : str
            File type ("yaml", "yml", or "json").

        Returns
        -------
        ValidateFileResponse
            Validation result.

        """
        import json

        kind = file_type.lower()
        if kind not in ("yaml", "yml", "json"):
            raise ValidationError("Unsupported file type. Use 'yaml' or 'json'")
        try:
            if kind == "json":
                json.loads(content)
            else:
                yaml.safe_load(content)
        except yaml.YAMLError as e:
            return ValidateFileResponse(valid=False, message=f"Invalid YAML: {e!s}", error=str(e))
        except json.JSONDecodeError as e:
            return ValidateFileResponse(valid=False, message=f"Invalid JSON: {e!s}", error=str(e))
        except Exception as e:
            raise OperationFailedError(
                code=FILE_VALIDATION_FAILED, message="Failed to validate the file content"
            ) from e
        return ValidateFileResponse(
            valid=True, message="Valid JSON" if kind == "json" else "Valid YAML"
        )

    def get_git_status(self) -> GitStatusResponse:
        """Get Git status of config directory.

        Returns
        -------
        GitStatusResponse
            Git status information.

        """
        if not self._base_path.exists():
            raise NotFoundError(
                f"{self._label.capitalize()} directory not found: {self._base_path}"
            )
        try:
            git_dir = self._base_path / ".git"
            if not git_dir.exists():
                return GitStatusResponse(
                    is_git_repo=False,
                    message=f"{self._label.capitalize()} directory is not a Git repository",
                )

            repo = self._open_repo()

            current_branch = repo.active_branch.name
            current_commit = repo.head.commit.hexsha[:8]
            commit_message = repo.head.commit.message.strip()
            is_dirty = repo.is_dirty(untracked_files=True)
            untracked_files = repo.untracked_files
            changed_files = [
                item.a_path for item in repo.index.diff(None) if item.a_path is not None
            ]

            has_remote_updates = False
            # Private repositories need the credentials; without them the
            # fetch would fail on every status poll.
            if os.getenv("GITHUB_TOKEN", ""):
                try:
                    branch = self._remote_branch()
                    validated_repo_url(repo.remotes.origin.url, name="origin")
                    fetch_branch(repo, branch)
                    local_sha = repo.head.commit.hexsha
                    remote_sha = repo.remotes.origin.refs[branch].commit.hexsha
                    has_remote_updates = local_sha != remote_sha
                except Exception:
                    logger.debug("Failed to fetch remote for update check")
        except Exception as e:
            raise OperationFailedError(
                code=GIT_STATUS_FAILED, message="Failed to get the Git status"
            ) from e
        return GitStatusResponse(
            is_git_repo=True,
            branch=current_branch,
            commit=current_commit,
            commit_message=commit_message,
            is_dirty=is_dirty,
            changed_files=changed_files,
            untracked_files=untracked_files,
            has_remote_updates=has_remote_updates,
        )

    def git_pull_config(self) -> GitPullResponse:
        """Pull latest config from Git repository.

        Returns
        -------
        GitPullResponse
            Pull operation result.

        """
        github_token, repo_url = self._github_settings()
        branch = self._remote_branch()

        with self._leased(repository_claim("exclusive"), "a pull from the Config page"):
            return self._pull(github_token, repo_url, branch)

    def _pull(self, github_token: str, repo_url: str, branch: str) -> GitPullResponse:
        """Replace the workspace with the remote branch."""
        import shutil

        try:
            if (self._base_path / ".git").exists():
                logger.info("Fetching latest changes from origin/%s", branch)
                repo = self._open_repo()
                repo.remotes.origin.set_url(repo_url)
                reset_to_remote(repo, branch)
                repo.git.clean("-fd")
            else:
                logger.info("Cloning branch %s to the %s directory", branch, self._label)
                if self._base_path.exists():
                    shutil.rmtree(self._base_path)
                self._base_path.parent.mkdir(parents=True, exist_ok=True)
                repo = Repo.clone_from(
                    repo_url, str(self._base_path), branch=branch, depth=1, env=self._git_env()
                )

            current = repo.head.commit
            commit_sha = current.hexsha[:8]
            commit_msg = commit_text(current.message)

            logger.info("Updated to commit: %s - %s", commit_sha, commit_msg)
            logger.info("%s files updated in: %s", self._label.capitalize(), self._base_path)
            self._run_hook(self._after_pull, "pull")

            return GitPullResponse(
                success=True,
                commit=commit_sha,
                commit_message=commit_msg,
                message=f"{self._label.capitalize()} files updated successfully",
            )

        except GitCommandError as e:
            # Drop the raw GitCommandError: its message can carry the credentialed URL.
            raise self._git_command_failed(
                e,
                OperationFailedError(
                    code=GIT_PULL_FAILED, message=f"Failed to pull the {self._label} repository"
                ),
                action="pull",
                repo_url=repo_url,
                token=github_token,
            ) from None
        except AppError:
            raise
        except Exception as e:
            raise OperationFailedError(
                code=GIT_PULL_FAILED, message=f"Failed to pull the {self._label} repository"
            ) from e

    def git_push_config(self, commit_message: str) -> GitPushResponse:
        """Push config changes to Git repository.

        Parameters
        ----------
        commit_message : str
            Commit message for the push.

        Returns
        -------
        GitPushResponse
            Push operation result.

        """
        import shutil
        import tempfile

        import httpx

        github_token, repo_url = self._github_settings()
        owner, repo_name = self._github_repository(repo_url)
        base_branch = self._remote_branch()

        try:
            temp_dir = tempfile.mkdtemp()
            temp_dir_path = Path(temp_dir)

            try:
                logger.info("Cloning repository to temporary directory")
                repo = Repo.clone_from(
                    repo_url, temp_dir, branch=base_branch, depth=1, env=self._git_env()
                )

                stamp = datetime.now(tz=UTC).strftime("%Y%m%d-%H%M%S")
                branch_name = f"{self._label}-update/{stamp}"
                repo.git.checkout("-b", branch_name)

                added_files = []
                for rel_path in self._workspace_files():
                    destination = temp_dir_path / rel_path
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(self._base_path / rel_path, destination)
                    added_files.append(str(rel_path))

                if not added_files:
                    logger.info(NO_FILES)
                    return GitPushResponse(success=True, message=NO_FILES, commit=None)

                repo.index.add(added_files)

                now_jst = now_iso()
                commit_msg = commit_staged_as_bot(repo, commit_message, timestamp=now_jst)
                if commit_msg is None:
                    logger.info(NO_CHANGES)
                    return GitPushResponse(success=True, message=NO_CHANGES, commit=None)

                logger.info("Pushing branch %s to remote", branch_name)
                push_to_remote(repo, f"{branch_name}:{branch_name}")

                commit_sha = repo.head.commit.hexsha[:8]

                logger.info("Creating pull request")
                pr_response = httpx.post(
                    f"https://api.github.com/repos/{owner}/{repo_name}/pulls",
                    headers={
                        "Authorization": f"token {github_token}",
                        "Accept": "application/vnd.github.v3+json",
                    },
                    json={
                        "title": commit_message,
                        "head": branch_name,
                        "base": base_branch,
                        "body": (
                            f"{self._label.capitalize()} update from QDash UI\n\n"
                            f"- Commit: `{commit_sha}`\n"
                            f"- Timestamp: {now_jst}\n"
                        ),
                    },
                    timeout=30,
                )
                pr_response.raise_for_status()
                pr_data = pr_response.json()

                logger.info("Pull request created: %s", pr_data["html_url"])

                return GitPushResponse(
                    success=True,
                    commit=commit_sha,
                    commit_message=commit_msg,
                    message="Pull request created successfully",
                    pr_url=pr_data["html_url"],
                    pr_number=pr_data["number"],
                    branch=branch_name,
                )

            finally:
                if temp_dir_path.exists():
                    shutil.rmtree(temp_dir)

        except GitCommandError as e:
            # Drop the raw GitCommandError: its message can carry the credentialed URL.
            raise self._git_command_failed(
                e,
                OperationFailedError(
                    code=GIT_PUSH_FAILED, message=f"Failed to push the {self._label} changes"
                ),
                action="push",
                repo_url=repo_url,
                token=github_token,
            ) from None
        except httpx.HTTPStatusError as e:
            error = OperationFailedError(
                code=GIT_PR_CREATE_FAILED, message="Failed to create the pull request"
            )
            # The traceback omits the GitHub response body, which names the refusal reason.
            logger.warning(
                "GitHub refused the pull request (error_id=%s): %s %s",
                error.error_id,
                e.response.status_code,
                e.response.text,
            )
            raise error from e
        except AppError:
            raise
        except Exception as e:
            raise OperationFailedError(
                code=GIT_PUSH_FAILED, message=f"Failed to push the {self._label} changes"
            ) from e

    # --- Private helpers ---

    def _build_file_tree(self, directory: Path, base_path: Path) -> list[FileTreeNode]:
        """Build file tree structure recursively."""
        nodes = []

        try:
            items = sorted(directory.iterdir(), key=lambda x: (not x.is_dir(), x.name))

            for item in items:
                if item.name.startswith(".") or item.name == "__pycache__":
                    continue

                relative_path = str(item.relative_to(base_path))

                if item.is_dir():
                    children = self._build_file_tree(item, base_path)
                    nodes.append(
                        FileTreeNode(
                            name=item.name,
                            path=relative_path,
                            type="directory",
                            children=children or None,
                        )
                    )
                else:
                    nodes.append(
                        FileTreeNode(
                            name=item.name,
                            path=relative_path,
                            type="file",
                            children=None,
                        )
                    )

        except PermissionError:
            logger.warning("Permission denied accessing directory: %s", directory)

        return nodes
