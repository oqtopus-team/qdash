"""Size-bounded copies of task result figures, kept in bounded memory and disk caches."""

from __future__ import annotations

import hashlib
import io
import logging
import stat
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, TypeAlias

from PIL import Image

from qdash.api.lib.errors import NotFoundError
from qdash.api.lib.figure_media import (
    SVG_MEDIA_TYPE,
    figure_media_type,
    figure_security_headers,
)
from qdash.api.services.task_result_figure_disk_cache import (
    RenderedFigure,
    get_disk_preview_cache,
)
from qdash.common.config.path_resolver import (
    PathOutsideCalibData,
    resolve_served_calib_data_path,
)

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

FigureVariant: TypeAlias = Literal["thumbnail", "preview", "full"]

# Largest width and height of each resized variant; ``full`` is the stored file.
VARIANT_MAX_SIZES: dict[FigureVariant, tuple[int, int]] = {
    "thumbnail": (192, 144),
    "preview": (840, 630),
}
CACHE_MAX_BYTES = 128 * 1024 * 1024
CACHE_MAX_ENTRIES = 1024

# Part of every disk cache key: raise it when ``_resize`` or ``_encode`` changes its output in a
# way the other parts of the key do not show.
_DISK_CACHE_FORMAT_VERSION = 2

_WEBP_QUALITY = 80
# Pillow's default is 4. A faster method makes a figure this small only a little larger.
_WEBP_METHOD = 1
# Pillow picks a decoder from the file contents, so name the only ones a figure needs.
_RASTER_FORMATS = ("PNG", "JPEG", "WEBP")
# The figure of one URL can change while its task runs, so a browser revalidates it with the
# entity tag on every use. The response depends on who asks and for which project.
_CACHE_HEADERS = {
    "Cache-Control": "private, no-cache",
    "Vary": "Authorization, X-Project-Id",
    "X-Content-Type-Options": "nosniff",
}


@dataclass(frozen=True, slots=True)
class FigureFile:
    """A stored figure file, identified by its path and the version found on disk."""

    path: Path
    mtime_ns: int
    size: int

    def etag(self, variant: FigureVariant) -> str:
        """Return the weak entity tag of one variant of this version of the file."""
        return f'W/"{self.mtime_ns:x}-{self.size:x}-{variant}"'

    def response_headers(self, variant: FigureVariant) -> dict[str, str]:
        """Return the caching and security headers of a response with this variant."""
        return {
            **_CACHE_HEADERS,
            **figure_security_headers(self.path),
            "ETag": self.etag(variant),
        }


_CacheKey: TypeAlias = tuple[str, int, int, FigureVariant]


class FigurePreviewCache:
    """Thread-safe LRU cache bounded by the bytes and the number of its entries."""

    def __init__(self, *, max_bytes: int, max_entries: int) -> None:
        self._max_bytes = max_bytes
        self._max_entries = max_entries
        self._entries: OrderedDict[_CacheKey, RenderedFigure] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()

    def get(self, key: _CacheKey) -> RenderedFigure | None:
        """Return the entry and mark it as the most recently used one."""
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
            return entry

    def put(self, key: _CacheKey, figure: RenderedFigure) -> None:
        """Store an entry, dropping the least recently used ones that no longer fit."""
        if len(figure.content) > self._max_bytes:
            return
        with self._lock:
            replaced = self._entries.pop(key, None)
            if replaced is not None:
                self._bytes -= len(replaced.content)
            self._entries[key] = figure
            self._bytes += len(figure.content)
            while self._bytes > self._max_bytes or len(self._entries) > self._max_entries:
                _, evicted = self._entries.popitem(last=False)
                self._bytes -= len(evicted.content)

    def clear(self) -> None:
        """Drop every entry."""
        with self._lock:
            self._entries.clear()
            self._bytes = 0


preview_cache = FigurePreviewCache(max_bytes=CACHE_MAX_BYTES, max_entries=CACHE_MAX_ENTRIES)


