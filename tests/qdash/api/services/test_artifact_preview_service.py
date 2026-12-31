"""``preview_netcdf`` tables the first values of a file, in C order, with bounded reads."""

from __future__ import annotations

import json
import math
import threading
from contextlib import contextmanager, suppress
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal, NoReturn

import numpy as np
import pytest
from netCDF4 import Dataset

from qdash.api.services import artifact_preview_service
from qdash.api.services.artifact_preview_service import preview_netcdf

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path

_STORAGE: dict[str, dict[str, Any]] = {
    "contiguous": {"contiguous": True},
    "chunked": {"chunked": True},
    "compressed": {"chunked": True, "zlib": True},
}


def _add_variable(
    dataset: Dataset, name: str, values: np.ndarray, *, chunked: bool = False, **storage: Any
) -> None:
    dimensions = tuple(f"{name}_d{axis}" for axis in range(values.ndim))
    for dimension, size in zip(dimensions, values.shape, strict=True):
        dataset.createDimension(dimension, size)
    if chunked:
        # Chunks of 3 leave uneven boundaries in every shape used here.
        storage["chunksizes"] = tuple(min(3, size) for size in values.shape)
    datatype: Any = values.dtype
    if np.iscomplexobj(values):
        part = values.real.dtype
        datatype = dataset.createCompoundType(np.dtype([("r", part), ("i", part)]), f"{name}_t")
        pairs = np.empty(values.shape, dtype=datatype.dtype)
        pairs["r"], pairs["i"] = values.real, values.imag
        values = pairs
    dataset.createVariable(name, datatype, dimensions, **storage)[...] = values


def _write(path: Path, data: np.ndarray, axes: dict[str, np.ndarray], **storage: Any) -> Path:
    with Dataset(path, mode="w") as dataset:
        _add_variable(dataset, "data", data, **storage)
        for name, values in axes.items():
            _add_variable(dataset, f"axes_{name}", values)
    return path


def _expected_rows(
    data: np.ndarray, axes: dict[str, np.ndarray], limit: int
) -> list[dict[str, Any]]:
    """The preview of finite ``data`` whose dimensions all have an axis, element by element."""
    rows: list[dict[str, Any]] = []
    for coordinate, value in list(np.ndenumerate(data))[:limit]:
        row = {
            name: axis[index].item()
            for (name, axis), index in zip(axes.items(), coordinate, strict=True)
        }
        if np.iscomplexobj(data):
            real, imag = float(value.real), float(value.imag)
            row.update(real=real, imag=imag, abs=math.hypot(real, imag))
        else:
            row["value"] = value.item()
        rows.append(row)
    return rows


def _axes(shape: tuple[int, ...]) -> dict[str, np.ndarray]:
    return {f"x{axis}": np.linspace(axis, axis + 0.7, size) for axis, size in enumerate(shape)}


@pytest.mark.parametrize("dtype", ["f8", "f4", "i4", "u1", "c16", "c8"])
@pytest.mark.parametrize("storage", _STORAGE.values(), ids=_STORAGE)
@pytest.mark.parametrize(
    "shape", [(7,), (60,), (7, 11), (5, 10), (2, 80), (3, 4, 7), (2, 1, 60)], ids=str
)
def test_rows_are_the_first_values_in_c_order(
    tmp_path: Path, shape: tuple[int, ...], storage: dict[str, Any], dtype: str
) -> None:
    values = np.arange(math.prod(shape)).reshape(shape) * 1.1
    data = (values - 1j * values[::-1] if dtype.startswith("c") else values).astype(dtype)
    axes = _axes(shape)

    preview = preview_netcdf(_write(tmp_path / "raw.nc", data, axes, **storage))

    assert preview.rows == _expected_rows(data, axes, 50)
    assert preview.columns == [
        *axes,
        *(["real", "imag", "abs"] if dtype.startswith("c") else ["value"]),
    ]
    assert preview.shape == list(shape)
    assert preview.dtype == ("complex" if dtype.startswith("c") else str(np.dtype(dtype)))
    assert preview.total_rows == data.size
    assert preview.truncated is (data.size > 50)


