"""Tests for FilesystemCalibDataSaver."""

import tempfile
from pathlib import Path

import numpy as np
import plotly.graph_objs as go
import pytest

from qdash.plugin_sdk import RawDataFile, set_figure_role
from qdash.plugin_sdk.raw_data import ArrayRawData
from qdash.repository.filesystem import FilesystemCalibDataSaver
from qdash.workflow.calibtasks.raw_data import (
    NetCDFArtifactAdapter,
    to_netcdf_artifacts,
    to_raw_data_artifacts,
)


class _LegacyNetCDFModel:
    """An object with only ``save_netcdf``, as a Qubex ``DataModel`` presents itself."""

    def __init__(self, values: list[float]) -> None:
        self._values = values

    def save_netcdf(self, path: Path) -> None:
        ArrayRawData(data=np.asarray(self._values)).save_netcdf(path)


class _UnsafeExtensionArtifact:
    extension = "../escape"
    media_type = None

    def write(self, path: Path) -> Path:
        path.write_bytes(b"x")
        return path


def _directory_writer(path: Path) -> None:
    path.mkdir()
    (path / "chunk.0").write_bytes(b"zarr chunk")


def _failing_directory_writer(path: Path) -> None:
    _directory_writer(path)
    raise RuntimeError("store write failed")


def _failing_writer(path: Path) -> None:
    path.write_bytes(b"partial")
    raise RuntimeError("disk full")


class _InterruptedNetCDFModel:
    """A Qubex-style model whose NetCDF write dies after writing part of the file."""

    def save_netcdf(self, path: Path) -> None:
        ArrayRawData(data=np.arange(4.0)).save_netcdf(path)
        raise OSError("worker interrupted while flushing")


def test_to_raw_data_artifacts_passes_artifacts_and_adapts_legacy_netcdf() -> None:
    json_file = RawDataFile.from_json({"a": 1})
    legacy = _LegacyNetCDFModel([1.0])

    artifacts = to_raw_data_artifacts([json_file, legacy, [2.0]])

    assert artifacts[0] is json_file
    assert isinstance(artifacts[1], NetCDFArtifactAdapter)
    assert artifacts[1].artifact is legacy
    assert (artifacts[1].extension, artifacts[1].media_type) == ("nc", "application/x-netcdf")
    assert isinstance(artifacts[2], ArrayRawData)
    assert to_netcdf_artifacts is to_raw_data_artifacts


