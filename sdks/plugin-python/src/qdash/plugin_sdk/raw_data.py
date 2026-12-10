"""Serializable raw-data artifacts produced by calibration tasks.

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

if TYPE_CHECKING:
    import numpy as np
    import numpy.typing as npt
    from netCDF4 import Dataset

__all__ = [
    "ArrayRawData",
    "NDArray",
    "NetCDFArtifact",
    "NetCDFDataModel",
    "PreFitRawData",
]


@runtime_checkable
class NetCDFArtifact(Protocol):
    """A raw-data artifact that writes itself as one NetCDF file (a Qubex ``DataModel``)."""

    def save_netcdf(self, path: Path) -> object:
        """Write the artifact to ``path``."""
        ...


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
    """Immutable model whose array fields are stored as NetCDF variables."""

    format_name: ClassVar[str] = "qxdata"
    format_version: ClassVar[int] = 1

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    def save_netcdf(self, path: str | Path) -> Path:
        """Write this model to ``path`` as a NetCDF4 file and return the path."""
        from netCDF4 import Dataset

        path_obj = Path(path)
        arrays: list[tuple[str, np.ndarray]] = []
        payload = {
            name: _encode(getattr(self, name), arrays, (name,)) for name in type(self).model_fields
        }
        payload[_META_KEY] = {"format": self.format_name, "version": self.format_version}
        with Dataset(path_obj, mode="w", format="NETCDF4", auto_complex=True) as dataset:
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

        with Dataset(Path(path), mode="r", auto_complex=True) as dataset:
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
