"""Serializable raw-data artifacts produced by calibration tasks.

A task's ``extract_raw_data`` returns artifacts QDash writes under the calibration
directory. Any object satisfying :class:`RawDataArtifact` (a file ``extension``, an optional
``media_type``, and ``write(path)``) is accepted, so a plugin may store HDF5, NPZ, JSON, or
any other format. :class:`RawDataFile` builds one from bytes, a JSON payload, an existing
file, or a writer callable. NetCDF remains the default and the only format the QDash UI previews.

``NetCDFDataModel`` is a QDash-owned Pydantic base that writes one model as one NetCDF4
file without importing Qubex. It writes the layout of Qubex ``DataModel`` (format
``qxdata`` version 1), so files stay readable by Qubex and by the API artifact preview:

- every NumPy array field becomes a variable named after its field path joined with ``_``,
  such as ``data`` or ``axes_sweep_range``;
- complex arrays use the NetCDF4 compound type with ``r`` and ``i`` members, and other
  arrays are widened as Qubex stores them: floats to float64, integers to int64, bools to
  int8, so a round trip keeps values and shape but not every narrower dtype;
- every other value goes, as JSON, into the ``payload_json`` global attribute, where array
  fields are replaced by a ``{"__variable__": ...}`` reference.

The module imports without NumPy or netCDF4, so a plugin can declare raw-data models
with only the SDK installed. Validating an array field, ``save_netcdf`` and
``load_netcdf`` import NumPy and netCDF4 when they run.
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    ClassVar,
    Final,
    Protocol,
    Self,
    TypeAlias,
    runtime_checkable,
)

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from qdash.plugin_sdk._netcdf_lock import NETCDF_LOCK

if TYPE_CHECKING:
    import os
    from collections.abc import Callable

    import numpy as np
    import numpy.typing as npt
    from netCDF4 import Dataset

__all__ = [
    "ArrayRawData",
    "NDArray",
    "NetCDFArtifact",
    "NetCDFDataModel",
    "PreFitRawData",
    "RawDataArtifact",
    "RawDataFile",
    "normalize_raw_data_extension",
]


@runtime_checkable
class NetCDFArtifact(Protocol):
    """A raw-data artifact that writes itself as one NetCDF file (a Qubex ``DataModel``)."""

    def save_netcdf(self, path: Path) -> object:
        """Write the artifact to ``path``."""
        ...


@runtime_checkable
class RawDataArtifact(Protocol):
    """A raw-data artifact that writes itself as one file of any format.

    Attributes:
        extension: The file extension without a leading dot, such as ``"nc"``, ``"h5"``,
            ``"npz"``, or ``"json"``. QDash names the stored file with it.
        media_type: The IANA media type of the file, or ``None`` when unknown.
    """

    # Read-only, so a class attribute, a frozen dataclass field, or a property satisfies it.
    @property
    def extension(self) -> str:
        """The file extension without a leading dot."""
        ...

    @property
    def media_type(self) -> str | None:
        """The IANA media type of the file, or ``None``."""
        ...

    def write(self, path: Path) -> Path | None:
        """Write the artifact to ``path``, which already carries ``extension``."""
        ...


_MAX_EXTENSION_LENGTH: Final = 32
_EXTENSION_PATTERN: Final = re.compile(r"[a-z0-9]+(?:[._+-][a-z0-9]+)*")


def normalize_raw_data_extension(extension: str) -> str:
    """Return ``extension`` lowercased without a leading dot, or raise ``ValueError``.

    Only ASCII letters, digits, and single ``.``, ``_``, ``+``, or ``-`` separators between
    them are accepted, so an extension can never add a path component to a file name.
    """
    if not isinstance(extension, str):
        raise TypeError(f"Raw data extension must be a str, got {type(extension).__name__}")
    normalized = extension.strip().removeprefix(".").lower()
    if (
        not normalized
        or len(normalized) > _MAX_EXTENSION_LENGTH
        or not _EXTENSION_PATTERN.fullmatch(normalized)
    ):
        raise ValueError(f"Unsafe or empty raw data file extension: {extension!r}")
    return normalized


@dataclass(frozen=True)
class RawDataFile:
    """A raw-data artifact of any format, held as bytes or produced by a writer.

    Give exactly one of ``content`` or ``writer``; the factories :meth:`from_json`,
    :meth:`from_path`, and :meth:`from_writer` cover the common cases::

        RawDataFile(content=h5_bytes, extension="h5", media_type="application/x-hdf5")
        RawDataFile.from_json({"shots": [0, 1, 1]})
        RawDataFile.from_path(run_dir / "result.h5", media_type="application/x-hdf5")
        RawDataFile.from_writer(extension="npz", writer=lambda path: np.savez(path, x=x))

    A writer receives the destination path and must create the file there; its return value
    is ignored.
    """

    extension: str
    content: bytes | None = None
    media_type: str | None = None
    writer: Callable[[Path], object] | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "extension", normalize_raw_data_extension(self.extension))
        if (self.content is None) == (self.writer is None):
            raise ValueError("RawDataFile needs exactly one of content or writer")
        if self.content is not None:
            if not isinstance(self.content, bytes | bytearray | memoryview):
                raise TypeError(
                    f"RawDataFile content must be bytes, got {type(self.content).__name__}"
                )
            object.__setattr__(self, "content", bytes(self.content))
        if self.writer is not None and not callable(self.writer):
            raise TypeError("RawDataFile writer must be callable")

    @classmethod
    def from_json(
        cls,
        payload: object,
        *,
        extension: str = "json",
        media_type: str | None = "application/json",
    ) -> RawDataFile:
        """Return a file holding ``payload`` as strict UTF-8 JSON (no NaN or infinity)."""
        text = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        return cls(content=text.encode("utf-8"), extension=extension, media_type=media_type)

    @classmethod
    def from_path(
        cls,
        source: str | os.PathLike[str],
        *,
        extension: str | None = None,
        media_type: str | None = None,
    ) -> RawDataFile:
        """Return a file that copies ``source``, an existing file, when QDash saves it.

        ``extension`` defaults to the last suffix of ``source``, so ``result.h5`` is stored
        as ``h5``. The copy happens at save time, so ``source`` must still exist then; keep
        it outside a temporary directory the task removes before returning.
        """
        source_path = Path(source)
        if extension is None:
            extension = source_path.suffix
        return cls(
            extension=extension,
            writer=lambda path: shutil.copyfile(source_path, path),
            media_type=media_type,
        )

    @classmethod
    def from_writer(
        cls,
        *,
        extension: str,
        writer: Callable[[Path], object],
        media_type: str | None = None,
    ) -> RawDataFile:
        """Return a file that ``writer(path)`` streams to disk when QDash saves it."""
        return cls(extension=extension, writer=writer, media_type=media_type)

    def write(self, path: Path) -> Path:
        """Write the file to ``path`` and return it."""
        path_obj = Path(path)
        if self.content is not None:
            path_obj.write_bytes(self.content)
        elif self.writer is not None:
            self.writer(path_obj)
        return path_obj


def _require_ndarray(value: Any) -> Any:
    import numpy as np

    if not isinstance(value, np.ndarray):
        raise ValueError(f"Expected a numpy.ndarray, got {type(value).__name__}")  # noqa: TRY004 - Pydantic reports ValueError as a validation error
    return value


if TYPE_CHECKING:
    NDArray: TypeAlias = npt.NDArray[Any]
else:
    # NumPy is imported only when a value is validated, so declaring a model needs no NumPy.
    NDArray = Annotated[Any, AfterValidator(_require_ndarray)]
"""A NumPy array field of a ``NetCDFDataModel``; any dtype and shape."""


_VARIABLE_REF_KEY: Final = "__variable__"
_META_KEY: Final = "__meta__"
_TYPE_KEY: Final = "__type__"
_COMPLEX_TYPE: Final = "python.complex"
_NDARRAY_TYPE: Final = "numpy.ndarray"
_ATTR_FORMAT: Final = "format"
_ATTR_FORMAT_VERSION: Final = "format_version"
_ATTR_MODEL_CLASS: Final = "model_class"
_ATTR_PAYLOAD_JSON: Final = "payload_json"
_INVALID_NAME_CHARS: Final = re.compile(r"[^0-9A-Za-z_]")


class NetCDFDataModel(BaseModel):
    """Immutable model whose array fields are stored as NetCDF variables.

    It is a :class:`RawDataArtifact` whose ``write`` calls :meth:`save_netcdf`.
    """

    format_name: ClassVar[str] = "qxdata"
    format_version: ClassVar[int] = 1
    extension: ClassVar[str] = "nc"
    media_type: ClassVar[str] = "application/x-netcdf"

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    def write(self, path: Path) -> Path:
        """Write this model to ``path`` as NetCDF; the :class:`RawDataArtifact` entry point."""
        return self.save_netcdf(path)

    def save_netcdf(self, path: str | Path) -> Path:
        """Write this model to ``path`` as a NetCDF4 file and return the path."""
        from netCDF4 import Dataset

        path_obj = Path(path)
        arrays: list[tuple[str, np.ndarray]] = []
        payload = {
            name: _encode(getattr(self, name), arrays, (name,)) for name in type(self).model_fields
        }
        payload[_META_KEY] = {"format": self.format_name, "version": self.format_version}
        with (
            NETCDF_LOCK,
            Dataset(path_obj, mode="w", format="NETCDF4", auto_complex=True) as dataset,
        ):
            dataset.setncattr(_ATTR_FORMAT, self.format_name)
            dataset.setncattr(_ATTR_FORMAT_VERSION, self.format_version)
            dataset.setncattr(_ATTR_MODEL_CLASS, f"{type(self).__module__}.{type(self).__name__}")
            dataset.setncattr(_ATTR_PAYLOAD_JSON, json.dumps(payload, ensure_ascii=False))
            for name, values in arrays:
                _write_array(dataset, name, values)
        return path_obj

    @classmethod
    def load_netcdf(cls, path: str | Path) -> Self:
        """Restore a model written by ``save_netcdf`` or by a Qubex ``DataModel``."""
        from netCDF4 import Dataset

        with NETCDF_LOCK, Dataset(Path(path), mode="r", auto_complex=True) as dataset:
            attributes = dataset.ncattrs()
            if _ATTR_FORMAT in attributes:
                format_name = str(dataset.getncattr(_ATTR_FORMAT))
                if format_name and format_name != cls.format_name:
                    raise ValueError(f"Unsupported NetCDF format {format_name!r}")
            if (
                _ATTR_FORMAT_VERSION in attributes
                and int(dataset.getncattr(_ATTR_FORMAT_VERSION)) > cls.format_version
            ):
                raise ValueError("Unsupported NetCDF format version")
            payload = json.loads(str(dataset.getncattr(_ATTR_PAYLOAD_JSON)))
            if not isinstance(payload, dict):
                raise TypeError("NetCDF payload_json is not a mapping")
            payload.pop(_META_KEY, None)
            data = _decode(payload, dataset)
        return cls.model_validate(data)


def _encode(value: Any, arrays: list[tuple[str, np.ndarray]], path: tuple[str, ...]) -> Any:
    """Return a JSON-compatible payload, queueing arrays as NetCDF variables."""
    import numpy as np

    if isinstance(value, np.ndarray):
        name = "_".join(_INVALID_NAME_CHARS.sub("_", part) or "field" for part in path)
        arrays.append((name, value))
        return {
            _VARIABLE_REF_KEY: {
                "name": name,
                "type": _NDARRAY_TYPE,
                "shape": list(value.shape),
                "units": [],
            }
        }
    if isinstance(value, BaseModel):
        return _encode(
            {name: getattr(value, name) for name in type(value).model_fields}, arrays, path
        )
    if isinstance(value, dict):
        return {str(key): _encode(item, arrays, (*path, str(key))) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_encode(item, arrays, (*path, f"i{index}")) for index, item in enumerate(value)]
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, complex):
        return {"real": value.real, "imag": value.imag, _TYPE_KEY: _COMPLEX_TYPE}
    if isinstance(value, Enum):
        return value.value
    return value


def _decode(value: Any, dataset: Dataset) -> Any:
    """Invert ``_encode``, reading referenced arrays from ``dataset``."""
    import numpy as np

    if isinstance(value, dict):
        ref = value.get(_VARIABLE_REF_KEY)
        if isinstance(ref, dict):
            array = np.asarray(dataset.variables[str(ref["name"])][:]).copy()
            shape = tuple(int(size) for size in ref["shape"])
            return array if array.shape == shape else array.reshape(shape)
        if value.get(_TYPE_KEY) == _COMPLEX_TYPE:
            return complex(float(value["real"]), float(value["imag"]))
        return {key: _decode(item, dataset) for key, item in value.items()}
    if isinstance(value, list):
        return [_decode(item, dataset) for item in value]
    return value


def _write_array(dataset: Dataset, name: str, values: np.ndarray) -> None:
    """Write one array with the dtype mapping of the Qubex NetCDF serializer."""
    import numpy as np

    dimensions = tuple(f"{name}_d{axis}" for axis in range(values.ndim))
    for dimension, size in zip(dimensions, values.shape, strict=True):
        dataset.createDimension(dimension, size)
    dtype = np.dtype(values.dtype)
    if np.iscomplexobj(values):
        typecode: Any = "c8" if dtype == np.dtype(np.complex64) else "c16"
    elif np.issubdtype(dtype, np.floating):
        typecode = np.float64
    elif np.issubdtype(dtype, np.integer):
        typecode = np.int64
    elif np.issubdtype(dtype, np.bool_):
        typecode, values = np.int8, values.astype(np.int8)
    else:
        typecode, values = np.float64, values.astype(np.float64)
    dataset.createVariable(name, typecode, dimensions)[:] = values


class ArrayRawData(NetCDFDataModel):
    """NetCDF wrapper for an unlabelled raw NumPy array.

    Values and shape are kept; the dtype is widened as Qubex stores it (floats to float64,
    integers to int64, bools to int8; complex64 and complex128 are kept).
    """

    data: NDArray


class PreFitRawData(NetCDFDataModel):
    """Pre-fit values and coordinate axes exported from an experiment result."""

    target: str
    data: NDArray
    axes: dict[str, NDArray] = Field(default_factory=dict)
    source_type: str
