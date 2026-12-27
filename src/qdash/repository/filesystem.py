"""Filesystem implementations of repository protocols.

This module provides concrete implementations of the CalibDataSaver protocol
using the local filesystem as the backend.
"""

from __future__ import annotations

import json
import logging
import math
import os
import secrets
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from qdash.plugin_sdk import TaskWarning
from qdash.plugin_sdk.figures import PNG_SIGNATURE, FigureArtifact, figure_role_suffix
from qdash.plugin_sdk.raw_data import RawDataArtifact, normalize_raw_data_extension

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from qdash.plugin_sdk.figures import FigureLike
    from qdash.plugin_sdk.raw_data import NetCDFArtifact

logger = logging.getLogger(__name__)

# Errors Plotly raises when Kaleido or its browser is missing or fails to render.
_IMAGE_EXPORT_ERRORS = (ValueError, ImportError, OSError, RuntimeError)

SKIP_FIGURE_PNG_EXPORT_ENV = "QDASH_SKIP_FIGURE_PNG_EXPORT"
"""Set to a truthy value to save Plotly figures as JSON only, without starting Kaleido."""

_TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})

FIGURE_SAVE_FAILED = "figure_save_failed"
"""``TaskWarning`` code for a figure that could not be saved at all."""

FIGURE_PNG_EXPORT_FAILED = "figure_png_export_failed"
"""``TaskWarning`` code for a Plotly figure saved as JSON only because PNG export failed."""

RAW_DATA_SAVE_FAILED = "raw_data_save_failed"
"""``TaskWarning`` code for raw data that could not be extracted or saved in full."""


