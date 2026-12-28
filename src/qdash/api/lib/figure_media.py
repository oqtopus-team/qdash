"""Media types and security headers of the figure files the API serves."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

SVG_MEDIA_TYPE = "image/svg+xml"

# Figure files a task can save, by extension. Anything else is served as PNG, as before.
_FIGURE_MEDIA_TYPES = {
    ".png": "image/png",
    ".svg": SVG_MEDIA_TYPE,
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}
# An SVG opened directly is a document that could run scripts; sandbox it.
_SVG_SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
    "X-Content-Type-Options": "nosniff",
}


def figure_media_type(path: Path) -> str:
    """Return the media type to serve the figure file ``path`` with."""
    return _FIGURE_MEDIA_TYPES.get(path.suffix.lower(), "image/png")


def figure_security_headers(path: Path) -> dict[str, str]:
    """Return the headers that keep an SVG figure from running scripts; none for the rest."""
    return dict(_SVG_SECURITY_HEADERS) if figure_media_type(path) == SVG_MEDIA_TYPE else {}
