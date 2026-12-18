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

from qdash.plugin_sdk import PNG_SIGNATURE, FigureArtifact, set_figure_role
from qdash.repository.filesystem import FilesystemCalibDataSaver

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

    with caplog.at_level(logging.WARNING, logger="qdash.repository.filesystem"):
        png_paths, json_paths = saver.save_figures([fig], "CheckRabi", "qubit", "0")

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

    with pytest.raises(OSError, match="disk full"):
        saver.save_figures([FigureArtifact.from_image(WEBP, "webp")], "Task", "global", "")

    assert list((tmp_path / "fig").iterdir()) == []


def test_raw_png_bytes(saver: FilesystemCalibDataSaver) -> None:
    png_paths, json_paths = saver.save_figures([PNG, bytearray(PNG)], "Task", "qubit", "0")

    assert _names(png_paths) == ["Task_0_0.png", "Task_0_1.png"]
    assert json_paths == []
    assert all(Path(p).read_bytes() == PNG for p in png_paths)


def test_non_png_bytes_are_rejected(saver: FilesystemCalibDataSaver) -> None:
    with pytest.raises(ValueError, match="not PNG data"):
        saver.save_figures([b"<svg/>"], "Task", "qubit", "0")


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
def test_savefig_without_png_data_is_rejected(
    saver: FilesystemCalibDataSaver, tmp_path: Path, data: bytes | None
) -> None:
    with pytest.raises(ValueError, match=r"wrote no PNG data to Task_0\.png"):
        saver.save_figures([_WritingFigure(data)], "Task", "global", "")

    assert list((tmp_path / "fig").iterdir()) == []


def test_savefig_error_removes_partial_file(
    saver: FilesystemCalibDataSaver, tmp_path: Path
) -> None:
    with pytest.raises(RuntimeError, match="render failed"):
        saver.save_figures(
            [_WritingFigure(PNG_SIGNATURE, RuntimeError("render failed"))], "Task", "global", ""
        )

    assert list((tmp_path / "fig").iterdir()) == []


def test_unsupported_figure_type_is_rejected(saver: FilesystemCalibDataSaver) -> None:
    with pytest.raises(TypeError, match="Unsupported figure type for Task: object"):
        saver.save_figures([object()], "Task", "qubit", "0")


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