def test_every_limit_cuts_the_same_sequence(tmp_path: Path) -> None:
    data = np.arange(60).reshape(3, 4, 5)
    axes = _axes(data.shape)
    path = _write(tmp_path / "raw.nc", data, axes, chunked=True)

    for limit in range(data.size + 2):
        preview = preview_netcdf(path, limit)
        assert preview.rows == _expected_rows(data, axes, limit)
        assert preview.truncated is (data.size > limit)


def test_a_dimension_without_an_axis_shows_its_index(tmp_path: Path) -> None:
    path = _write(tmp_path / "raw.nc", np.arange(6.0).reshape(2, 3), {"b": np.array([7, 8, 9])})

    preview = preview_netcdf(path)

    assert preview.columns == ["index_0", "b", "value"]
    assert preview.rows[4] == {"index_0": 1, "b": 8, "value": 4.0}


def test_axes_of_the_same_size_are_matched_in_file_order(tmp_path: Path) -> None:
    axes = {"second": np.array([10.0, 20.0]), "first": np.array([1.0, 2.0])}

    preview = preview_netcdf(_write(tmp_path / "raw.nc", np.arange(4.0).reshape(2, 2), axes))

    assert preview.columns == ["second", "first", "value"]
    assert preview.rows[1] == {"second": 10.0, "first": 2.0, "value": 1.0}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (np.array(7, dtype="i4"), {"value": 7}),
        (np.array(1 + 2j), {"real": 1.0, "imag": 2.0, "abs": math.hypot(1, 2)}),
    ],
    ids=["real", "complex"],
)
def test_a_scalar_is_one_row(tmp_path: Path, value: np.ndarray, expected: dict[str, Any]) -> None:
    preview = preview_netcdf(_write(tmp_path / "raw.nc", value, {}))

    assert (preview.shape, preview.rows, preview.total_rows) == ([], [expected], 1)


@pytest.mark.parametrize("shape", [(0,), (0, 3), (3, 0)], ids=str)
def test_an_empty_variable_has_columns_but_no_rows(tmp_path: Path, shape: tuple[int, ...]) -> None:
    path = tmp_path / "raw.nc"
    with Dataset(path, mode="w") as dataset:
        for axis, size in enumerate(shape):
            # A fixed dimension cannot have size 0; an unlimited one starts there.
            dataset.createDimension(f"d{axis}", size or None)
        dataset.createVariable("data", "f8", tuple(f"d{axis}" for axis in range(len(shape))))

    preview = preview_netcdf(path)

    assert preview.shape == list(shape)
    assert preview.columns == [*(f"index_{axis}" for axis in range(len(shape))), "value"]
    assert (preview.rows, preview.total_rows, preview.truncated) == ([], 0, False)


def test_real_non_finite_values_are_named(tmp_path: Path) -> None:
    path = _write(tmp_path / "raw.nc", np.array([np.nan, np.inf, -np.inf, 0.0]), {})

    assert [row["value"] for row in preview_netcdf(path).rows] == ["nan", "inf", "-inf", 0.0]


def test_complex_non_finite_values_serialize_as_null(tmp_path: Path) -> None:
    path = _write(tmp_path / "raw.nc", np.array([complex(np.nan, 1), complex(np.inf, 2)]), {})

    assert json.loads(preview_netcdf(path).model_dump_json())["rows"] == [
        {"index_0": 0, "real": None, "imag": 1.0, "abs": None},
        {"index_0": 1, "real": None, "imag": 2.0, "abs": None},
    ]


@pytest.mark.parametrize("dtype", ["f8", "f4", "i4"])
def test_a_missing_value_is_nan_and_not_its_fill_value(tmp_path: Path, dtype: str) -> None:
    data = np.ma.array(np.arange(70).reshape(2, 35), mask=False, dtype=dtype)
    data[1, 2] = np.ma.masked

    values = [row["value"] for row in preview_netcdf(_write(tmp_path / "a.nc", data, {})).rows]

    assert values == [*range(37), "nan", *range(38, 50)]
    # One missing value makes every value of the preview a float.
    assert {type(value) for value in values} == {float, str}


