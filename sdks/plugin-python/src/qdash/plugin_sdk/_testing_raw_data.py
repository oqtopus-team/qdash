"""Conformance checks for the raw data a task hands QDash to save as NetCDF files.

They mirror the worker: an item with a callable ``save_netcdf`` is saved as it is, and any
other item is wrapped as ``ArrayRawData(data=numpy.asarray(item))``. Each item is written to a
temporary directory and must leave a non-empty regular file at the given path, so an artifact
that cannot serialize fails here instead of in the worker. When netCDF4 is not installed, the
items are checked only for their shape; any other missing module an artifact needs still fails
the check.
"""

from __future__ import annotations

import importlib.util
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from qdash.plugin_sdk._testing_resources import check, fail
from qdash.plugin_sdk.raw_data import ArrayRawData

if TYPE_CHECKING:
    from collections.abc import Sequence

# NumPy dtype kinds ArrayRawData stores: bool, signed and unsigned integer, float, complex.
_NUMERIC_KINDS = frozenset("biufc")


def _artifact_for(item: object) -> tuple[Any, str | None]:
    """Return the NetCDF artifact the worker saves for ``item``, or why it cannot save one."""
    if callable(getattr(item, "save_netcdf", None)):
        return item, None
    try:
        import numpy as np
    except ImportError:
        return None, (
            f"is a {type(item).__name__}, not a NetCDFArtifact, and NumPy is not installed "
            "to wrap it as an array"
        )
    try:
        array = np.asarray(item)
    except Exception as error:
        return None, f"is a {type(item).__name__} that NumPy cannot convert: {error}"
    if array.dtype.kind not in _NUMERIC_KINDS:
        return None, (
            f"is a {type(item).__name__}, which is neither a NetCDFArtifact nor a numeric "
            f"array (NumPy dtype {array.dtype}); return a NetCDFArtifact such as "
            "PreFitRawData, or a numeric array"
        )
    return ArrayRawData(data=array), None


def _netcdf4_installed() -> bool:
    return importlib.util.find_spec("netCDF4") is not None


def _is_missing_netcdf4(error: ImportError) -> bool:
    """Whether ``error`` only reports that netCDF4 itself is not installed."""
    return (error.name or "").partition(".")[0] == "netCDF4" and not _netcdf4_installed()


def raw_data_problem(item: object, directory: Path, index: int) -> str | None:
    """Return why QDash cannot save ``item`` as a NetCDF file, or ``None`` when it can."""
    artifact, problem = _artifact_for(item)
    if problem is not None:
        return problem
    path = directory / f"raw_data_{index}.nc"
    try:
        artifact.save_netcdf(path)
    except ImportError as error:
        # netCDF4 is optional for plugins; the worker that saves the file installs it. Any
        # other missing module is the artifact's own problem and fails in the worker too.
        if _is_missing_netcdf4(error):
            return None
        return f"failed to save as NetCDF: {type(error).__name__}: {error}"
    except Exception as error:
        return f"failed to save as NetCDF: {type(error).__name__}: {error}"
    # The worker stores the file at the path it passed, whatever save_netcdf returns.
    if path.is_symlink() or not path.is_file():
        return f"save_netcdf({path.name!r}) returned without writing a regular file there"
    if path.stat().st_size == 0:
        return f"save_netcdf({path.name!r}) wrote an empty file"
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
    owner: str, extracted: object, qids: Sequence[str], *, require: bool
) -> None:
    """Assert that ``extract_batch_raw_data()`` maps each qid to raw data QDash can save."""
    source = "extract_batch_raw_data()"
    if not isinstance(extracted, Mapping):
        fail(f"{owner} {source} returned {type(extracted).__name__}, not a mapping of qid to list")
    unknown = sorted(str(key) for key in extracted if key not in qids)
    check(not unknown, f"{owner} {source} returned qids {unknown} outside the batch {list(qids)}")
    for qid in qids:
        label = f"{source}[{qid!r}]"
        items = check_raw_data_items(owner, label, extracted.get(qid, []))
        if require:
            check_required_raw_data(owner, label, items)
