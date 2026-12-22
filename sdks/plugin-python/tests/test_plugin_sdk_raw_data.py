"""Raw-data models a plugin declares with the SDK and QDash saves as NetCDF files."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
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
from qdash.plugin_sdk._netcdf_lock import NETCDF_LOCK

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


class _DatasetTracker:
    """Wrap ``netCDF4.Dataset`` and record how open datasets overlap across threads."""

    def __init__(self, real: Any) -> None:
        self._real = real
        self._guard = threading.Lock()
        self._active = 0
        self.max_active = 0
        self.opened_without_lock = 0

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        tracker = self

        class _Tracked:
            def __init__(self) -> None:
                tracker._enter()
                self._dataset = tracker._real(*args, **kwargs)

            def __enter__(self) -> Any:
                return self._dataset.__enter__()

            def __exit__(self, *exc: object) -> Any:
                try:
                    return self._dataset.__exit__(*exc)
                finally:
                    tracker._exit()

        return _Tracked()

    def _enter(self) -> None:
        if not _lock_held_by_another_thread():
            self.opened_without_lock += 1
        with self._guard:
            self._active += 1
            self.max_active = max(self.max_active, self._active)

    def _exit(self) -> None:
        with self._guard:
            self._active -= 1


def _lock_held_by_another_thread() -> bool:
    """Whether a probe thread fails to take the lock, so the calling thread holds it."""
    acquired: list[bool] = []

    def probe() -> None:
        got = NETCDF_LOCK.acquire(blocking=False)
        if got:
            NETCDF_LOCK.release()
        acquired.append(got)

    thread = threading.Thread(target=probe)
    thread.start()
    thread.join()
    return not acquired[0]


def test_concurrent_save_and_load_never_overlap_netcdf_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import netCDF4

    tracker = _DatasetTracker(netCDF4.Dataset)
    monkeypatch.setattr(netCDF4, "Dataset", tracker)
    workers = 8
    barrier = threading.Barrier(workers)

    def round_trip(index: int) -> Any:
        model = PreFitRawData(
            target=f"Q{index:02d}",
            data=np.arange(64, dtype=np.float64) * index,
            axes={"sweep": np.linspace(0.0, 1.0, 64)},
            source_type="sweep",
        )
        barrier.wait()
        path = model.save_netcdf(tmp_path / f"q{index}.nc")
        return PreFitRawData.load_netcdf(path).data

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(round_trip, range(workers)))

    for index, data in enumerate(results):
        np.testing.assert_array_equal(data, np.arange(64, dtype=np.float64) * index)
    assert tracker.opened_without_lock == 0
    assert tracker.max_active == 1