def _json_compatible(value: Any) -> Any:
    """Convert Plotly figure data to strict JSON values without importing Plotly or NumPy.

    Array-likes become lists, NumPy scalars become Python numbers, and non-finite floats
    become ``null`` as Plotly's own encoder writes them.
    """
    if isinstance(value, Mapping):
        return {str(key): _json_compatible(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_json_compatible(item) for item in value]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if value is None or isinstance(value, str | int | bool):
        return value
    tolist = getattr(value, "tolist", None)
    if callable(tolist):
        return _json_compatible(tolist())
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        return isoformat()
    msg = f"Figure JSON value of type {type(value).__name__} is not JSON serializable"
    raise TypeError(msg)


def _discard(path: Path) -> None:
    """Remove a partial figure file; a failed removal is logged and never raised."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not remove partial figure file %s", path, exc_info=True)


def _write_plotly_json(figure: Mapping[str, Any], path: Path) -> str:
    path.write_text(json.dumps(_json_compatible(figure), allow_nan=False), encoding="utf-8")
    return str(path)


def _write_atomically(path: Path, write: Callable[[Path], object]) -> None:
    """Run ``write`` on a temporary sibling of ``path``, then move it onto ``path``.

    The temporary name keeps the final suffix so format libraries that infer the format
    from it (NumPy ``savez``, h5py, netCDF4) behave as they would on ``path``.
    """
    # A fresh name rather than mkstemp: some writers refuse to open an existing file.
    tmp_path = path.with_name(f".{path.stem}.{secrets.token_hex(8)}.tmp{path.suffix}")
    try:
        write(tmp_path)
        _require_regular_file(tmp_path, path.name)
        tmp_path.replace(path)
    except BaseException:
        _remove_quietly(tmp_path)
        raise


def _require_regular_file(path: Path, name: str) -> None:
    """Raise ``ValueError`` unless a writer left one regular file at ``path``.

    A directory store (such as Zarr) or a symlink cannot be served or zipped as one file.
    """
    if path.is_symlink() or not path.is_file():
        msg = (
            f"Raw data artifact for {name} must write a single regular file, "
            "not a directory, a symlink, or nothing"
        )
        raise ValueError(msg)


def _remove_quietly(path: Path) -> None:
    """Remove a file, symlink, or directory tree at ``path``, never raising."""
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not remove temporary raw data path %s", path, exc_info=True)


def _write_png_bytes(data: bytes, path: Path) -> str:
    path.write_bytes(data)
    return str(path)


def _write_image_bytes_atomically(data: bytes, path: Path) -> str:
    """Write an image through a temporary file in the same directory, then rename it.

    A reader never sees a partly written image, and a failed write leaves no file behind.
    """
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
        # mkstemp creates the file owner-only; the API process must be able to read it.
        tmp_path.chmod(0o644)
        tmp_path.replace(path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return str(path)


def _is_png_file(path: Path) -> bool:
    if not path.is_file():
        return False
    with path.open("rb") as file:
        return file.read(len(PNG_SIGNATURE)) == PNG_SIGNATURE


def skip_figure_png_export() -> bool:
    """Return whether ``QDASH_SKIP_FIGURE_PNG_EXPORT`` disables Plotly PNG export.

    Each Kaleido export starts a Chromium process, which many parallel Dask workers
    cannot afford in memory. The Plotly JSON is still saved, so the UI can render it.
    """
    raw = os.environ.get(SKIP_FIGURE_PNG_EXPORT_ENV, "")
    return raw.strip().lower() in _TRUTHY_ENV_VALUES


def _write_plotly_png(fig: Any, path: Path) -> tuple[str | None, str | None]:
    """Export a Plotly figure to PNG.

    Returns
    -------
    tuple[str | None, str | None]
        The PNG path, or ``None`` with the reason when no image renderer works.
        ``(None, None)`` when ``QDASH_SKIP_FIGURE_PNG_EXPORT`` disables the export:
        a deliberate skip is not a failure and raises no warning.

    """
    if skip_figure_png_export():
        return None, None
    try:
        fig.write_image(str(path))
    except _IMAGE_EXPORT_ERRORS as err:
        _discard(path)
        logger.warning(
            "Skipped PNG export of %s (%s); the figure JSON is saved. "
            "Install kaleido and a Chromium browser to render PNG files.",
            path.name,
            type(err).__name__,
        )
        return None, f"{type(err).__name__}: {err}"
    if not _is_png_file(path):
        _discard(path)
        logger.warning("Skipped PNG export of %s: the renderer wrote no PNG data", path.name)
        return None, "the renderer wrote no PNG data"
    return str(path), None


def _write_savefig_png(fig: Any, path: Path) -> str:
    """Save a Matplotlib-like figure as PNG without importing Matplotlib.

    Raises
    ------
    ValueError
        If ``savefig`` returns without writing PNG data

    """
    try:
        try:
            fig.savefig(str(path), format="png", bbox_inches="tight")
        except TypeError:
            # Objects with a simpler savefig signature than Matplotlib's
            _discard(path)
            fig.savefig(str(path), format="png")
    except Exception:
        _discard(path)
        raise
    if not _is_png_file(path):
        _discard(path)
        msg = f"savefig of {type(fig).__name__} wrote no PNG data to {path.name}"
        raise ValueError(msg)
    return str(path)


class FilesystemCalibDataSaver:
    """Filesystem implementation of CalibDataSaver.

    This class handles saving calibration artifacts (figures, raw data, JSON)
    to the local filesystem.

    Example
    -------
        >>> saver = FilesystemCalibDataSaver("/path/to/calib")
        >>> png_paths, json_paths = saver.save_figures(figures, "CheckRabi", "qubit", "0")

    """

    def __init__(self, calib_dir: str) -> None:
        """Initialize the saver with a calibration directory.

        Parameters
        ----------
        calib_dir : str
            The root calibration directory path

        """
        self.calib_dir = calib_dir

    def _resolve_conflict(self, path: Path) -> Path:
        """Resolve filename conflicts by appending a counter.

        A symlink counts as a conflict even when its target does not exist: writing to it
        would create the target, which may lie outside the calibration data tree.

        Parameters
        ----------
        path : Path
            The original path that may conflict

        Returns
        -------
        Path
            A path at which nothing exists, not even a symlink

        """
        candidate = path
        counter = 0
        while candidate.is_symlink() or candidate.exists():
            counter += 1
            candidate = path.with_name(f"{path.stem}_{counter}{path.suffix}")
        return candidate

    def _target_path(self, directory: Path, filename: str) -> Path:
        """Return a free path for ``filename``, refusing one that leaves ``directory``."""
        path = self._resolve_conflict(directory / filename)
        if path.parent.resolve() != directory.resolve():
            msg = f"File {filename!r} escapes {directory}"
            raise ValueError(msg)
        return path

    def _build_filename(
        self,
        task_name: str,
        task_type: str,
        qid: str,
        suffix: str,
        extension: str,
        index: int | None = None,
    ) -> str:
        """Build a standardized filename.

        Parameters
        ----------
        task_name : str
            The task name
        task_type : str
            The task type (qubit, coupling, global, system)
        qid : str
            The qubit ID
        suffix : str
            Optional suffix (e.g., for multiple figures)
        extension : str
            File extension (e.g., 'png', 'json', 'csv')
        index : int | None
            Optional index for multiple files

        Returns
        -------
        str
            The constructed filename

        """
        parts = [task_name]

        if task_type in ("qubit", "coupling") and qid:
            parts.append(qid)

        if suffix:
            parts.append(suffix)

        if index is not None:
            parts.append(str(index))

        return "_".join(parts) + f".{extension}"

    def _figure_path(
        self,
        fig_dir: Path,
        task_name: str,
        task_type: str,
        qid: str,
        suffix: str,
        extension: str,
        index: int,
    ) -> Path:
        filename = self._build_filename(task_name, task_type, qid, suffix, extension, index)
        return self._target_path(fig_dir, filename)

    def save_figures(
        self,
        figures: Sequence[FigureLike],
        task_name: str,
        task_type: str,
        qid: str,
        output_dir: str | None = None,
        warnings: list[TaskWarning] | None = None,
    ) -> tuple[list[str], list[str]]:
        """Save figures as image and Plotly JSON files.

        Each figure is saved by type: a Plotly figure writes JSON and, when an image
        renderer is available, PNG; a ``FigureArtifact`` writes the PNG bytes, or the
        image bytes under their format's extension (``.png``, ``.svg``, ``.webp``,
        ``.jpg``), and the Plotly JSON it carries; a Plotly JSON mapping writes JSON;
        PNG ``bytes`` write PNG; an object with ``savefig`` (Matplotlib-like) writes PNG.

        Figures are saved independently: a figure that cannot be saved (unsupported
        type, bytes that are not PNG, a serialization or ``savefig`` error, or a
        filesystem error) is skipped with a logged warning, its partial files are
        removed, and the remaining figures are still saved. Visualization never fails
        the caller.

        Parameters
        ----------
        figures : Sequence[FigureLike]
            Figures to save; see ``qdash.plugin_sdk.figures`` for the accepted types
        task_name : str
            The name of the task
        task_type : str
            The type of task (qubit, coupling, global, system)
        qid : str
            The qubit identifier (empty for global/system tasks)
        output_dir : str | None
            Optional output directory override
        warnings : list[TaskWarning] | None
            Optional sink that receives a ``TaskWarning`` for each skipped figure
            (``figure_save_failed``) and each Plotly figure saved without its PNG
            (``figure_png_export_failed``)

        Returns
        -------
        tuple[list[str], list[str]]
            Tuple of (image_paths, json_paths) for the files that were saved;
            ``image_paths`` holds PNG files and the SVG, WebP, and JPEG files of
            ``FigureArtifact`` images

        """
        if not figures:
            return [], []

        sink: list[TaskWarning] = warnings if warnings is not None else []
        fig_dir = (
            Path(output_dir)
            if output_dir is not None and output_dir != ""
            else Path(self.calib_dir) / "fig"
        )
        try:
            fig_dir.mkdir(parents=True, exist_ok=True)
        except OSError as err:
            logger.warning(
                "Skipped all %d figures of %s qid=%s: cannot create %s",
                len(figures),
                task_name,
                qid,
                fig_dir,
                exc_info=True,
            )
            sink.append(
                TaskWarning(
                    code=FIGURE_SAVE_FAILED,
                    message=f"{len(figures)} figure(s) of {task_name} were not saved: cannot create "
                    f"the figure directory ({type(err).__name__}: {err})",
                )
            )
            return [], []

        png_paths: list[str] = []
        json_paths: list[str] = []

        for i, fig in enumerate(figures):
            written: list[str] = []
            try:
                figure_png, figure_json, png_error = self._save_figure(
                    fig, i, fig_dir, task_name, task_type, qid, written
                )
            except Exception as err:
                for path in written:
                    _discard(Path(path))
                logger.warning(
                    "Skipped figure %d of %s qid=%s (%s); the other figures are saved",
                    i,
                    task_name,
                    qid,
                    type(fig).__name__,
                    exc_info=True,
                )
                sink.append(
                    TaskWarning(
                        code=FIGURE_SAVE_FAILED,
                        message=f"Figure {i} of {task_name} was not saved "
                        f"({type(err).__name__}: {err})",
                    )
                )
                continue
            png_paths.extend(figure_png)
            json_paths.extend(figure_json)
            if png_error is not None:
                sink.append(
                    TaskWarning(
                        code=FIGURE_PNG_EXPORT_FAILED,
                        message=f"Figure {i} of {task_name} was saved as Plotly JSON only; PNG "
                        f"export failed ({png_error})",
                    )
                )

        return png_paths, json_paths

    def _save_figure(
        self,
        fig: FigureLike,
        index: int,
        fig_dir: Path,
        task_name: str,
        task_type: str,
        qid: str,
        written: list[str],
    ) -> tuple[list[str], list[str], str | None]:
        """Save one figure, appending each target path to ``written`` before writing it.

        Returns
        -------
        tuple[list[str], list[str], str | None]
            The figure's image paths, its JSON paths, and why a Plotly PNG export was
            skipped, if it was

        Raises
        ------
        TypeError
            If the figure is of an unsupported type
        ValueError
            If raw ``bytes`` are not PNG data, or ``savefig`` wrote no PNG data

        """
        suffix = figure_role_suffix(fig)

        def target(extension: str) -> Path:
            # Recorded before anything is written so a partial file is removed on failure.
            path = self._figure_path(fig_dir, task_name, task_type, qid, suffix, extension, index)
            written.append(str(path))
            return path

        png_paths: list[str] = []
        json_paths: list[str] = []
        png_error: str | None = None
        if isinstance(fig, FigureArtifact):
            if fig.plotly_json is not None:
                json_paths.append(_write_plotly_json(fig.plotly_json, target("json")))
            if fig.png_bytes is not None:
                png_paths.append(_write_png_bytes(fig.png_bytes, target("png")))
            if fig.image_bytes is not None and fig.image_format is not None:
                png_paths.append(
                    _write_image_bytes_atomically(fig.image_bytes, target(fig.image_format))
                )
        elif isinstance(fig, bytes | bytearray):
            if not bytes(fig).startswith(PNG_SIGNATURE):
                msg = f"Figure {index} of {task_name} is bytes but not PNG data"
                raise ValueError(msg)
            png_paths.append(_write_png_bytes(bytes(fig), target("png")))
        elif isinstance(fig, Mapping):
            json_paths.append(_write_plotly_json(fig, target("json")))
        elif callable(getattr(fig, "write_json", None)) and callable(
            getattr(fig, "write_image", None)
        ):
            json_path = target("json")
            fig.write_json(str(json_path))
            json_paths.append(str(json_path))
            png_path, png_error = _write_plotly_png(fig, target("png"))
            if png_path is not None:
                png_paths.append(png_path)
        elif callable(getattr(fig, "savefig", None)):
            png_paths.append(_write_savefig_png(fig, target("png")))
        else:
            msg = f"Unsupported figure type for {task_name}: {type(fig).__name__}"
            raise TypeError(msg)
        return png_paths, json_paths, png_error

    def save_raw_data(
        self,
        raw_data: Sequence[RawDataArtifact | NetCDFArtifact],
        task_name: str,
        task_type: str,
        qid: str,
        output_dir: str | None = None,
        saved: list[str] | None = None,
    ) -> list[str]:
        """Save raw-data artifacts, each as one file named with its extension.

        Every file is written to a temporary sibling first and moved into place with
        ``os.replace``, so a failing writer leaves no partial file behind.

        Artifacts are saved independently: when one fails, the others are still
        written, and the first error is raised after all of them were attempted.
        Pass ``saved`` to learn which files were written even when the call raises.

        Parameters
        ----------
        raw_data : Sequence[RawDataArtifact | NetCDFArtifact]
            ``RawDataArtifact`` objects of any format, or objects with only
            ``save_netcdf`` (written as NetCDF); callers wrap plain arrays first
        task_name : str
            The name of the task
        task_type : str
            The type of task
        qid : str
            The qubit identifier
        output_dir : str | None
            Optional output directory override
        saved : list[str] | None
            Optional sink that receives each file path as soon as that file is in place

        Returns
        -------
        list[str]
            List of saved file paths

        Raises
        ------
        ValueError
            An artifact's extension is empty or could add a path component.
        Exception
            The first error raised by an artifact's writer.

        """
        if not raw_data:
            return []

        raw_data_dir = (
            Path(output_dir)
            if output_dir is not None and output_dir != ""
            else Path(self.calib_dir) / "raw_data"
        )
        raw_data_dir.mkdir(parents=True, exist_ok=True)

        paths: list[str] = []
        first_error: Exception | None = None

        for i, data in enumerate(raw_data):
            try:
                path = self._save_raw_artifact(data, i, raw_data_dir, task_name, task_type, qid)
            except Exception as err:
                logger.warning(
                    "Raw data artifact %d of %s qid=%s was not saved; the others are still saved",
                    i,
                    task_name,
                    qid,
                    exc_info=True,
                )
                if first_error is None:
                    first_error = err
                continue
            paths.append(path)
            if saved is not None:
                saved.append(path)

        if first_error is not None:
            raise first_error
        return paths

    def _save_raw_artifact(
        self,
        data: RawDataArtifact | NetCDFArtifact,
        index: int,
        raw_data_dir: Path,
        task_name: str,
        task_type: str,
        qid: str,
    ) -> str:
        """Atomically write one raw-data artifact and return its path."""
        is_artifact = isinstance(data, RawDataArtifact)
        extension = normalize_raw_data_extension(data.extension if is_artifact else "nc")
        filename = self._build_filename(task_name, task_type, qid, "raw", extension, index)
        path = self._target_path(raw_data_dir, filename)
        _write_atomically(path, data.write if is_artifact else data.save_netcdf)
        return str(path)

    def save_task_json(self, task_id: str, task_data: dict[str, Any]) -> str:
        """Save task data as JSON.

        Parameters
        ----------
        task_id : str
            The task identifier
        task_data : dict
            The task data to save

        Returns
        -------
        str
            Path to the saved JSON file

        """
        task_dir = Path(self.calib_dir) / "task"
        task_dir.mkdir(parents=True, exist_ok=True)

        json_path = task_dir / f"{task_id}.json"
        content = json.dumps(task_data, indent=2, default=str)
        # Replaces a symlink at this fixed name instead of writing through it.
        _write_atomically(json_path, lambda path: path.write_text(content, encoding="utf-8"))

        return str(json_path)
