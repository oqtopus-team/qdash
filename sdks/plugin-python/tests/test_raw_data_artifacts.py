"""Format-agnostic raw-data artifacts: ``RawDataArtifact``, ``RawDataFile``, and the
conformance kit's check of what ``extract_raw_data`` returns."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING, Any

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    NetCDFDataModel,
    PostProcessResult,
    PreProcessResult,
    RawDataArtifact,
    RawDataFile,
    RunResult,
)
from qdash.plugin_sdk.raw_data import normalize_raw_data_extension
from qdash.plugin_sdk.stability import get_api_stability
from qdash.plugin_sdk.testing import assert_task_conforms, isolated_task_registry

if TYPE_CHECKING:
    from pathlib import Path


def test_raw_data_names_are_experimental() -> None:
    assert get_api_stability("RawDataArtifact") == "experimental"
    assert get_api_stability("RawDataFile") == "experimental"


def test_bytes_file_writes_its_content(tmp_path: Path) -> None:
    artifact = RawDataFile(content=b"\x89HDF", extension="h5", media_type="application/x-hdf5")

    path = artifact.write(tmp_path / "raw.h5")

    assert isinstance(artifact, RawDataArtifact)
    assert path.read_bytes() == b"\x89HDF"
    assert artifact.media_type == "application/x-hdf5"


def test_json_file_holds_strict_json(tmp_path: Path) -> None:
    artifact = RawDataFile.from_json({"label": "Q00", "shots": [0, 1, 1]})

    path = artifact.write(tmp_path / "raw.json")

    assert (artifact.extension, artifact.media_type) == ("json", "application/json")
    assert json.loads(path.read_text(encoding="utf-8")) == {"label": "Q00", "shots": [0, 1, 1]}
    with pytest.raises(ValueError, match="Out of range float"):
        RawDataFile.from_json({"value": float("nan")})


def test_writer_file_streams_to_the_given_path(tmp_path: Path) -> None:
    calls: list[Path] = []

    def writer(path: Path) -> None:
        calls.append(path)
        path.write_text("a,b\n1,2\n", encoding="utf-8")

    artifact = RawDataFile.from_writer(extension="csv", writer=writer, media_type="text/csv")

    path = artifact.write(tmp_path / "raw.csv")

    assert calls == [tmp_path / "raw.csv"]
    assert path.read_text(encoding="utf-8") == "a,b\n1,2\n"


def test_path_file_copies_the_source_when_saved(tmp_path: Path) -> None:
    source = tmp_path / "run" / "Result.H5"
    source.parent.mkdir()
    source.write_bytes(b"\x89HDF first")
    artifact = RawDataFile.from_path(source, media_type="application/x-hdf5")
    source.write_bytes(b"\x89HDF saved")

    path = artifact.write(tmp_path / "raw.h5")

    assert (artifact.extension, artifact.media_type) == ("h5", "application/x-hdf5")
    assert path.read_bytes() == b"\x89HDF saved"
    assert source.read_bytes() == b"\x89HDF saved"


def test_path_file_takes_an_explicit_extension(tmp_path: Path) -> None:
    source = tmp_path / "result"
    source.write_bytes(b"PAR1")

    assert RawDataFile.from_path(str(source), extension="parquet").extension == "parquet"
    with pytest.raises(ValueError, match="Unsafe or empty raw data file extension"):
        RawDataFile.from_path(source)


def test_path_file_conforms_only_while_its_source_exists(tmp_path: Path) -> None:
    source = tmp_path / "shots.npz"
    source.write_bytes(b"PK\x03\x04")
    artifact = RawDataFile.from_path(source)

    _run_with_raw_data([artifact])
    source.unlink()
    with pytest.raises(AssertionError, match="failed to write: FileNotFoundError"):
        _run_with_raw_data([artifact])


@pytest.mark.parametrize(
    ("extension", "expected"),
    [(".H5", "h5"), ("npz", "npz"), ("tar.gz", "tar.gz"), ("x-custom_1", "x-custom_1")],
)
def test_extensions_are_normalized(extension: str, expected: str) -> None:
    assert RawDataFile(content=b"", extension=extension).extension == expected


@pytest.mark.parametrize(
    "extension",
    ["", ".", "..", "../nc", "a/b", "a\\b", "h5\x00", "a..b", "a b", "ĥ5", "x" * 33],
)
def test_unsafe_extensions_are_rejected(extension: str) -> None:
    with pytest.raises(ValueError, match="Unsafe or empty raw data file extension"):
        normalize_raw_data_extension(extension)
    with pytest.raises(ValueError, match="Unsafe or empty raw data file extension"):
        RawDataFile(content=b"", extension=extension)


def test_file_needs_exactly_one_source() -> None:
    with pytest.raises(ValueError, match="exactly one of content or writer"):
        RawDataFile(extension="bin")
    with pytest.raises(ValueError, match="exactly one of content or writer"):
        RawDataFile(content=b"", extension="bin", writer=lambda _path: None)
    with pytest.raises(TypeError, match="content must be bytes"):
        RawDataFile(content="text", extension="txt")  # ty: ignore[invalid-argument-type]


def test_netcdf_models_are_raw_data_artifacts() -> None:
    assert isinstance(NetCDFDataModel(), RawDataArtifact)
    assert NetCDFDataModel.extension == "nc"
    assert NetCDFDataModel.media_type == "application/x-netcdf"


class _Backend(BaseBackend):
    name = "raw_kit"

    def __init__(self) -> None:
        self.instance: object | None = None

    @override
    def connect(self) -> None:
        self.instance = object()

    @override
    def disconnect(self) -> None:
        self.instance = None

    @property
    @override
    def is_connected(self) -> bool:
        return self.instance is not None

    @override
    def version(self) -> str:
        return "raw_kit 1"

    @override
    def get_instance(self) -> object:
        return self.instance


class _BadExtension:
    extension = "../x"
    media_type = None

    def write(self, path: Path) -> Path:
        path.write_bytes(b"x")
        return path


class _WritesNothing:
    extension = "bin"
    media_type = None

    def write(self, path: Path) -> None:
        return None


class _WritesEmpty:
    extension = "bin"
    media_type = None

    def write(self, path: Path) -> None:
        path.touch()


class _WritesDirectory:
    extension = "zarr"
    media_type = None

    def write(self, path: Path) -> None:
        path.mkdir()
        (path / "chunk.0").write_bytes(b"chunk")


class _WritesDirectoryThenFails(_WritesDirectory):
    @override
    def write(self, path: Path) -> None:
        super().write(path)
        raise OSError("store write failed")


class _FailingWriter:
    extension = "bin"
    media_type = None

    def write(self, path: Path) -> None:
        raise OSError("disk full")


class _NetCDFMissingOtherModule:
    def save_netcdf(self, path: Path) -> None:
        raise ModuleNotFoundError("No module named 'h5py'", name="h5py")


def _run_with_raw_data(raw_data: list[Any]) -> None:
    with isolated_task_registry():

        class RawTask(BaseTask):
            name = "RawTask"
            backend = "raw_kit"
            task_type = "qubit"

            @override
            def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
                return PreProcessResult()

            @override
            def run(self, backend: BaseBackend, qid: str) -> RunResult:
                return RunResult(raw_result=None)

            @override
            def extract_raw_data(self, run_result: RunResult) -> list[Any]:
                return raw_data

            @override
            def postprocess(
                self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
            ) -> PostProcessResult:
                return PostProcessResult(output_parameters={})

            @override
            def batch_run(self, backend: BaseBackend, qids: list[str]) -> RunResult:
                raise NotImplementedError

        backend = _Backend()
        backend.connect()
        assert_task_conforms(RawTask, backend=backend)


def test_conformance_accepts_artifacts_qdash_can_save() -> None:
    _run_with_raw_data(
        [
            RawDataFile.from_json({"a": 1}),
            RawDataFile(content=b"x", extension="h5"),
            RawDataFile.from_writer(extension="npz", writer=lambda path: path.write_bytes(b"PK")),
        ]
    )


def test_conformance_accepts_a_numeric_list_when_numpy_is_installed() -> None:
    pytest.importorskip("numpy")
    _run_with_raw_data([[1.0, 2.0]])


def test_conformance_rejects_a_plain_list_without_numpy(monkeypatch: pytest.MonkeyPatch) -> None:
    # A None entry in sys.modules makes ``import numpy`` raise ImportError.
    monkeypatch.setitem(sys.modules, "numpy", None)
    with pytest.raises(AssertionError, match="NumPy is not installed to wrap it as an array"):
        _run_with_raw_data([[1.0, 2.0]])


_ITEM = r"extract_raw_data\(\) item 0"


@pytest.mark.parametrize(
    ("artifact", "message"),
    [
        pytest.param(_BadExtension(), f"{_ITEM} has an unusable extension", id="extension"),
        pytest.param(
            _WritesNothing(),
            f"{_ITEM} write\\('raw_data_0.bin'\\) returned without writing a regular file",
            id="no-file",
        ),
        pytest.param(
            _WritesDirectory(),
            f"{_ITEM} write\\('raw_data_0.zarr'\\) returned without writing a regular file",
            id="directory",
        ),
        pytest.param(
            _WritesEmpty(),
            f"{_ITEM} write\\('raw_data_0.bin'\\) wrote an empty file",
            id="empty",
        ),
        pytest.param(
            _WritesDirectoryThenFails(),
            f"{_ITEM} failed to write: OSError: store write failed",
            id="directory-then-error",
        ),
        pytest.param(_FailingWriter(), f"{_ITEM} failed to write: OSError", id="writer-error"),
        pytest.param(
            _NetCDFMissingOtherModule(),
            f"{_ITEM} failed to save as NetCDF: ModuleNotFoundError",
            id="h5py",
        ),
    ],
)
def test_conformance_rejects_artifacts_qdash_cannot_save(artifact: object, message: str) -> None:
    with pytest.raises(AssertionError, match=message):
        _run_with_raw_data([artifact])


def _raise_missing_netcdf4(path: Path) -> None:
    raise ModuleNotFoundError("No module named 'netCDF4'", name="netCDF4")


class _NetCDFModelWithoutLibrary(NetCDFDataModel):
    @override
    def save_netcdf(self, path: str | Path) -> Path:
        raise ModuleNotFoundError("No module named 'netCDF4'", name="netCDF4")


@pytest.mark.parametrize(
    "artifact",
    [
        pytest.param(_NetCDFModelWithoutLibrary(), id="netcdf-model"),
        pytest.param(
            RawDataFile.from_writer(extension="nc", writer=_raise_missing_netcdf4),
            id="nc-file",
        ),
    ],
)
def test_missing_netcdf4_skips_only_netcdf_artifacts(
    monkeypatch: pytest.MonkeyPatch, artifact: object
) -> None:
    import qdash.plugin_sdk._testing_raw_data as raw_data_checks

    monkeypatch.setattr(raw_data_checks, "_netcdf4_installed", lambda: False)
    _run_with_raw_data([artifact])


def test_missing_netcdf4_fails_a_non_netcdf_artifact(monkeypatch: pytest.MonkeyPatch) -> None:
    import qdash.plugin_sdk._testing_raw_data as raw_data_checks

    monkeypatch.setattr(raw_data_checks, "_netcdf4_installed", lambda: False)
    artifact = RawDataFile.from_writer(extension="json", writer=_raise_missing_netcdf4)
    with pytest.raises(
        AssertionError, match=f"{_ITEM} failed to write: ModuleNotFoundError.*netCDF4"
    ):
        _run_with_raw_data([artifact])