def test_a_missing_value_beyond_the_preview_changes_nothing(tmp_path: Path) -> None:
    data = np.ma.array(np.arange(70), mask=False, dtype="i4")
    data[50] = np.ma.masked

    values = [row["value"] for row in preview_netcdf(_write(tmp_path / "a.nc", data, {})).rows]

    assert values == list(range(50))
    assert {type(value) for value in values} == {int}


def test_packed_values_are_unpacked(tmp_path: Path) -> None:
    path = tmp_path / "raw.nc"
    with Dataset(path, mode="w") as dataset:
        dataset.createDimension("x", 3)
        variable = dataset.createVariable("data", "i2", ("x",))
        variable.scale_factor, variable.add_offset = 0.5, 1.0
        variable[:] = np.array([1.0, 1.5, 4.0])

    assert [row["value"] for row in preview_netcdf(path).rows] == [1.0, 1.5, 4.0]


def test_an_unwritten_character_is_empty(tmp_path: Path) -> None:
    path = tmp_path / "raw.nc"
    with Dataset(path, mode="w") as dataset:
        dataset.createDimension("x", 3)
        variable = dataset.createVariable("data", "S1", ("x",))
        variable[0], variable[2] = b"a", b"c"

    assert [row["value"] for row in preview_netcdf(path).rows] == ["b'a'", "b''", "b'c'"]


def test_characters_with_an_encoding_are_not_joined_into_strings(tmp_path: Path) -> None:
    path = tmp_path / "raw.nc"
    with Dataset(path, mode="w") as dataset:
        _add_variable(dataset, "data", np.array([[b"a", b"b"], [b"c", b"d"]]))
        dataset["data"].setncattr("_Encoding", "ascii")

    values = [row["value"] for row in preview_netcdf(path).rows]

    assert values == ["b'a'", "b'b'", "b'c'", "b'd'"]


def test_text_in_a_compound_value_is_shown_as_text(tmp_path: Path) -> None:
    path = tmp_path / "raw.nc"
    record = np.dtype([("gain", "f8"), ("name", "S1", (4,))])
    with Dataset(path, mode="w") as dataset:
        dataset.createDimension("x", 1)
        datatype = dataset.createCompoundType(record, "record")
        variable = dataset.createVariable("data", datatype, ("x",))
        variable[:] = np.array([(0.5, b"ab")], dtype=[("gain", "f8"), ("name", "S4")])

    assert [row["value"] for row in preview_netcdf(path).rows] == ["(0.5, b'ab')"]


@pytest.mark.parametrize(("value", "expected"), [([1, 2, 3], "[1 2 3]"), ([], "[]")])
def test_a_variable_length_scalar_is_one_row(
    tmp_path: Path, value: list[int], expected: str
) -> None:
    path = tmp_path / "raw.nc"
    with Dataset(path, mode="w") as dataset:
        variable = dataset.createVariable("data", dataset.createVLType("i4", "list"), ())
        variable[...] = np.array(value, "i4")

    assert preview_netcdf(path).rows == [{"value": expected}]


def test_variable_length_values_can_differ_in_length(tmp_path: Path) -> None:
    path = tmp_path / "raw.nc"
    with Dataset(path, mode="w") as dataset:
        dataset.createDimension("x", 2)
        variable = dataset.createVariable("data", dataset.createVLType("i4", "list"), ("x",))
        variable[0], variable[1] = np.array([1, 2], "i4"), np.array([1, 2, 3], "i4")

    assert [row["value"] for row in preview_netcdf(path).rows] == ["[1 2]", "[1 2 3]"]


def test_without_a_variable_named_data_the_largest_is_shown(tmp_path: Path) -> None:
    path = tmp_path / "raw.nc"
    with Dataset(path, mode="w") as dataset:
        _add_variable(dataset, "small", np.array([1.0]))
        _add_variable(dataset, "large", np.array([2.0, 3.0]))

    assert [row["value"] for row in preview_netcdf(path).rows] == [2.0, 3.0]


