"""Tests for resizing task result figures and caching the resized copies."""

import io
import logging
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, JpegImagePlugin

from qdash.api.lib.errors import NotFoundError
from qdash.api.services import task_result_figure_disk_cache as disk_cache_module
from qdash.api.services import task_result_figure_preview as figure_preview
from qdash.api.services.task_result_figure_disk_cache import (
    DEFAULT_MAX_BYTES,
    DiskFigurePreviewCache,
    get_disk_preview_cache,
)
from qdash.api.services.task_result_figure_preview import (
    FigurePreviewCache,
    RenderedFigure,
    etag_matches,
    open_figure,
    render_figure,
)


@pytest.fixture(autouse=True)
def _empty_cache(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("QDASH_FIGURE_PREVIEW_CACHE_DIR", raising=False)
    monkeypatch.delenv("QDASH_FIGURE_PREVIEW_CACHE_MAX_BYTES", raising=False)
    figure_preview.preview_cache.clear()
    disk_cache_module._cache_at.cache_clear()
    disk_cache_module._parse_max_bytes.cache_clear()
    disk_cache_module._warn_unusable_directory.cache_clear()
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


CACHE_DIR = ".figure-preview-cache"
ENVELOPE_BYTES = 16


@pytest.fixture
def resizes(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """The source of every resize Pillow runs."""
    calls: list[Path] = []
    resize = figure_preview._resize

    def record(path: Path, max_size: tuple[int, int]) -> RenderedFigure:
        calls.append(path)
        return resize(path, max_size)

    monkeypatch.setattr(figure_preview, "_resize", record)
    return calls


def _files(directory: Path) -> list[Path]:
    return sorted(path for path in directory.rglob("*") if path.is_file())


def _render_cold(name: str = "f.png", variant: figure_preview.FigureVariant = "thumbnail") -> Any:
    """Render as a restarted process does, with an empty memory cache."""
    figure_preview.preview_cache.clear()
    return render_figure(open_figure(name), variant)


@pytest.mark.parametrize("variant", ["thumbnail", "preview"])
def test_a_restarted_process_reads_the_resized_copy_from_disk(
    calib_data: Path, resizes: list[Path], variant: figure_preview.FigureVariant
) -> None:
    Image.new("RGB", (1600, 1200), "red").save(calib_data / "f.png")
    first = _render_cold(variant=variant)

    second = _render_cold(variant=variant)

    assert len(resizes) == 1
    assert second == first
    assert second is not first
    assert render_figure(open_figure("f.png"), variant) is second
    [stored] = _files(calib_data / CACHE_DIR)
    assert stored.name.endswith(".qdash-figprev.webp")
    assert stored.parent.name == stored.name[:2]
    assert stored.read_bytes()[ENVELOPE_BYTES:] == first.content


def test_each_variant_has_its_own_disk_entry(calib_data: Path) -> None:
    Image.new("RGB", (1600, 1200), "red").save(calib_data / "f.png")

    assert _decoded(_render_cold(variant="thumbnail")).size == (192, 144)
    assert _decoded(_render_cold(variant="preview")).size == (840, 630)
    assert _decoded(_render_cold(variant="thumbnail")).size == (192, 144)
    assert len(_files(calib_data / CACHE_DIR)) == 2


def test_a_png_fallback_is_read_back_as_png(
    calib_data: Path, monkeypatch: pytest.MonkeyPatch, resizes: list[Path]
) -> None:
    Image.new("RGB", (400, 300)).save(calib_data / "f.png")
    save = figure_preview._save

    def without_webp(image: Image.Image, image_format: str, **options: int) -> bytes:
        if image_format == "WEBP":
            raise KeyError("WEBP")
        return save(image, image_format, **options)

    monkeypatch.setattr(figure_preview, "_save", without_webp)
    first = _render_cold()

    assert _render_cold() == first
    assert first.media_type == "image/png"
    assert len(resizes) == 1
    assert [path.suffix for path in _files(calib_data / CACHE_DIR)] == [".png"]


@pytest.mark.parametrize("changed", ["mtime", "size"])
def test_a_changed_source_is_resized_again(
    calib_data: Path, resizes: list[Path], changed: str
) -> None:
    path = calib_data / "f.png"
    Image.new("RGB", (400, 300), "red").save(path)
    before = open_figure("f.png")
    _render_cold()

    if changed == "size":
        with path.open("ab") as file:
            file.write(b"trailing")
    mtime_ns = before.mtime_ns + (1 if changed == "mtime" else 0) * 1_000_000_000
    os.utime(path, ns=(mtime_ns, mtime_ns))
    after = open_figure("f.png")
    _render_cold()

    assert (after.mtime_ns != before.mtime_ns, after.size != before.size) == (
        changed == "mtime",
        changed == "size",
    )
    assert len(resizes) == 2


def test_the_disk_key_covers_the_encoder_settings(
    calib_data: Path, monkeypatch: pytest.MonkeyPatch, resizes: list[Path]
) -> None:
    Image.new("RGB", (400, 300), "red").save(calib_data / "f.png")
    _render_cold()

    monkeypatch.setattr(figure_preview, "_WEBP_QUALITY", 50)
    _render_cold()

    assert len(resizes) == 2


@pytest.mark.parametrize(
    "damage", ["empty", "truncated", "header only", "garbage", "without envelope", "extended"]
)
def test_a_damaged_disk_entry_is_replaced(
    calib_data: Path, resizes: list[Path], damage: str
) -> None:
    Image.effect_noise((400, 300), 80).save(calib_data / "f.png")
    first = _render_cold()
    [stored] = _files(calib_data / CACHE_DIR)
    intact = stored.read_bytes()
    contents = {
        "empty": b"",
        "truncated": intact[:-10],
        "header only": intact[:ENVELOPE_BYTES],
        "garbage": b"x" * 500,
        "without envelope": first.content,
        "extended": intact + b"x",
    }
    stored.write_bytes(contents[damage])

    assert _render_cold() == first
    assert len(resizes) == 2
    assert stored.read_bytes() == intact


@pytest.mark.parametrize("image_format", ["WEBP", "PNG"])
def test_a_flipped_bit_inside_valid_image_framing_is_detected(
    calib_data: Path, monkeypatch: pytest.MonkeyPatch, resizes: list[Path], image_format: str
) -> None:
    save = figure_preview._save

    def only(image: Image.Image, wanted: str, **options: int) -> bytes:
        if wanted != image_format:
            raise KeyError(wanted)
        return save(image, wanted, **options)

    monkeypatch.setattr(figure_preview, "_save", only)
    Image.effect_noise((400, 300), 80).save(calib_data / "f.png")
    first = _render_cold()
    [stored] = _files(calib_data / CACHE_DIR)
    intact = stored.read_bytes()
    damaged = bytearray(intact)
    damaged[len(damaged) // 2] ^= 0x01
    stored.write_bytes(damaged)
    # The image keeps its first and last bytes, and with them its container framing.
    assert damaged[ENVELOPE_BYTES:][:16] == first.content[:16]
    assert damaged[-16:] == first.content[-16:]

    assert _render_cold() == first
    assert len(resizes) == 2
    assert stored.read_bytes() == intact


def test_a_linked_shard_is_neither_read_nor_written(calib_data: Path, resizes: list[Path]) -> None:
    Image.new("RGB", (400, 300), "red").save(calib_data / "f.png")
    first = _render_cold()
    [stored] = _files(calib_data / CACHE_DIR)
    moved = calib_data / "moved"
    stored.parent.rename(moved)
    stored.parent.symlink_to(moved, target_is_directory=True)
    before = {path: path.stat().st_mtime_ns for path in _files(moved)}

    assert _render_cold() == first

    assert len(resizes) == 2
    assert {path: path.stat().st_mtime_ns for path in _files(moved)} == before


def test_a_linked_entry_is_replaced_without_touching_its_target(
    calib_data: Path, resizes: list[Path]
) -> None:
    Image.new("RGB", (400, 300), "red").save(calib_data / "f.png")
    first = _render_cold()
    [stored] = _files(calib_data / CACHE_DIR)
    target = calib_data / "target.webp"
    stored.rename(target)
    stored.symlink_to(target)
    before = target.stat().st_mtime_ns, target.read_bytes()

    assert _render_cold() == first

    assert len(resizes) == 2
    assert not stored.is_symlink()
    assert stored.is_file()
    assert (target.stat().st_mtime_ns, target.read_bytes()) == before


def test_an_unreadable_disk_entry_is_replaced(
    calib_data: Path, monkeypatch: pytest.MonkeyPatch, resizes: list[Path]
) -> None:
    Image.new("RGB", (400, 300), "red").save(calib_data / "f.png")
    first = _render_cold()
    [stored] = _files(calib_data / CACHE_DIR)
    path_open = Path.open

    def fail_to_read(self: Path, mode: str = "r", **options: Any) -> Any:
        if self == stored and mode == "rb":
            raise OSError("Input/output error")
        return path_open(self, mode, **options)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", fail_to_read)
        assert _render_cold() == first

    assert len(resizes) == 2
    assert _render_cold() == first
    assert len(resizes) == 2


def test_a_failed_write_leaves_no_file(
    calib_data: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    Image.new("RGB", (400, 300), "red").save(calib_data / "f.png")

    def disk_full(self: Path, target: Path) -> Path:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "replace", disk_full)

    with caplog.at_level(logging.WARNING):
        assert _decoded(_render_cold()).size == (192, 144)
        _render_cold()

    assert _files(calib_data / CACHE_DIR) == []
    assert caplog.text.count("Cannot write the figure preview cache") == 1


def test_concurrent_writers_and_readers_never_see_a_partial_entry(tmp_path: Path) -> None:
    cache = DiskFigurePreviewCache(tmp_path, max_bytes=DEFAULT_MAX_BYTES)
    figure = _webp(200_000)
    cache.put(_digest(0), figure)
    seen: list[RenderedFigure | None] = []

    def work() -> None:
        for _ in range(30):
            cache.put(_digest(0), figure)
            seen.append(cache.get(_digest(0)))

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(seen) == 240
    assert all(entry == figure for entry in seen)
    assert len(_files(tmp_path)) == 1


def _digest(index: int) -> str:
    return f"{index:064x}"


def _webp(size: int) -> RenderedFigure:
    """A figure whose cache file has ``size`` bytes."""
    return RenderedFigure(content=b"x" * (size - ENVELOPE_BYTES), media_type="image/webp")


def _age(directory: Path, index: int, seconds: float) -> None:
    then = time.time() - seconds
    [path] = directory.rglob(f"{_digest(index)}.*")
    os.utime(path, (then, then))


def test_disk_cache_evicts_the_oldest_entries_and_keeps_a_recently_read_one(
    tmp_path: Path,
) -> None:
    cache = DiskFigurePreviewCache(tmp_path, max_bytes=1000)
    for index in range(10):
        cache.put(_digest(index), _webp(100))
        _age(tmp_path, index, 1000 - index)
    assert len(_files(tmp_path)) == 10

    assert cache.get(_digest(0)) is not None
    cache.put(_digest(10), _webp(100))

    kept = {index for index in range(11) if cache.get(_digest(index)) is not None}
    assert kept == {0, *range(3, 11)}


def test_disk_cache_never_passes_its_limit_and_skips_oversized_entries(tmp_path: Path) -> None:
    cache = DiskFigurePreviewCache(tmp_path, max_bytes=1000)

    for index in range(50):
        cache.put(_digest(index), _webp(70))
        assert sum(path.stat().st_size for path in _files(tmp_path)) <= 1000

    cache.put(_digest(99), _webp(1001))
    assert cache.get(_digest(99)) is None
    assert cache.get(_digest(49)) is not None


def test_a_new_process_trims_what_earlier_ones_left(tmp_path: Path) -> None:
    earlier = DiskFigurePreviewCache(tmp_path, max_bytes=100_000)
    for index in range(20):
        earlier.put(_digest(index), _webp(100))
        _age(tmp_path, index, 1000 - index)

    DiskFigurePreviewCache(tmp_path, max_bytes=1000).put(_digest(20), _webp(20))

    assert sum(path.stat().st_size for path in _files(tmp_path)) <= 900


def test_a_write_during_a_sweep_does_not_leave_the_cache_over_its_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three entries land after a sweep has counted 900 of 1,000 bytes, making 1,200."""
    cache = DiskFigurePreviewCache(tmp_path, max_bytes=1000)
    for index in range(8):
        cache.put(_digest(index), _webp(100))
    sweep = cache._sweep
    sizes: list[int] = []

    def write_from_another_thread() -> None:
        for index in range(9, 12):
            cache.put(_digest(index), _webp(100))

    def sweep_then_write() -> int:
        left = sweep()
        if not sizes:
            writer = threading.Thread(target=write_from_another_thread)
            writer.start()
            writer.join(timeout=10)
        sizes.append(sum(path.stat().st_size for path in _files(tmp_path)))
        return left

    monkeypatch.setattr(cache, "_sweep", sweep_then_write)
    cache.put(_digest(8), _webp(100))

    assert sizes == [1200, 900]


def test_endless_writes_do_not_keep_one_request_sweeping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = DiskFigurePreviewCache(tmp_path, max_bytes=1000)
    sweep = cache._sweep
    passes: list[int] = []

    def sweep_then_write() -> int:
        left = sweep()
        passes.append(left)
        for index in range(11):
            cache.put(_digest(100 * len(passes) + index), _webp(100))
        return left

    with monkeypatch.context() as patch:
        patch.setattr(cache, "_sweep", sweep_then_write)
        cache.put(_digest(0), _webp(100))

    assert len(passes) == disk_cache_module._MAX_SWEEP_PASSES
    cache.put(_digest(1), _webp(20))
    assert sum(path.stat().st_size for path in _files(tmp_path)) <= 1000


@pytest.mark.parametrize(
    "digest",
    ["", "0" * 63, "0" * 65, "A" * 64, "0" * 64 + "\n", "../" + "0" * 61, "g" * 64],
)
def test_disk_cache_rejects_anything_but_a_sha256_digest(tmp_path: Path, digest: str) -> None:
    cache = DiskFigurePreviewCache(tmp_path / "cache", max_bytes=1000)

    with pytest.raises(ValueError, match="Not a figure preview digest"):
        cache.put(digest, _webp(100))
    with pytest.raises(ValueError, match="Not a figure preview digest"):
        cache.get(digest)

    assert list(tmp_path.iterdir()) == []


def test_a_sweep_removes_only_stale_temporary_files_and_cache_entries(tmp_path: Path) -> None:
    shard = tmp_path / "00"
    shard.mkdir()
    (tmp_path / "projects").mkdir()
    temp = f".qdash-figprev-tmp.{_digest(0)}.1.1."
    foreign = [
        tmp_path / "keep.png",
        tmp_path / "projects" / "keep.webp",
        shard / "keep.webp",
        shard / ".tmp.unrelated",
        shard / ".tmp.1.1.0123456789abcdef",
        shard / ".qdash-figprev-tmp.unrelated",
        shard / f"{temp}0123456789abcdef.bak",
        shard / f"{'a' * 64}.qdash-figprev.webp",
        shard / f"{_digest(0)}.webp",
        shard / f"{_digest(0)}.qdash-figprev.jpg",
    ]
    fresh, stale = shard / f"{temp}{'a' * 16}", shard / f"{temp}{'b' * 16}"
    for path in (*foreign, fresh, stale):
        path.write_bytes(b"x" * 5000)
        os.utime(path, (1, 1))
    os.utime(fresh)

    DiskFigurePreviewCache(tmp_path, max_bytes=100).put(_digest(1), _webp(50))

    assert not stale.exists()
    assert fresh.exists()
    assert all(path.exists() for path in foreign)


def test_a_frequent_reader_does_not_update_the_entry_on_every_hit(tmp_path: Path) -> None:
    cache = DiskFigurePreviewCache(tmp_path, max_bytes=1000)
    cache.put(_digest(0), _webp(100))
    [path] = _files(tmp_path)
    _age(tmp_path, 0, 10)
    recent = path.stat().st_mtime_ns

    cache.get(_digest(0))
    assert path.stat().st_mtime_ns == recent

    _age(tmp_path, 0, 3600)
    cache.get(_digest(0))
    assert time.time() - path.stat().st_mtime < 60


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_a_read_only_cache_directory_still_serves_figures(
    calib_data: Path, caplog: pytest.LogCaptureFixture, resizes: list[Path]
) -> None:
    Image.new("RGB", (400, 300), "red").save(calib_data / "f.png")
    cache_dir = calib_data / CACHE_DIR
    cache_dir.mkdir()
    cache_dir.chmod(0o500)
    try:
        with caplog.at_level(logging.WARNING):
            first = _render_cold()
            assert render_figure(open_figure("f.png"), "thumbnail") is first
            assert _render_cold() == first
    finally:
        cache_dir.chmod(0o700)

    assert len(resizes) == 2
    assert caplog.text.count("Cannot write the figure preview cache") == 1


@pytest.mark.parametrize("directory", ["blocked", "blocked/cache", "~no-such-user-qdash/cache"])
def test_an_unusable_cache_directory_still_serves_figures(
    calib_data: Path, monkeypatch: pytest.MonkeyPatch, directory: str
) -> None:
    Image.new("RGB", (400, 300), "red").save(calib_data / "f.png")
    (calib_data / "blocked").write_bytes(b"a file, not a directory")
    monkeypatch.setenv("QDASH_FIGURE_PREVIEW_CACHE_DIR", directory)

    assert _decoded(_render_cold()).size == (192, 144)
    assert (calib_data / "blocked").read_bytes() == b"a file, not a directory"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("QDASH_FIGURE_PREVIEW_CACHE_DIR", "off"),
        ("QDASH_FIGURE_PREVIEW_CACHE_DIR", " None "),
        ("QDASH_FIGURE_PREVIEW_CACHE_DIR", "0"),
        ("QDASH_FIGURE_PREVIEW_CACHE_MAX_BYTES", "0"),
        ("QDASH_FIGURE_PREVIEW_CACHE_MAX_BYTES", "-1"),
    ],
)
def test_the_disk_cache_can_be_turned_off(
    calib_data: Path,
    monkeypatch: pytest.MonkeyPatch,
    resizes: list[Path],
    name: str,
    value: str,
) -> None:
    Image.new("RGB", (400, 300), "red").save(calib_data / "f.png")
    monkeypatch.setenv(name, value)

    first = _render_cold()

    assert render_figure(open_figure("f.png"), "thumbnail") is first
    assert _render_cold() == first
    assert len(resizes) == 2
    assert _files(calib_data) == [calib_data / "f.png"]


def test_an_invalid_size_limit_falls_back_to_the_default(
    calib_data: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    default = get_disk_preview_cache()
    monkeypatch.setenv("QDASH_FIGURE_PREVIEW_CACHE_MAX_BYTES", "512MiB")

    with caplog.at_level(logging.WARNING):
        assert get_disk_preview_cache() is default
        assert get_disk_preview_cache() is default

    assert default is not None
    assert caplog.text.count("Ignoring invalid QDASH_FIGURE_PREVIEW_CACHE_MAX_BYTES") == 1


def test_a_configured_directory_replaces_the_default_one(
    calib_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Image.new("RGB", (400, 300), "red").save(calib_data / "f.png")
    monkeypatch.setenv("QDASH_FIGURE_PREVIEW_CACHE_DIR", str(calib_data / "elsewhere"))

    _render_cold()

    assert len(_files(calib_data / "elsewhere")) == 1
    assert not (calib_data / CACHE_DIR).exists()


@pytest.mark.parametrize("variant", ["thumbnail", "preview", "full"])
def test_an_svg_is_not_kept_on_disk(
    calib_data: Path, variant: figure_preview.FigureVariant
) -> None:
    (calib_data / "f.svg").write_bytes(b"<svg/>")

    assert _render_cold("f.svg", variant).content == b"<svg/>"
    assert not (calib_data / CACHE_DIR).exists()


def test_the_full_variant_is_not_kept_on_disk(calib_data: Path) -> None:
    Image.new("RGB", (400, 300), "red").save(calib_data / "f.png")

    assert _render_cold(variant="full").content == (calib_data / "f.png").read_bytes()
    assert not (calib_data / CACHE_DIR).exists()


def test_a_damaged_figure_is_not_kept_on_disk(calib_data: Path) -> None:
    (calib_data / "f.png").write_bytes(b"not an image")

    with pytest.raises(NotFoundError):
        _render_cold()

    assert not (calib_data / CACHE_DIR).exists()


@pytest.mark.parametrize("configured", [None, "elsewhere", "."])
def test_a_cache_file_is_never_opened_as_a_figure(
    calib_data: Path, monkeypatch: pytest.MonkeyPatch, configured: str | None
) -> None:
    Image.new("RGB", (400, 300), "red").save(calib_data / "f.png")
    if configured is not None:
        monkeypatch.setenv("QDASH_FIGURE_PREVIEW_CACHE_DIR", configured)
    _render_cold()
    [stored] = calib_data.rglob("*.webp")

    for path in (str(stored), str(stored.relative_to(calib_data))):
        with pytest.raises(NotFoundError):
            open_figure(path)
    assert open_figure("f.png").path.name == "f.png"