class TestFilesystemCalibDataSaver:
    """Test FilesystemCalibDataSaver."""

    @pytest.fixture
    def saver(self):
        """Create a temporary saver."""
        with tempfile.TemporaryDirectory() as tmpdir:
            yield FilesystemCalibDataSaver(tmpdir)

    def test_save_figures_creates_png_and_json(self, saver):
        """Test save_figures creates both PNG and JSON files."""
        fig = go.Figure(data=[go.Scatter(x=[1, 2, 3], y=[4, 5, 6])])

        png_paths, json_paths = saver.save_figures([fig], "CheckRabi", "qubit", "0")

        assert len(png_paths) == 1
        assert len(json_paths) == 1
        assert Path(png_paths[0]).exists()
        assert Path(json_paths[0]).exists()
        assert "CheckRabi" in png_paths[0]
        assert "0" in png_paths[0]

    def test_save_figures_handles_multiple_figures(self, saver):
        """Test save_figures handles multiple figures."""
        figs = [
            go.Figure(data=[go.Scatter(x=[1, 2], y=[3, 4])]),
            go.Figure(data=[go.Scatter(x=[5, 6], y=[7, 8])]),
        ]

        png_paths, json_paths = saver.save_figures(figs, "CheckT1", "qubit", "1")

        assert len(png_paths) == 2
        assert len(json_paths) == 2

    def test_save_figures_uses_figure_role_suffix(self, saver):
        """Test save_figures includes raw/marked role suffixes when provided."""
        figs = [
            set_figure_role(go.Figure(data=[go.Scatter(x=[1], y=[2])]), "raw"),
            set_figure_role(go.Figure(data=[go.Scatter(x=[3], y=[4])]), "marked"),
        ]

        png_paths, json_paths = saver.save_figures(figs, "CheckQubitSpectroscopy", "qubit", "2")

        assert Path(png_paths[0]).name == "CheckQubitSpectroscopy_2_raw_0.png"
        assert Path(png_paths[1]).name == "CheckQubitSpectroscopy_2_marked_1.png"
        assert Path(json_paths[0]).name == "CheckQubitSpectroscopy_2_raw_0.json"
        assert Path(json_paths[1]).name == "CheckQubitSpectroscopy_2_marked_1.json"

    def test_save_figures_empty_list(self, saver):
        """Test save_figures with empty list returns empty lists."""
        png_paths, json_paths = saver.save_figures([], "Task", "qubit", "0")

        assert png_paths == []
        assert json_paths == []

    def test_save_raw_data_creates_netcdf(self, saver):
        """Test save_raw_data creates a round-trippable NetCDF file."""
        data = [np.array([1.0, 2.0, 3.0])]

        paths = saver.save_raw_data(to_netcdf_artifacts(data), "CheckRabi", "qubit", "0")

        assert len(paths) == 1
        assert Path(paths[0]).exists()
        assert paths[0].endswith(".nc")
        loaded = ArrayRawData.load_netcdf(paths[0])
        np.testing.assert_array_equal(loaded.data, data[0])

    def test_save_raw_data_preserves_complex_arrays(self, saver):
        """Test NetCDF raw data preserves complex values and shape."""
        complex_data = [np.array([[1 + 2j, 3 + 4j], [5 + 6j, 7 + 8j]])]

        paths = saver.save_raw_data(to_netcdf_artifacts(complex_data), "CheckRabi", "qubit", "0")

        loaded = ArrayRawData.load_netcdf(paths[0])
        np.testing.assert_array_equal(loaded.data, complex_data[0])

    def test_save_raw_data_uses_each_artifact_extension(self, saver):
        artifacts = [
            RawDataFile.from_json({"shots": [0, 1]}),
            RawDataFile(content=b"\x89HDF", extension=".H5", media_type="application/x-hdf5"),
            ArrayRawData(data=np.array([1.0, 2.0])),
            _LegacyNetCDFModel([3.0]),
        ]

        paths = [Path(p) for p in saver.save_raw_data(artifacts, "CheckRabi", "qubit", "0")]

        assert [p.name for p in paths] == [
            "CheckRabi_0_raw_0.json",
            "CheckRabi_0_raw_1.h5",
            "CheckRabi_0_raw_2.nc",
            "CheckRabi_0_raw_3.nc",
        ]
        assert paths[0].read_text(encoding="utf-8") == '{"shots": [0, 1]}'
        assert paths[1].read_bytes() == b"\x89HDF"
        np.testing.assert_array_equal(ArrayRawData.load_netcdf(paths[3]).data, [3.0])
        assert sorted(p.name for p in paths[0].parent.iterdir()) == sorted(p.name for p in paths)

    def test_save_raw_data_streams_writer_artifacts(self, saver):
        artifact = RawDataFile.from_writer(
            extension="npz", writer=lambda path: np.savez(path, x=np.arange(3))
        )

        [path] = saver.save_raw_data([artifact], "CheckRabi", "qubit", "0")

        assert path.endswith("CheckRabi_0_raw_0.npz")
        np.testing.assert_array_equal(np.load(path)["x"], np.arange(3))

    def test_save_raw_data_rejects_unsafe_extension(self, saver):
        with pytest.raises(ValueError, match="Unsafe or empty raw data file extension"):
            saver.save_raw_data([_UnsafeExtensionArtifact()], "CheckRabi", "qubit", "0")

        raw_dir = Path(saver.calib_dir) / "raw_data"
        assert list(raw_dir.iterdir()) == []
        assert not (Path(saver.calib_dir) / "escape").exists()

    def test_save_raw_data_leaves_no_partial_file_when_a_writer_fails(self, saver):
        artifact = RawDataFile.from_writer(extension="h5", writer=_failing_writer)

        with pytest.raises(RuntimeError, match="disk full"):
            saver.save_raw_data([artifact], "CheckRabi", "qubit", "0")

        assert list((Path(saver.calib_dir) / "raw_data").iterdir()) == []

    def test_save_raw_data_leaves_no_partial_netcdf_when_its_write_is_interrupted(self, saver):
        with pytest.raises(OSError, match="interrupted"):
            saver.save_raw_data(
                to_raw_data_artifacts([_InterruptedNetCDFModel()]), "CheckRabi", "qubit", "0"
            )

        assert list((Path(saver.calib_dir) / "raw_data").iterdir()) == []

    def test_save_raw_data_saves_the_other_artifacts_when_one_fails(self, saver):
        artifacts = [
            RawDataFile(content=b"first", extension="bin"),
            RawDataFile.from_writer(extension="h5", writer=_failing_writer),
            *to_raw_data_artifacts([[1.0, 2.0]]),
        ]
        saved: list[str] = []

        with pytest.raises(RuntimeError, match="disk full"):
            saver.save_raw_data(artifacts, "CheckRabi", "qubit", "0", saved=saved)

        raw_dir = Path(saver.calib_dir) / "raw_data"
        assert saved == [
            str(raw_dir / "CheckRabi_0_raw_0.bin"),
            str(raw_dir / "CheckRabi_0_raw_2.nc"),
        ]
        assert sorted(path.name for path in raw_dir.iterdir()) == [
            "CheckRabi_0_raw_0.bin",
            "CheckRabi_0_raw_2.nc",
        ]
        assert Path(saved[0]).read_bytes() == b"first"
        np.testing.assert_array_equal(ArrayRawData.load_netcdf(saved[1]).data, [1.0, 2.0])

    def test_save_raw_data_raises_the_first_error_after_trying_every_artifact(self, saver):
        artifacts = [
            RawDataFile.from_writer(extension="h5", writer=_failing_writer),
            _UnsafeExtensionArtifact(),
            RawDataFile(content=b"last", extension="bin"),
        ]
        saved: list[str] = []

        with pytest.raises(RuntimeError, match="disk full"):
            saver.save_raw_data(artifacts, "CheckRabi", "qubit", "0", saved=saved)

        assert [Path(path).name for path in saved] == ["CheckRabi_0_raw_2.bin"]

    def test_save_raw_data_fails_when_a_writer_creates_no_file(self, saver):
        artifact = RawDataFile.from_writer(extension="h5", writer=lambda _path: None)

        with pytest.raises(ValueError, match="must write a single regular file"):
            saver.save_raw_data([artifact], "CheckRabi", "qubit", "0")

        assert list((Path(saver.calib_dir) / "raw_data").iterdir()) == []

    def test_save_raw_data_rejects_a_writer_that_creates_a_directory(self, saver):
        artifact = RawDataFile.from_writer(extension="zarr", writer=_directory_writer)

        with pytest.raises(ValueError, match="must write a single regular file"):
            saver.save_raw_data([artifact], "CheckRabi", "qubit", "0")

        assert list((Path(saver.calib_dir) / "raw_data").iterdir()) == []

    def test_save_raw_data_cleans_up_a_directory_when_its_writer_fails(self, saver):
        artifact = RawDataFile.from_writer(extension="zarr", writer=_failing_directory_writer)

        with pytest.raises(RuntimeError, match="store write failed"):
            saver.save_raw_data([artifact], "CheckRabi", "qubit", "0")

        assert list((Path(saver.calib_dir) / "raw_data").iterdir()) == []

    def test_save_raw_data_rejects_a_writer_that_creates_a_symlink(self, saver, tmp_path):
        outside = tmp_path / "outside.bin"
        outside.write_bytes(b"secret")
        artifact = RawDataFile.from_writer(
            extension="bin", writer=lambda path: path.symlink_to(outside)
        )

        with pytest.raises(ValueError, match="must write a single regular file"):
            saver.save_raw_data([artifact], "CheckRabi", "qubit", "0")

        assert list((Path(saver.calib_dir) / "raw_data").iterdir()) == []
        assert outside.read_bytes() == b"secret"

    def test_save_raw_data_keeps_existing_file_when_names_collide(self, saver):
        first = saver.save_raw_data([RawDataFile(content=b"a", extension="bin")], "T", "qubit", "0")
        second = saver.save_raw_data(
            [RawDataFile(content=b"b", extension="bin")], "T", "qubit", "0"
        )

        assert Path(first[0]).read_bytes() == b"a"
        assert Path(second[0]).read_bytes() == b"b"
        assert first != second

    def test_save_raw_data_empty_list(self, saver):
        """Test save_raw_data with empty list returns empty list."""
        paths = saver.save_raw_data([], "Task", "qubit", "0")

        assert paths == []

    def test_save_task_json(self, saver):
        """Test save_task_json creates JSON file."""
        task_data = {
            "name": "CheckRabi",
            "status": "completed",
            "parameters": {"frequency": 5.0},
        }

        path = saver.save_task_json("task-123", task_data)

        assert Path(path).exists()
        assert path.endswith(".json")

        # Verify content
        import json

        with Path(path).open() as f:
            loaded = json.load(f)
        assert loaded["name"] == "CheckRabi"

    def test_resolve_conflict_creates_unique_filename(self):
        """Test _resolve_conflict appends counter for existing files."""
        with tempfile.TemporaryDirectory() as tmpdir:
            saver = FilesystemCalibDataSaver(tmpdir)

            # Create existing files
            existing1 = Path(tmpdir) / "test.png"
            existing1.touch()

            existing2 = Path(tmpdir) / "test_1.png"
            existing2.touch()

            # Should return test_2.png
            result = saver._resolve_conflict(Path(tmpdir) / "test.png")

            assert "test_2.png" in str(result)

    def test_build_filename_qubit_task(self):
        """Test _build_filename for qubit tasks."""
        with tempfile.TemporaryDirectory() as tmpdir:
            saver = FilesystemCalibDataSaver(tmpdir)

            filename = saver._build_filename("CheckRabi", "qubit", "0", "", "png", 0)

            assert filename == "CheckRabi_0_0.png"

    def test_build_filename_global_task(self):
        """Test _build_filename for global tasks."""
        with tempfile.TemporaryDirectory() as tmpdir:
            saver = FilesystemCalibDataSaver(tmpdir)

            filename = saver._build_filename("GlobalInit", "global", "", "", "json", None)

            assert filename == "GlobalInit.json"

    def test_build_filename_with_suffix(self):
        """Test _build_filename with suffix."""
        with tempfile.TemporaryDirectory() as tmpdir:
            saver = FilesystemCalibDataSaver(tmpdir)

            filename = saver._build_filename("CheckRabi", "qubit", "0", "raw", "csv", 0)

            assert filename == "CheckRabi_0_raw_0.csv"