# A float cannot hold 2**53 + 1.
@pytest.mark.parametrize("first", [1.5, 2**53 + 1])
def test_a_missing_axis_value_is_nan_and_the_others_are_unchanged(
    tmp_path: Path, first: float
) -> None:
    axis = np.ma.array([first, 2, 3], mask=[False, True, False])

    preview = preview_netcdf(_write(tmp_path / "raw.nc", np.arange(3.0), {"x": axis}))

    values = [row["x"] for row in preview.rows]
    assert values == [first, "nan", 3]
    assert [type(value) for value in values] == [type(first), str, type(first)]


def test_a_grid_axis_is_matched_by_its_flattened_values(tmp_path: Path) -> None:
    axes = {"grid": np.arange(6.0).reshape(2, 3)}

    preview = preview_netcdf(_write(tmp_path / "raw.nc", np.arange(6.0) * 10, axes))

    assert preview.rows[4] == {"grid": 4.0, "value": 40.0}


class _RecordingVariable:
    """A NetCDF variable that records how many elements each read returns."""

    def __init__(self, variable: Any, reads: list[int]) -> None:
        self._variable = variable
        self._reads = reads

    def __getattr__(self, name: str) -> Any:
        return getattr(self._variable, name)

    def __getitem__(self, key: Any) -> Any:
        values = self._variable[key]
        self._reads.append(int(np.size(values)))
        return values


@pytest.fixture
def recorded_reads(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[int]]:
    """The element count of every read ``preview_netcdf`` makes, by variable name."""
    reads: dict[str, list[int]] = {}

    @contextmanager
    def open_recording(path: Path, mode: Literal["r"]) -> Generator[SimpleNamespace]:
        with Dataset(path, mode=mode) as dataset:
            yield SimpleNamespace(
                ncattrs=dataset.ncattrs,
                getncattr=dataset.getncattr,
                variables={
                    name: _RecordingVariable(variable, reads.setdefault(name, []))
                    for name, variable in dataset.variables.items()
                },
            )

    monkeypatch.setattr(artifact_preview_service, "Dataset", open_recording)
    return reads


@pytest.mark.parametrize(
    ("shape", "data_reads"),
    [
        ((2_000_000,), [50]),
        ((20_000, 10_000), [50]),
        ((20_000, 1000, 20), [40, 10]),
        ((9000, 4, 3, 4), [48, 2]),
    ],
    ids=str,
)
def test_a_preview_reads_only_its_values_in_at_most_one_block_per_dimension(
    tmp_path: Path,
    recorded_reads: dict[str, list[int]],
    shape: tuple[int, ...],
    data_reads: list[int],
) -> None:
    path = tmp_path / "raw.nc"
    dimensions = tuple(f"d{axis}" for axis in range(len(shape)))
    with Dataset(path, mode="w") as dataset:
        for dimension, size in zip(dimensions, shape, strict=True):
            dataset.createDimension(dimension, size)
        # Nothing is written, so the file stays small however large the variable is.
        dataset.createVariable("data", "f8", dimensions, chunksizes=(1,) * len(shape))
        dataset.createVariable("axes_x", "f8", dimensions[:1])[:3] = [1.0, 2.0, 3.0]

    assert len(preview_netcdf(path).rows) == 50

    assert recorded_reads["data"] == data_reads
    assert len(recorded_reads["axes_x"]) == 1
    assert sum(recorded_reads["axes_x"]) <= 50


def _run_in_two_threads(function: Callable[[], object]) -> None:
    threads = [threading.Thread(target=function) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)


def test_two_previews_never_have_a_file_open_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    both_open = threading.Barrier(2)
    overlaps: list[bool] = []

    def open_probe(*_args: object, **_kwargs: object) -> NoReturn:
        """Wait for a second open file instead of reading, which would crash the process."""
        try:
            both_open.wait(0.2)
        except threading.BrokenBarrierError:
            overlaps.append(False)
        else:
            overlaps.append(True)
        raise ValueError("probe")

    def preview() -> None:
        with suppress(ValueError):
            preview_netcdf(tmp_path / "raw.nc")

    monkeypatch.setattr(artifact_preview_service, "Dataset", open_probe)

    _run_in_two_threads(preview)

    assert overlaps == [False, False]