def open_figure(stored_path: str) -> FigureFile:
    """Locate the figure file a task result lists.

    A path outside the calibration data tree is reported exactly like a missing file, and
    neither error names the path.
    """
    try:
        path = resolve_served_calib_data_path(stored_path)
        status = path.stat()
    except (PathOutsideCalibData, OSError) as err:
        raise NotFoundError("Figure file not found") from err
    if not stat.S_ISREG(status.st_mode):
        raise NotFoundError("Figure file not found")
    return FigureFile(path=path, mtime_ns=status.st_mtime_ns, size=status.st_size)


def render_figure(figure: FigureFile, variant: FigureVariant) -> RenderedFigure:
    """Return a figure at the size of ``variant``.

    ``full`` and SVG files are read from disk as stored. The caches hold only resized
    copies, so a few large originals cannot push out a page of thumbnails. A copy missing in
    memory is read from the disk cache, which outlives the process and is shared by the API
    workers, before the figure is resized again.
    """
    media_type = figure_media_type(figure.path)
    max_size = VARIANT_MAX_SIZES.get(variant)
    if max_size is None or media_type == SVG_MEDIA_TYPE:
        try:
            return RenderedFigure(content=figure.path.read_bytes(), media_type=media_type)
        except OSError as err:
            raise NotFoundError("Figure file not found") from err

    key = (str(figure.path), figure.mtime_ns, figure.size, variant)
    cached = preview_cache.get(key)
    if cached is not None:
        return cached

    disk_cache = get_disk_preview_cache()
    digest = _disk_cache_digest(figure, variant, max_size)
    if disk_cache is not None:
        stored = disk_cache.get(digest)
        if stored is not None:
            preview_cache.put(key, stored)
            return stored
    try:
        rendered = _resize(figure.path, max_size)
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as err:
        # Pillow reports a damaged or half-written file with any of these.
        logger.warning("Cannot render a %s of figure %s: %s", variant, figure.path, err)
        raise NotFoundError("Figure preview is not available") from err
    preview_cache.put(key, rendered)
    if disk_cache is not None:
        disk_cache.put(digest, rendered)
    return rendered


def _disk_cache_digest(
    figure: FigureFile, variant: FigureVariant, max_size: tuple[int, int]
) -> str:
    """Name a resized copy by everything its bytes depend on.

    Unlike the memory cache, the disk cache outlives a release that changes these settings.
    """
    parts = (
        _DISK_CACHE_FORMAT_VERSION,
        str(figure.path),
        figure.mtime_ns,
        figure.size,
        variant,
        *max_size,
        _WEBP_QUALITY,
        _WEBP_METHOD,
    )
    # repr() escapes the surrogates of a file name that is not valid UTF-8.
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def _resize(path: Path, max_size: tuple[int, int]) -> RenderedFigure:
    """Shrink an image to fit ``max_size``, keeping its aspect ratio; never enlarge it."""
    with Image.open(path, formats=_RASTER_FORMATS) as source:
        image: Image.Image = source
        if image.mode not in {"RGB", "RGBA"}:
            # Decode a JPEG near twice the wanted size, as ``thumbnail`` does by itself when no
            # conversion loads the image first; other formats ignore this.
            source.draft(None, (2 * max_size[0], 2 * max_size[1]))
            # Palette images cannot be resampled smoothly, and WebP stores only these modes.
            image = image.convert("RGBA" if image.has_transparency_data else "RGB")
        image.thumbnail(max_size, Image.Resampling.LANCZOS)
        return _encode(image)


def _encode(image: Image.Image) -> RenderedFigure:
    try:
        return RenderedFigure(
            content=_save(image, "WEBP", quality=_WEBP_QUALITY, method=_WEBP_METHOD),
            media_type="image/webp",
        )
    except (OSError, KeyError, ValueError) as err:  # KeyError: Pillow built without WebP
        logger.warning("Cannot encode a figure preview as WebP, using PNG: %r", err)
        return RenderedFigure(content=_save(image, "PNG"), media_type="image/png")


def _save(image: Image.Image, image_format: str, **options: int) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=image_format, **options)
    return buffer.getvalue()


def etag_matches(if_none_match: str | None, etag: str) -> bool:
    """Return whether an ``If-None-Match`` header covers ``etag``, by weak comparison."""
    if if_none_match is None:
        return False
    if if_none_match.strip() == "*":
        return True
    opaque = etag.removeprefix("W/")
    return any(tag.strip().removeprefix("W/") == opaque for tag in if_none_match.split(","))
