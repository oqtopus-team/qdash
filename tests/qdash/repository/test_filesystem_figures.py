"""FilesystemCalibDataSaver.save_figures across every supported figure type."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import matplotlib as mpl

mpl.use("Agg")

import matplotlib.pyplot as plt
import numpy as np
import plotly.graph_objs as go
import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    PNG_SIGNATURE,
    FigureArtifact,
    RawDataFile,
    TaskWarning,
    set_figure_role,
)
from qdash.repository.filesystem import (
    FIGURE_PNG_EXPORT_FAILED,
    FIGURE_SAVE_FAILED,
    SKIP_FIGURE_PNG_EXPORT_ENV,
    FilesystemCalibDataSaver,
)

PNG = PNG_SIGNATURE + b"fake-png-body"


@pytest.fixture
def saver(tmp_path: Path) -> FilesystemCalibDataSaver:
    return FilesystemCalibDataSaver(str(tmp_path))


def _names(paths: list[str]) -> list[str]:
    return [Path(p).name for p in paths]


def test_empty_list_saves_nothing(saver: FilesystemCalibDataSaver) -> None:
    assert saver.save_figures([], "Task", "qubit", "0") == ([], [])


@pytest.mark.parametrize(
    "error",
    [
        ValueError("Image export using the 'kaleido' engine requires the kaleido package"),
        ImportError("No module named 'kaleido'"),
        OSError("Chrome binary not found"),
        RuntimeError("Kaleido subprocess exited"),
    ],
)
def test_plotly_png_failure_keeps_json(
    saver: FilesystemCalibDataSaver,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    def broken_write_image(self: go.Figure, file: str, *args: Any, **kwargs: Any) -> None:
        Path(file).write_bytes(b"partial")
        raise error

    monkeypatch.setattr(go.Figure, "write_image", broken_write_image)
    fig = set_figure_role(go.Figure(data=[go.Scatter(x=[1], y=[2])]), "raw")

    warnings: list[TaskWarning] = []
    with caplog.at_level(logging.WARNING, logger="qdash.repository.filesystem"):
        png_paths, json_paths = saver.save_figures(
            [fig], "CheckRabi", "qubit", "0", warnings=warnings
        )

    assert [w.code for w in warnings] == [FIGURE_PNG_EXPORT_FAILED]
    assert "saved as Plotly JSON only" in warnings[0].message
    assert type(error).__name__ in warnings[0].message
    assert png_paths == []
    assert _names(json_paths) == ["CheckRabi_0_raw_0.json"]
    assert json.loads(Path(json_paths[0]).read_text())["data"][0]["y"] == [2]
    assert not (Path(json_paths[0]).parent / "CheckRabi_0_raw_0.png").exists()
    assert "Skipped PNG export of CheckRabi_0_raw_0.png" in caplog.text
    assert type(error).__name__ in caplog.text


@pytest.mark.parametrize("written", [None, b"", b"<svg/>"])
def test_plotly_png_without_png_data_is_dropped(
    saver: FilesystemCalibDataSaver, monkeypatch: pytest.MonkeyPatch, written: bytes | None
) -> None:
    def write_image(self: go.Figure, file: str, *args: Any, **kwargs: Any) -> None:
        if written is not None:
            Path(file).write_bytes(written)

    monkeypatch.setattr(go.Figure, "write_image", write_image)

    png_paths, json_paths = saver.save_figures([go.Figure()], "Task", "global", "")

    assert png_paths == []
    assert _names(json_paths) == ["Task_0.json"]


def test_plotly_success_writes_png_and_json(
    saver: FilesystemCalibDataSaver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        go.Figure, "write_image", lambda self, file, *a, **k: Path(file).write_bytes(PNG)
    )

    png_paths, json_paths = saver.save_figures([go.Figure()], "Task", "qubit", "3")

    assert _names(png_paths) == ["Task_3_0.png"]
    assert _names(json_paths) == ["Task_3_0.json"]
    assert Path(png_paths[0]).read_bytes() == PNG


@pytest.mark.parametrize("value", ["1", "true", "YES", " On "])
def test_skip_png_export_env_writes_json_only(
    saver: FilesystemCalibDataSaver, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    def forbidden_write_image(self: go.Figure, file: str, *args: Any, **kwargs: Any) -> None:
        pytest.fail("write_image must not start Kaleido when PNG export is skipped")

    monkeypatch.setenv(SKIP_FIGURE_PNG_EXPORT_ENV, value)
    monkeypatch.setattr(go.Figure, "write_image", forbidden_write_image)

    warnings: list[TaskWarning] = []
    png_paths, json_paths = saver.save_figures(
        [go.Figure()], "Task", "qubit", "3", warnings=warnings
    )

    assert png_paths == []
    assert _names(json_paths) == ["Task_3_0.json"]
    assert warnings == []
    assert not (Path(json_paths[0]).parent / "Task_3_0.png").exists()


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off", "maybe"])
def test_png_export_runs_unless_env_is_truthy(
    saver: FilesystemCalibDataSaver, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv(SKIP_FIGURE_PNG_EXPORT_ENV, value)
    monkeypatch.setattr(
        go.Figure, "write_image", lambda self, file, *a, **k: Path(file).write_bytes(PNG)
    )

    png_paths, _ = saver.save_figures([go.Figure()], "Task", "qubit", "3")

    assert _names(png_paths) == ["Task_3_0.png"]


def test_figure_artifact_writes_png_and_json(saver: FilesystemCalibDataSaver) -> None:
    artifact = FigureArtifact(
        png_bytes=PNG, plotly_json={"data": [{"y": [1, 2]}], "layout": {}}, role="marked"
    )

    png_paths, json_paths = saver.save_figures([artifact], "CheckT1", "qubit", "1")

    assert _names(png_paths) == ["CheckT1_1_marked_0.png"]
    assert _names(json_paths) == ["CheckT1_1_marked_0.json"]
    assert Path(png_paths[0]).read_bytes() == PNG
    assert json.loads(Path(json_paths[0]).read_text()) == {"data": [{"y": [1, 2]}], "layout": {}}


def test_figure_artifact_detaches_numpy_arrays(saver: FilesystemCalibDataSaver) -> None:
    values = np.array([1.0, 2.0, 3.0])
    artifact = FigureArtifact(plotly_json={"data": [{"y": values, "x0": np.float64(0.5)}]})

    values[1] = 99.0
    assert artifact.plotly_json is not None
    trace: Any = artifact.plotly_json["data"][0]
    with pytest.raises(TypeError):
        trace["y"][1] = 99.0

    _, json_paths = saver.save_figures([artifact], "Task", "global", "")

    assert json.loads(Path(json_paths[0]).read_text()) == {
        "data": [{"y": [1.0, 2.0, 3.0], "x0": 0.5}]
    }


def test_figure_artifact_with_one_payload(saver: FilesystemCalibDataSaver) -> None:
    png_paths, json_paths = saver.save_figures(
        [FigureArtifact(png_bytes=PNG), FigureArtifact(plotly_json={"data": []})],
        "Task",
        "global",
        "",
    )

    assert _names(png_paths) == ["Task_0.png"]
    assert _names(json_paths) == ["Task_1.json"]


SVG = b'<svg xmlns="http://www.w3.org/2000/svg"></svg>'
WEBP = b"RIFF\x1a\x00\x00\x00WEBPVP8 body"
JPEG = b"\xff\xd8\xff\xe0JFIF"


def test_figure_artifact_images_keep_their_format(saver: FilesystemCalibDataSaver) -> None:
    figures = [
        FigureArtifact.from_svg(SVG, role="raw", plotly_json={"data": []}),
        FigureArtifact.from_image(WEBP, "webp"),
        FigureArtifact.from_image(JPEG, "jpeg", role="marked"),
        FigureArtifact.from_image(PNG, "png"),
        FigureArtifact(png_bytes=PNG),
    ]

    image_paths, json_paths = saver.save_figures(figures, "CheckRabi", "qubit", "2")

    assert _names(image_paths) == [
        "CheckRabi_2_raw_0.svg",
        "CheckRabi_2_1.webp",
        "CheckRabi_2_marked_2.jpg",
        "CheckRabi_2_3.png",
        "CheckRabi_2_4.png",
    ]
    assert _names(json_paths) == ["CheckRabi_2_raw_0.json"]
    assert [Path(p).read_bytes() for p in image_paths] == [SVG, WEBP, JPEG, PNG, PNG]
    assert all(Path(p).stat().st_mode & 0o777 == 0o644 for p in image_paths[:4])
    assert sorted(p.name for p in Path(image_paths[0]).parent.iterdir()) == sorted(
        _names(image_paths + json_paths)
    )


def test_figure_artifact_image_does_not_overwrite_an_existing_file(
    saver: FilesystemCalibDataSaver, tmp_path: Path
) -> None:
    fig_dir = tmp_path / "fig"
    fig_dir.mkdir()
    (fig_dir / "Task_0.svg").write_bytes(b"earlier")

    image_paths, _ = saver.save_figures([FigureArtifact.from_svg(SVG)], "Task", "global", "")

    assert _names(image_paths) == ["Task_0_1.svg"]
    assert (fig_dir / "Task_0.svg").read_bytes() == b"earlier"


def test_failed_image_write_leaves_no_file(
    saver: FilesystemCalibDataSaver, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_replace(self: Path, target: Path) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", failing_replace)

    warnings: list[TaskWarning] = []
    image_paths, json_paths = saver.save_figures(
        [FigureArtifact.from_image(WEBP, "webp"), PNG], "Task", "global", "", warnings=warnings
    )

    assert [w.code for w in warnings] == [FIGURE_SAVE_FAILED]
    assert "disk full" in warnings[0].message
    assert _names(image_paths) == ["Task_1.png"]
    assert json_paths == []
    assert sorted(p.name for p in (tmp_path / "fig").iterdir()) == ["Task_1.png"]


def test_raw_png_bytes(saver: FilesystemCalibDataSaver) -> None:
    png_paths, json_paths = saver.save_figures([PNG, bytearray(PNG)], "Task", "qubit", "0")

    assert _names(png_paths) == ["Task_0_0.png", "Task_0_1.png"]
    assert json_paths == []
    assert all(Path(p).read_bytes() == PNG for p in png_paths)


def test_non_png_bytes_are_skipped_with_warning(
    saver: FilesystemCalibDataSaver, tmp_path: Path
) -> None:
    warnings: list[TaskWarning] = []

    assert saver.save_figures([b"<svg/>"], "Task", "qubit", "0", warnings=warnings) == ([], [])

    assert [w.code for w in warnings] == [FIGURE_SAVE_FAILED]
    assert "not PNG data" in warnings[0].message
    assert list((tmp_path / "fig").iterdir()) == []


def test_plotly_json_mapping_is_strict_json(saver: FilesystemCalibDataSaver) -> None:
    fig = set_figure_role(
        {"data": [{"x": np.arange(3), "y": (np.float64(1.5), float("nan"), float("inf"))}]},
        "raw",
    )

    png_paths, json_paths = saver.save_figures([fig], "Task", "coupling", "0-1")

    assert png_paths == []
    assert _names(json_paths) == ["Task_0-1_raw_0.json"]
    saved = json.loads(Path(json_paths[0]).read_text())
    assert saved["data"] == [{"x": [0, 1, 2], "y": [1.5, None, None]}]
    assert saved["layout"]["meta"]["qdash_figure_role"] == "raw"


def test_matplotlib_figure_writes_png(saver: FilesystemCalibDataSaver) -> None:
    fig, ax = plt.subplots()
    ax.plot([0, 1], [1, 0])
    try:
        png_paths, json_paths = saver.save_figures([fig], "Task", "qubit", "0")
    finally:
        plt.close(fig)

    assert _names(png_paths) == ["Task_0_0.png"]
    assert json_paths == []
    assert Path(png_paths[0]).read_bytes().startswith(PNG_SIGNATURE)


def test_savefig_without_bbox_inches_falls_back(saver: FilesystemCalibDataSaver) -> None:
    class SimpleFigure:
        def savefig(self, fname: str, format: str) -> None:  # noqa: A002 - matches Matplotlib
            Path(fname).write_bytes(PNG)

    png_paths, _ = saver.save_figures([SimpleFigure()], "Task", "global", "")

    assert _names(png_paths) == ["Task_0.png"]


class _WritingFigure:
    """``savefig`` stand-in that writes ``data`` (nothing when ``None``), then raises ``error``."""

    def __init__(self, data: bytes | None, error: Exception | None = None) -> None:
        self.data = data
        self.error = error

    def savefig(self, fname: str, **kwargs: Any) -> None:
        if self.data is not None:
            Path(fname).write_bytes(self.data)
        if self.error is not None:
            raise self.error


@pytest.mark.parametrize("data", [None, b"", b"GIF89a"], ids=["missing", "empty", "not-png"])
def test_savefig_without_png_data_is_skipped(
    saver: FilesystemCalibDataSaver, tmp_path: Path, data: bytes | None
) -> None:
    warnings: list[TaskWarning] = []

    result = saver.save_figures([_WritingFigure(data)], "Task", "global", "", warnings=warnings)

    assert result == ([], [])
    assert [w.code for w in warnings] == [FIGURE_SAVE_FAILED]
    assert "wrote no PNG data to Task_0.png" in warnings[0].message
    assert list((tmp_path / "fig").iterdir()) == []


def test_savefig_error_removes_partial_file(
    saver: FilesystemCalibDataSaver, tmp_path: Path
) -> None:
    warnings: list[TaskWarning] = []

    result = saver.save_figures(
        [_WritingFigure(PNG_SIGNATURE, RuntimeError("render failed"))],
        "Task",
        "global",
        "",
        warnings=warnings,
    )

    assert result == ([], [])
    assert [w.code for w in warnings] == [FIGURE_SAVE_FAILED]
    assert "RuntimeError: render failed" in warnings[0].message
    assert list((tmp_path / "fig").iterdir()) == []


def test_unsupported_figure_type_is_skipped(saver: FilesystemCalibDataSaver) -> None:
    warnings: list[TaskWarning] = []

    assert saver.save_figures([object()], "Task", "qubit", "0", warnings=warnings) == ([], [])

    assert [w.code for w in warnings] == [FIGURE_SAVE_FAILED]
    assert "Unsupported figure type for Task: object" in warnings[0].message


def test_failures_without_a_sink_are_logged(
    saver: FilesystemCalibDataSaver, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="qdash.repository.filesystem"):
        png_paths, _ = saver.save_figures([object(), PNG], "Task", "qubit", "0")

    assert _names(png_paths) == ["Task_0_1.png"]
    assert "Skipped figure 0 of Task" in caplog.text


class _BrokenJsonFigure(go.Figure):
    """Plotly figure whose JSON serialization fails after writing a partial file."""

    @override
    def write_json(self, file: Any, *args: Any, **kwargs: Any) -> None:
        Path(file).write_text("{")
        msg = "Object of type Unserializable is not JSON serializable"
        raise TypeError(msg)


def test_one_failing_figure_keeps_the_others(
    saver: FilesystemCalibDataSaver, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        go.Figure, "write_image", lambda self, file, *a, **k: Path(file).write_bytes(PNG)
    )
    plt_fig, ax = plt.subplots()
    ax.plot([0, 1], [1, 0])
    figures = [
        FigureArtifact(png_bytes=PNG, plotly_json={"data": []}, role="marked"),
        _BrokenJsonFigure(),
        {"data": [{"y": [object()]}]},
        _WritingFigure(None, OSError("disk full")),
        plt_fig,
        set_figure_role(go.Figure(), "raw"),
    ]
    warnings: list[TaskWarning] = [TaskWarning(code="task_emitted", message="kept")]
    try:
        png_paths, json_paths = saver.save_figures(figures, "Task", "qubit", "0", warnings=warnings)
    finally:
        plt.close(plt_fig)

    assert _names(png_paths) == ["Task_0_marked_0.png", "Task_0_4.png", "Task_0_raw_5.png"]
    assert _names(json_paths) == ["Task_0_marked_0.json", "Task_0_raw_5.json"]
    assert sorted(p.name for p in (tmp_path / "fig").iterdir()) == sorted(
        _names(png_paths) + _names(json_paths)
    )
    assert [w.code for w in warnings] == ["task_emitted", *[FIGURE_SAVE_FAILED] * 3]
    assert "Figure 1 of Task" in warnings[1].message
    assert "not JSON serializable" in warnings[1].message
    assert "Figure 2 of Task" in warnings[2].message
    assert "Figure 3 of Task" in warnings[3].message
    assert "OSError: disk full" in warnings[3].message


def test_unwritable_figure_directory_skips_every_figure(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    saver = FilesystemCalibDataSaver(str(blocker))
    warnings: list[TaskWarning] = []

    result = saver.save_figures([PNG, {"data": []}], "Task", "qubit", "0", warnings=warnings)

    assert result == ([], [])
    assert [w.code for w in warnings] == [FIGURE_SAVE_FAILED]
    assert "2 figure(s) of Task were not saved" in warnings[0].message


def test_existing_files_are_not_overwritten(
    saver: FilesystemCalibDataSaver, tmp_path: Path
) -> None:
    artifact = FigureArtifact(png_bytes=PNG, plotly_json={"data": []})
    saver.save_figures([artifact], "Task", "qubit", "0")

    png_paths, json_paths = saver.save_figures([artifact], "Task", "qubit", "0")

    assert _names(png_paths) == ["Task_0_0_1.png"]
    assert _names(json_paths) == ["Task_0_0_1.json"]
    assert sorted(p.name for p in (tmp_path / "fig").iterdir()) == [
        "Task_0_0.json",
        "Task_0_0.png",
        "Task_0_0_1.json",
        "Task_0_0_1.png",
    ]


def test_mixed_figure_types_with_output_dir(
    saver: FilesystemCalibDataSaver, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        go.Figure, "write_image", lambda self, file, *a, **k: Path(file).write_bytes(PNG)
    )
    out = tmp_path / "custom"
    figures = [
        set_figure_role(go.Figure(), "raw"),
        FigureArtifact(png_bytes=PNG, role="marked"),
        {"data": []},
        PNG,
    ]

    png_paths, json_paths = saver.save_figures(figures, "Task", "qubit", "2", str(out))

    assert _names(png_paths) == ["Task_2_raw_0.png", "Task_2_marked_1.png", "Task_2_3.png"]
    assert _names(json_paths) == ["Task_2_raw_0.json", "Task_2_2.json"]
    assert all(Path(p).parent == out for p in png_paths + json_paths)


def test_failed_cleanup_keeps_the_warning_and_the_other_figures(
    saver: FilesystemCalibDataSaver,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    original_unlink = Path.unlink

    def guarded_unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name == "Task_0_0.png":
            msg = f"Permission denied: {self.name}"
            raise PermissionError(msg)
        original_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", guarded_unlink)
    warnings: list[TaskWarning] = []

    with caplog.at_level(logging.WARNING, logger="qdash.repository.filesystem"):
        png_paths, _ = saver.save_figures(
            [_WritingFigure(PNG_SIGNATURE, OSError("disk full")), PNG],
            "Task",
            "qubit",
            "0",
            warnings=warnings,
        )

    assert _names(png_paths) == ["Task_0_1.png"]
    assert [w.code for w in warnings] == [FIGURE_SAVE_FAILED]
    assert "OSError: disk full" in warnings[0].message
    assert "Could not remove partial figure file" in caplog.text


class _Matplotlib:
    def savefig(self, path: str, **_kwargs: object) -> None:
        Path(path).write_bytes(PNG)


class _Plotly:
    def write_json(self, path: str) -> None:
        Path(path).write_text("{}")

    def write_image(self, path: str) -> None:
        Path(path).write_bytes(PNG)


@pytest.mark.parametrize(
    "figure",
    [
        PNG,
        {"data": []},
        _Matplotlib(),
        _Plotly(),
        FigureArtifact(
            image_bytes=b"<svg xmlns='http://www.w3.org/2000/svg'/>", image_format="svg"
        ),
    ],
    ids=["png", "mapping", "savefig", "plotly", "svg"],
)
def test_a_figure_is_never_written_through_a_dangling_symlink(
    tmp_path: Path, figure: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(SKIP_FIGURE_PNG_EXPORT_ENV, raising=False)
    outside, fig_dir = tmp_path / "outside", tmp_path / "calib" / "fig"
    outside.mkdir()
    fig_dir.mkdir(parents=True)
    for extension in ("png", "json", "svg"):
        for suffix in ("", "_1"):
            link = fig_dir / f"Task_0_0{suffix}.{extension}"
            link.symlink_to(outside / link.name)

    png_paths, json_paths = FilesystemCalibDataSaver(str(tmp_path / "calib")).save_figures(
        [figure], "Task", "qubit", "0"
    )

    saved = [Path(path) for path in (*png_paths, *json_paths)]
    assert saved
    assert {path.stem for path in saved} == {"Task_0_0_2"}
    assert all(path.is_file() and not path.is_symlink() for path in saved)
    assert list(outside.iterdir()) == []


def test_a_figure_name_that_leaves_the_directory_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "calib" / "fig" / "Task_x").mkdir(parents=True)
    warnings: list[TaskWarning] = []

    saved = FilesystemCalibDataSaver(str(tmp_path / "calib")).save_figures(
        [PNG], "Task", "qubit", "x/../../../escaped", warnings=warnings
    )

    assert saved == ([], [])
    assert [warning.code for warning in warnings] == [FIGURE_SAVE_FAILED]
    assert not list(tmp_path.glob("escaped*"))


def test_raw_data_and_task_json_are_never_written_through_a_dangling_symlink(
    tmp_path: Path,
) -> None:
    outside, calib = tmp_path / "outside", tmp_path / "calib"
    for directory in (outside, calib / "raw_data", calib / "task"):
        directory.mkdir(parents=True)
    (calib / "raw_data" / "Task_0_raw_0.bin").symlink_to(outside / "raw.bin")
    (calib / "task" / "task-1.json").symlink_to(outside / "task.json")
    saver = FilesystemCalibDataSaver(str(calib))

    raw = saver.save_raw_data([RawDataFile(content=b"raw", extension="bin")], "Task", "qubit", "0")
    task_json = Path(saver.save_task_json("task-1", {"a": 1}))

    assert _names(raw) == ["Task_0_raw_0_1.bin"]
    assert json.loads(task_json.read_text()) == {"a": 1}
    assert not task_json.is_symlink()
    assert list(outside.iterdir()) == []
