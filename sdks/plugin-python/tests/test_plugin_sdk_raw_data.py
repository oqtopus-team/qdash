"""Raw-data models a plugin declares with the SDK and QDash saves as NetCDF files."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from pydantic import Field, ValidationError

from qdash.plugin_sdk import (
    ArrayRawData,
    NDArray,
    NetCDFArtifact,
    NetCDFDataModel,
    PreFitRawData,
    RawDataArtifact,
)

if TYPE_CHECKING:
    from pathlib import Path

np = pytest.importorskip("numpy")
pytest.importorskip("netCDF4")


class LabRawData(NetCDFDataModel):
    label: str
    trace: NDArray
    extras: dict[str, Any] = Field(default_factory=dict)


def test_array_fields_reject_values_that_are_not_arrays() -> None:
    with pytest.raises(ValidationError, match=r"Expected a numpy\.ndarray, got list"):
        ArrayRawData(data=[1, 2, 3])


def test_models_are_netcdf_artifacts() -> None:
    assert isinstance(ArrayRawData(data=np.zeros(2)), NetCDFArtifact)


def test_models_write_netcdf_as_raw_data_artifacts(tmp_path: Path) -> None:
    model = ArrayRawData(data=np.array([1.0, 2.0]))

    path = model.write(tmp_path / "raw.nc")

    assert isinstance(model, RawDataArtifact)
    assert (model.extension, model.media_type) == ("nc", "application/x-netcdf")
    np.testing.assert_array_equal(ArrayRawData.load_netcdf(path).data, [1.0, 2.0])


def test_plugin_model_round_trips_through_netcdf(tmp_path: Path) -> None:
    model = LabRawData(
        label="Q00",
        trace=np.array([1 + 2j, 3 - 4j]),
        extras={"gain": np.float64(0.5), "flags": [True, False]},
    )

    path = model.save_netcdf(tmp_path / "trace.nc")
    loaded = LabRawData.load_netcdf(path)

    assert loaded.label == "Q00"
    np.testing.assert_array_equal(loaded.trace, model.trace)
    assert loaded.extras == {"gain": 0.5, "flags": [True, False]}


def test_pre_fit_raw_data_keeps_axes(tmp_path: Path) -> None:
    model = PreFitRawData(
        target="Q01",
        data=np.arange(3, dtype=np.int32),
        axes={"sweep": np.linspace(0.0, 1.0, 3)},
        source_type="sweep",
    )

    loaded = PreFitRawData.load_netcdf(model.save_netcdf(tmp_path / "prefit.nc"))

    assert loaded.data.dtype == np.int64
    np.testing.assert_array_equal(loaded.data, [0, 1, 2])
    np.testing.assert_allclose(loaded.axes["sweep"], [0.0, 0.5, 1.0])
