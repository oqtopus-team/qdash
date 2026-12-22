"""QDash raw-data models write Qubex-compatible NetCDF files without importing qubex."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

import netCDF4
import numpy as np
import numpy.typing as npt
import pytest
from netCDF4 import Dataset

from qdash.api.services import artifact_preview_service
from qdash.api.services.artifact_preview_service import preview_netcdf
from qdash.plugin_sdk._netcdf_lock import NETCDF_LOCK
from qdash.plugin_sdk.raw_data import ArrayRawData, NetCDFDataModel, PreFitRawData

if TYPE_CHECKING:
    from pathlib import Path


class _MixedRawData(NetCDFDataModel):
    data: npt.NDArray[Any]
    counts: npt.NDArray[Any]
    mask: npt.NDArray[Any]
    label_map: dict[str, int]
    phase: float
    center: complex
    note: str | None = None


@pytest.mark.parametrize(
    "data",
    [
        np.array([[1 + 2j, 3 - 4j], [-5j, 6.5 + 0j]]),
        np.array([1.5, -2.25, 3.0]),
        np.array([[1, 2, 3]], dtype=np.int64),
        np.array(2.5),
    ],
)
def test_array_raw_data_round_trips(tmp_path: Path, data: np.ndarray) -> None:
    path = ArrayRawData(data=data).save_netcdf(tmp_path / "raw.nc")

    loaded = ArrayRawData.load_netcdf(path)

    np.testing.assert_array_equal(loaded.data, data)
    assert loaded.data.dtype == data.dtype
    assert loaded.data.shape == data.shape


def test_pre_fit_raw_data_round_trips_axes_and_metadata(tmp_path: Path) -> None:
    original = PreFitRawData(
        target="Q00",
        data=np.array([1 + 2j, 3 + 4j]),
        axes={"sweep_range": np.array([100.0, 200.0]), "index": np.array([0, 1])},
        source_type="lab.SweepData",
    )

    loaded = PreFitRawData.load_netcdf(original.save_netcdf(tmp_path / "t1.nc"))

    assert loaded.target == "Q00"
    assert loaded.source_type == "lab.SweepData"
    np.testing.assert_array_equal(loaded.data, original.data)
    assert set(loaded.axes) == {"sweep_range", "index"}
    np.testing.assert_array_equal(loaded.axes["sweep_range"], original.axes["sweep_range"])
    assert loaded.axes["index"].dtype == np.int64


def test_scalar_metadata_round_trips(tmp_path: Path) -> None:
    original = _MixedRawData(
        data=np.zeros((2, 3), dtype=np.complex64),
        counts=np.array([1, 2], dtype=np.int32),
        mask=np.array([True, False]),
        label_map={"0": 0, "1": 1},
        phase=np.float64(0.25),
        center=1 - 2j,
    )

    loaded = _MixedRawData.load_netcdf(original.save_netcdf(tmp_path / "mixed.nc"))

    assert loaded.data.dtype == np.complex64
    assert loaded.counts.dtype == np.int64
    np.testing.assert_array_equal(loaded.mask, [1, 0])
    assert loaded.label_map == {"0": 0, "1": 1}
    assert loaded.phase == 0.25
    assert loaded.center == 1 - 2j
    assert loaded.note is None


def test_file_layout_matches_the_artifact_preview(tmp_path: Path) -> None:
    path = PreFitRawData(
        target="Q01",
        data=np.array([1 + 1j, 2 + 0j, 0 - 3j]),
        axes={"frequency_range": np.array([7.0, 7.1, 7.2])},
        source_type="lab.Spectroscopy",
    ).save_netcdf(tmp_path / "spectroscopy.nc")

    with Dataset(path, mode="r") as dataset:
        assert set(dataset.variables) == {"data", "axes_frequency_range"}
        assert set(dataset.variables["data"].dtype.fields or {}) == {"r", "i"}
        assert dataset.getncattr("format") == "qxdata"
    preview = preview_netcdf(path)

    assert preview.target == "Q01"
    assert preview.source_type == "lab.Spectroscopy"
    assert preview.dtype == "complex"
    assert preview.columns == ["frequency_range", "real", "imag", "abs"]
    assert preview.rows[2] == {"frequency_range": 7.2, "real": 0.0, "imag": -3.0, "abs": 3.0}


def test_load_rejects_another_format(tmp_path: Path) -> None:
    path = ArrayRawData(data=np.array([1.0])).save_netcdf(tmp_path / "raw.nc")
    with Dataset(path, mode="a") as dataset:
        dataset.setncattr("format", "other")

    with pytest.raises(ValueError, match="Unsupported NetCDF format"):
        ArrayRawData.load_netcdf(path)


def test_files_interoperate_with_qubex_data_model(tmp_path: Path) -> None:
    qubex_core = pytest.importorskip("qubex.core")

    class QubexPreFit(qubex_core.DataModel):
        target: str
        data: npt.NDArray[Any]
        axes: dict[str, npt.NDArray[Any]]
        source_type: str

    data = np.array([1 + 2j, 3 + 4j])
    axis = np.array([10.0, 20.0])
    ours = PreFitRawData(target="Q00", data=data, axes={"time": axis}, source_type="s")
    theirs = QubexPreFit(target="Q00", data=data, axes={"time": axis}, source_type="s")

    from_ours = QubexPreFit.load_netcdf(ours.save_netcdf(tmp_path / "ours.nc"))
    from_theirs = PreFitRawData.load_netcdf(theirs.save_netcdf(tmp_path / "theirs.nc"))

    for loaded in (from_ours, from_theirs):
        assert loaded.target == "Q00"
        np.testing.assert_array_equal(loaded.data, data)
        np.testing.assert_array_equal(loaded.axes["time"], axis)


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


def test_artifact_preview_and_sdk_reader_share_one_netcdf_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = PreFitRawData(
        target="Q01", data=np.arange(8, dtype=np.float64), source_type="sweep"
    ).save_netcdf(tmp_path / "raw.nc")
    tracker = _DatasetTracker(Dataset)
    monkeypatch.setattr(netCDF4, "Dataset", tracker)
    monkeypatch.setattr(artifact_preview_service, "Dataset", tracker)
    workers = 8
    barrier = threading.Barrier(workers)

    def read(index: int) -> int:
        barrier.wait()
        if index % 2:
            return preview_netcdf(path).total_rows
        return int(PreFitRawData.load_netcdf(path).data.size)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(read, range(workers)))

    assert results == [8] * workers
    assert tracker.opened_without_lock == 0
    assert tracker.max_active == 1
