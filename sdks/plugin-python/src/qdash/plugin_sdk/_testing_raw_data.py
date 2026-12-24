"""Conformance checks for the raw data a task hands QDash to save as files.

They mirror the worker: a ``RawDataArtifact`` is written through ``write`` under a file name
with its normalized ``extension``, any other item with a callable ``save_netcdf`` is saved as a
NetCDF file, and any other item is wrapped as ``ArrayRawData(data=numpy.asarray(item))``. Each
item is written to a temporary directory and must leave a non-empty regular file at the given
path, so an artifact that cannot serialize fails here instead of in the worker. When netCDF4 is
not installed, a NetCDF write that fails only for that reason is skipped; any other missing
module an artifact needs still fails the check.
"""

from __future__ import annotations

import importlib.util
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from qdash.plugin_sdk._testing_resources import check, fail
from qdash.plugin_sdk.raw_data import (
    ArrayRawData,
    RawDataArtifact,
    normalize_raw_data_extension,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

# NumPy dtype kinds ArrayRawData stores: bool, signed and unsigned integer, float, complex.
_NUMERIC_KINDS = frozenset("biufc")


class _Writer(NamedTuple):
    """How the worker writes one raw-data item: the call, its name, and the file extension."""

    write: Callable[[Path], object]
    method: str
    extension: str
    failure: str


def _writer_for(item: object) -> tuple[_Writer | None, str | None]:
    """Return how the worker writes ``item``, or why it cannot write it."""
    if isinstance(item, RawDataArtifact):
        try:
            extension = normalize_raw_data_extension(item.extension)
        except (TypeError, ValueError) as error:
            return None, f"has an unusable extension: {error}"
        return _Writer(item.write, "write", extension, "failed to write"), None
    save_netcdf = getattr(item, "save_netcdf", None)
    if callable(save_netcdf):
        return _Writer(save_netcdf, "save_netcdf", "nc", "failed to save as NetCDF"), None
    try:
        import numpy as np
    except ImportError:
        return None, (
            f"is a {type(item).__name__}, not a RawDataArtifact or NetCDFArtifact, and NumPy "
            "is not installed to wrap it as an array"
        )
    try:
        array = np.asarray(item)
    except Exception as error:
        return None, f"is a {type(item).__name__} that NumPy cannot convert: {error}"
    if array.dtype.kind not in _NUMERIC_KINDS:
        return None, (
            f"is a {type(item).__name__}, which is neither a RawDataArtifact, a NetCDFArtifact, "
            f"nor a numeric array (NumPy dtype {array.dtype}); return a RawDataArtifact such "
            "as RawDataFile or PreFitRawData, a NetCDFArtifact, or a numeric array"
        )
    artifact = ArrayRawData(data=array)
    return _Writer(artifact.save_netcdf, "save_netcdf", "nc", "failed to save as NetCDF"), None


def _netcdf4_installed() -> bool:
    return importlib.util.find_spec("netCDF4") is not None


def _is_missing_netcdf4(error: ImportError) -> bool:
    """Whether ``error`` only reports that netCDF4 itself is not installed."""
    return (error.name or "").partition(".")[0] == "netCDF4" and not _netcdf4_installed()


def raw_data_problem(item: object, directory: Path, index: int) -> str | None:
    """Return why QDash cannot save ``item`` as a raw-data file, or ``None`` when it can."""
    writer, problem = _writer_for(item)
    if writer is None:
        return problem
    path = directory / f"raw_data_{index}.{writer.extension}"
    try:
        writer.write(path)
    except ImportError as error:
        # netCDF4 is optional for plugins; the worker that saves a NetCDF file installs it.
        # Any other missing module, or netCDF4 needed by a non-NetCDF writer, is the
        # artifact's own problem and fails in the worker too.
        if writer.extension == "nc" and _is_missing_netcdf4(error):
            return None
        return f"{writer.failure}: {type(error).__name__}: {error}"
    except Exception as error:
        return f"{writer.failure}: {type(error).__name__}: {error}"
    # The worker stores the file at the path it passed, whatever the writer returns. QDash
    # serves and zips raw data as single files, so a directory store or symlink is refused.
    if path.is_symlink() or not path.is_file():
        return f"{writer.method}({path.name!r}) returned without writing a regular file there"
    if path.stat().st_size == 0:
        return f"{writer.method}({path.name!r}) wrote an empty file"
    return None


def check_raw_data_items(owner: str, source: str, items: object) -> Sequence[object]:
    """Assert that ``items`` is a list whose every entry QDash can save; return it."""
    if not isinstance(items, list):
        fail(f"{owner} {source} returned {type(items).__name__}, not a list")
    with tempfile.TemporaryDirectory(prefix="qdash-conformance-raw-") as directory:
        for index, item in enumerate(items):
            problem = raw_data_problem(item, Path(directory), index)
            check(problem is None, f"{owner} {source} item {index} {problem}")
    return items


def check_required_raw_data(owner: str, source: str, items: Sequence[object]) -> None:
    """Assert that ``items`` is not empty, for a test that requires raw data."""
    check(items, f"{owner} {source} returned no raw data, but require_raw_data is set")


def check_batch_raw_data(
    owner: str,
    extracted: object,
    qids: Sequence[str],
    *,
    require: bool,
    source: str = "batch_runner.extract_raw_data()",
) -> None:
    """Assert that a batch's raw data extraction maps each qid to raw data QDash can save."""
    if not isinstance(extracted, Mapping):
        fail(f"{owner} {source} returned {type(extracted).__name__}, not a mapping of qid to list")
    unknown = sorted(str(key) for key in extracted if key not in qids)
    check(not unknown, f"{owner} {source} returned qids {unknown} outside the batch {list(qids)}")
    for qid in qids:
        label = f"{source}[{qid!r}]"
        items = check_raw_data_items(owner, label, extracted.get(qid, []))
        if require:
            check_required_raw_data(owner, label, items)
