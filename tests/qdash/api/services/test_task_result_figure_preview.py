"""Tests for resizing task result figures and caching the resized copies."""

import io
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, JpegImagePlugin

from qdash.api.lib.errors import NotFoundError
from qdash.api.services import task_result_figure_preview as figure_preview
from qdash.api.services.task_result_figure_preview import (
    FigurePreviewCache,
    RenderedFigure,
    etag_matches,
    open_figure,
    render_figure,
)


@pytest.fixture(autouse=True)
def _empty_cache() -> Iterator[None]:
    figure_preview.preview_cache.clear()
    yield
    figure_preview.preview_cache.clear()


@pytest.fixture
def calib_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))
    return tmp_path


def _decoded(figure: RenderedFigure) -> Image.Image:
    image = Image.open(io.BytesIO(figure.content))
    image.load()
    return image


@pytest.mark.parametrize(
    ("source", "expected"),
    [((1600, 1200), (192, 144)), ((1600, 400), (192, 48)), ((400, 1600), (36, 144))],
)
def test_thumbnail_fits_its_bounds_and_keeps_the_aspect_ratio(
    calib_data: Path, source: tuple[int, int], expected: tuple[int, int]
) -> None:
    Image.new("RGB", source, "red").save(calib_data / "f.png")

    rendered = render_figure(open_figure("f.png"), "thumbnail")

    assert rendered.media_type == "image/webp"
    assert _decoded(rendered).size == expected


def test_a_small_figure_is_not_enlarged(calib_data: Path) -> None:
    Image.new("RGB", (100, 50), "red").save(calib_data / "f.png")

    assert _decoded(render_figure(open_figure("f.png"), "preview")).size == (100, 50)


@pytest.mark.parametrize("mode", ["RGBA", "LA", "P", "L", "1"])
def test_every_color_mode_is_encoded(calib_data: Path, mode: str) -> None:
    Image.new(mode, (400, 300)).save(calib_data / "f.png")

    image = _decoded(render_figure(open_figure("f.png"), "thumbnail"))

    assert image.size == (192, 144)
    if mode in {"RGBA", "LA"}:
        assert image.convert("RGBA").getchannel("A").getextrema() == (0, 0)


@pytest.mark.parametrize("mode", ["RGB", "L", "CMYK"])
def test_a_jpeg_is_decoded_near_its_preview_size(
    calib_data: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    Image.new(mode, (3200, 2400)).save(calib_data / "f.jpg")
    decoded: list[tuple[int, int]] = []
    load = JpegImagePlugin.JpegImageFile.load

    def record(self: JpegImagePlugin.JpegImageFile) -> Any:
        decoded.append(self.size)
        return load(self)

    monkeypatch.setattr(JpegImagePlugin.JpegImageFile, "load", record)

    rendered = render_figure(open_figure("f.jpg"), "thumbnail")

    assert _decoded(rendered).size == (192, 144)
    assert decoded[0] == (400, 300)


def test_png_is_used_when_webp_cannot_be_encoded(
    calib_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Image.new("RGB", (400, 300)).save(calib_data / "f.png")
    save = Image.Image.save

    def without_webp(self: Image.Image, fp: Any, **options: Any) -> None:
        if options["format"] == "WEBP":
            raise KeyError("WEBP")
        save(self, fp, **options)

    monkeypatch.setattr(Image.Image, "save", without_webp)

    rendered = render_figure(open_figure("f.png"), "thumbnail")

    assert rendered.media_type == "image/png"
    assert _decoded(rendered).format == "PNG"


def test_a_resized_figure_is_reused_until_the_file_changes(calib_data: Path) -> None:
    path = calib_data / "f.png"
    Image.new("RGB", (400, 300), "red").save(path)
    first = render_figure(open_figure("f.png"), "thumbnail")

    assert render_figure(open_figure("f.png"), "thumbnail") is first

    before = open_figure("f.png")
    os.utime(path, ns=(before.mtime_ns, before.mtime_ns + 1_000_000_000))
    after = open_figure("f.png")

    assert after.etag("thumbnail") != before.etag("thumbnail")
    assert render_figure(after, "thumbnail") is not first


@pytest.mark.parametrize("content", [b"", b"not an image", b"GIF89a"])
def test_an_undecodable_figure_has_no_preview(calib_data: Path, content: bytes) -> None:
    (calib_data / "f.png").write_bytes(content)
    figure = open_figure("f.png")

    with pytest.raises(NotFoundError) as error:
        render_figure(figure, "thumbnail")

    assert str(calib_data) not in error.value.detail
    assert render_figure(figure, "full").content == content


def test_a_truncated_figure_has_no_preview(calib_data: Path) -> None:
    path = calib_data / "f.png"
    Image.effect_noise((400, 300), 80).save(path)
    path.write_bytes(path.read_bytes()[:2000])

    with pytest.raises(NotFoundError):
        render_figure(open_figure("f.png"), "thumbnail")


@pytest.mark.parametrize("stored", ["missing.png", "folder", "../f.png", "/etc/hosts"])
def test_open_figure_reports_every_unusable_path_alike(calib_data: Path, stored: str) -> None:
    (calib_data / "folder").mkdir()

    with pytest.raises(NotFoundError) as error:
        open_figure(stored)

    assert error.value.detail == "Figure file not found"


def _entry(size: int) -> RenderedFigure:
    return RenderedFigure(content=b"x" * size, media_type="image/webp")


def test_cache_drops_the_least_recently_used_entry_over_the_byte_budget() -> None:
    cache = FigurePreviewCache(max_bytes=10, max_entries=10)
    a, b, c = (("a", 0, 0, "full"), ("b", 0, 0, "full"), ("c", 0, 0, "full"))
    cache.put(a, _entry(4))
    cache.put(b, _entry(4))
    cache.get(a)

    cache.put(c, _entry(4))

    assert cache.get(b) is None
    assert cache.get(a) is not None
    assert cache.get(c) is not None


def test_cache_bounds_its_entry_count_and_skips_oversized_entries() -> None:
    cache = FigurePreviewCache(max_bytes=10, max_entries=1)
    a, b, c = (("a", 0, 0, "full"), ("b", 0, 0, "full"), ("c", 0, 0, "full"))
    cache.put(a, _entry(1))
    cache.put(b, _entry(1))
    cache.put(c, _entry(11))

    assert cache.get(a) is None
    assert cache.get(b) is not None
    assert cache.get(c) is None


def test_cache_does_not_count_a_replaced_entry_twice() -> None:
    cache = FigurePreviewCache(max_bytes=10, max_entries=10)
    a, b = (("a", 0, 0, "full"), ("b", 0, 0, "full"))
    for _ in range(3):
        cache.put(a, _entry(5))
    cache.put(b, _entry(5))

    assert cache.get(a) is not None
    assert cache.get(b) is not None


@pytest.mark.parametrize(
    ("header", "matches"),
    [
        (None, False),
        ("", False),
        ('W/"a"', True),
        ('"a"', True),
        ('"b", W/"a"', True),
        ("*", True),
        ('"b"', False),
    ],
)
def test_etag_matches_compares_weakly(header: str | None, matches: bool) -> None:
    assert etag_matches(header, 'W/"a"') is matches
