"""Build lightweight table previews for calibration artifacts."""

from __future__ import annotations

import json
import math
import mimetypes
import threading
from typing import TYPE_CHECKING, Any

import numpy as np
from netCDF4 import Dataset

from qdash.api.schemas.execution import ArtifactMetadataResponse, ArtifactPreviewResponse

if TYPE_CHECKING:
    from pathlib import Path

    from netCDF4 import Variable

_PREVIEW_ROW_LIMIT = 50
# The NetCDF C library is not thread-safe, and netCDF4 releases the GIL while calling it. FastAPI
# runs the preview route in a thread pool, where two open files can crash the API process.
_NETCDF_LOCK = threading.Lock()
_PREVIEWABLE_EXTENSIONS = frozenset({"nc"})


def artifact_media_type(path: Path) -> str:
    """Return the media type to serve ``path`` with; unknown formats are binary.

    Raw data may be in any format a plugin chose, and Starlette would label an unknown
    extension (``.h5``, ``.npz``, ``.parquet``) as ``text/plain``.
    """
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def describe_artifact(path: Path) -> ArtifactMetadataResponse:
    """Return the file metadata of an artifact without reading its contents."""
    extension = path.suffix.removeprefix(".").lower()
    return ArtifactMetadataResponse(
        filename=path.name,
        extension=extension,
        media_type=artifact_media_type(path),
        size_bytes=path.stat().st_size,
        previewable=extension in _PREVIEWABLE_EXTENSIONS,
    )


def _json_metadata(dataset: Dataset) -> dict[str, Any]:
    if "payload_json" not in dataset.ncattrs():
        return {}
    try:
        payload = json.loads(str(dataset.getncattr("payload_json")))
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _json_scalar(value: Any) -> int | float | str | bool | None:
    if value is np.ma.masked:
        return "nan"
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, (int, float, str, bool)) or value is None:
        return value
    return str(value)


def _optional_string(value: Any) -> str | None:
    """Normalize optional NetCDF metadata to the API schema type."""
    return None if value is None else str(value)


def _prefix_slabs(shape: tuple[int, ...], count: int) -> list[tuple[int | slice, ...]]:
    """Cover the first ``count`` values of ``shape``, in C order, with contiguous blocks.

    Each block spans one dimension below fixed leading indices and reads the trailing
    dimensions in full, so there is at most one per dimension and none reads a value past
    ``count``.
    """
    if count == 0:
        return []
    if not shape:
        return [()]
    slabs: list[tuple[int | slice, ...]] = []
    leading: list[int] = []
    remaining = count
    for dimension in range(len(shape)):
        trailing = shape[dimension + 1 :]
        stop, remaining = divmod(remaining, math.prod(trailing))
        if stop:
            slabs.append((*leading, slice(0, stop), *(slice(None) for _ in trailing)))
        if not remaining:
            break
        leading.append(stop)
    return slabs


def _read_prefix(variable: Variable[Any], count: int) -> np.ndarray:
    """Read the first ``count`` values of ``variable``, in C order, as a flat array.

    Missing numbers stay masked.
    """
    shape = tuple(int(size) for size in variable.shape)
    if variable.dtype == "S1":
        # Otherwise netCDF4 joins the characters of a block into strings when `_Encoding` is set.
        variable.set_auto_chartostring(False)
    blocks = [np.asanyarray(variable[slab]) for slab in _prefix_slabs(shape, count)]
    if not blocks:
        return np.empty(0)
    if not shape and blocks[0].ndim:
        # A scalar of a variable-length type is one value, whatever its length.
        value = np.empty(1, dtype=object)
        value[0] = blocks[0]
        return value
    blocks = [block.reshape(-1) for block in blocks]
    # netCDF4 masks numbers and characters, but not the pairs that store complex values.
    if not any(np.ma.is_masked(block) for block in blocks):
        return np.concatenate([np.ma.getdata(block) for block in blocks])
    values = np.ma.concatenate(blocks)
    return values if np.issubdtype(values.dtype, np.number) else np.ma.getdata(values)


def _axis_columns(
    dataset: Dataset, shape: tuple[int, ...], count: int
) -> list[tuple[str, np.ndarray]]:
    """Name the coordinate of each dimension and give its value in the first ``count`` rows."""
    unused = [
        (name.removeprefix("axes_"), variable)
        for name, variable in dataset.variables.items()
        if name.startswith("axes_")
    ]
    indices = np.unravel_index(np.arange(count), shape) if shape else ()

    columns: list[tuple[str, np.ndarray]] = []
    for dimension, (size, index) in enumerate(zip(shape, indices, strict=True)):
        match_index = next(
            (position for position, (_, axis) in enumerate(unused) if axis.size == size),
            None,
        )
        if match_index is None:
            columns.append((f"index_{dimension}", index))
        else:
            name, variable = unused.pop(match_index)
            # The rows start at the origin, so they use every index up to the largest one.
            used = int(index.max()) + 1 if count else 0
            columns.append((name, _read_prefix(variable, used)[index]))
    return columns


def preview_netcdf(path: Path, limit: int = _PREVIEW_ROW_LIMIT) -> ArtifactPreviewResponse:
    """Read at most ``limit`` flattened values from a QDash/Qubex NetCDF file."""
    with _NETCDF_LOCK, Dataset(path, mode="r") as dataset:
        metadata = _json_metadata(dataset)
        variables = dataset.variables
        if not variables:
            raise ValueError("NetCDF artifact contains no data variables")

        data_name = (
            "data" if "data" in variables else max(variables, key=lambda name: variables[name].size)
        )
        data_variable = variables[data_name]
        shape = tuple(int(size) for size in data_variable.shape)
        total_rows = int(data_variable.size)
        preview_size = min(total_rows, limit)
        axes = _axis_columns(dataset, shape, preview_size)
        values = _read_prefix(data_variable, preview_size)
        if isinstance(values, np.ma.MaskedArray):
            # One missing number makes every value of the preview a float.
            values = np.ma.filled(values.astype(np.float64), np.nan)

        is_complex = bool(data_variable.dtype.fields) and {"r", "i"}.issubset(
            data_variable.dtype.fields or {}
        )
        value_columns = ["real", "imag", "abs"] if is_complex else ["value"]
        columns = [name for name, _ in axes] + value_columns
        rows: list[dict[str, int | float | str | bool | None]] = []

        for row_index, value in enumerate(values):
            row = {name: _json_scalar(column[row_index]) for name, column in axes}
            if is_complex:
                real = float(value["r"])
                imag = float(value["i"])
                row.update(real=real, imag=imag, abs=math.hypot(real, imag))
            else:
                row["value"] = _json_scalar(value)
            rows.append(row)

    return ArtifactPreviewResponse(
        filename=path.name,
        target=_optional_string(metadata.get("target")),
        source_type=_optional_string(metadata.get("source_type")),
        shape=list(shape),
        dtype="complex" if is_complex else str(data_variable.dtype),
        columns=columns,
        rows=rows,
        total_rows=total_rows,
        truncated=total_rows > limit,
    )
