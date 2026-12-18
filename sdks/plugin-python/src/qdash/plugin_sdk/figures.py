"""Figure contract that QDash reads when it saves a task's figures.

A task returns figures in :attr:`PostProcessResult.figures`. QDash saves each entry
according to its type, so a plugin does not need Plotly or an image renderer:

* a Plotly ``Figure`` or ``FigureWidget``: QDash saves its JSON and, when an image
  renderer (Kaleido and a browser) is available, a PNG;
* a :class:`FigureArtifact`: QDash writes the image (PNG, SVG, WebP, or JPEG) and the
  Plotly JSON it carries;
* a Plotly figure as a plain JSON mapping (``{"data": [...], "layout": {...}}``);
* PNG ``bytes``;
* a Matplotlib-like figure, meaning any object with a ``savefig`` method.

This module imports neither Plotly nor Matplotlib.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, TypeAlias

from qdash.plugin_sdk._freeze import freeze

__all__ = [
    "ALLOWED_FIGURE_ROLES",
    "FIGURE_IMAGE_FORMATS",
    "FIGURE_ROLE_META_KEY",
    "PNG_SIGNATURE",
    "FigureArtifact",
    "FigureLike",
    "figure_image_problem",
    "figure_role_suffix",
    "normalize_figure_role",
    "normalize_image_format",
    "set_figure_role",
]

FIGURE_ROLE_META_KEY = "qdash_figure_role"
ALLOWED_FIGURE_ROLES: frozenset[str] = frozenset({"raw", "marked"})
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
FIGURE_IMAGE_FORMATS: frozenset[str] = frozenset({"png", "svg", "webp", "jpg"})
"""Image formats a :class:`FigureArtifact` may carry; each is also the saved file's extension."""

_IMAGE_FORMAT_ALIASES = {"jpeg": "jpg"}
_JPEG_SIGNATURE = b"\xff\xd8\xff"
# An SVG document may open with an XML declaration, comments, or a doctype before <svg.
_SVG_SNIFF_CHARS = 4096

FigureLike: TypeAlias = Any
"""A figure QDash can save; see the module docstring for the accepted types."""


def normalize_figure_role(role: object) -> str:
    """Return the canonical role for ``role``, or ``""`` when it is not an allowed role."""
    if not isinstance(role, str):
        return ""
    normalized = role.strip().lower().replace(" ", "_")
    return normalized if normalized in ALLOWED_FIGURE_ROLES else ""


def normalize_image_format(image_format: object) -> str:
    """Return the canonical image format for ``image_format``, or ``""`` when unsupported.

    The comparison ignores case, surrounding whitespace, and a leading dot, and ``"jpeg"``
    becomes ``"jpg"``.
    """
    if not isinstance(image_format, str):
        return ""
    normalized = image_format.strip().lower().removeprefix(".")
    normalized = _IMAGE_FORMAT_ALIASES.get(normalized, normalized)
    return normalized if normalized in FIGURE_IMAGE_FORMATS else ""


def _looks_like_svg(data: bytes) -> bool:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    head = text[:_SVG_SNIFF_CHARS].lstrip()
    return head.startswith("<") and "<svg" in head


def _matches_image_format(data: bytes, image_format: str) -> bool:
    if image_format == "png":
        return data.startswith(PNG_SIGNATURE)
    if image_format == "jpg":
        return data.startswith(_JPEG_SIGNATURE)
    if image_format == "webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return _looks_like_svg(data)


def figure_image_problem(data: object, image_format: object) -> str | None:
    """Return why ``data`` is not a ``image_format`` image QDash can save, or ``None``.

    ``image_format`` must be one of :data:`FIGURE_IMAGE_FORMATS` (or ``"jpeg"``), and ``data``
    must be ``bytes`` that start like that format: the PNG, JPEG, or RIFF/WebP signature, or
    UTF-8 text with an ``<svg`` element for SVG.
    """
    normalized = normalize_image_format(image_format)
    if not normalized:
        allowed = ", ".join(sorted(FIGURE_IMAGE_FORMATS | set(_IMAGE_FORMAT_ALIASES)))
        return f"has unsupported image format {image_format!r}; expected one of: {allowed}"
    if not isinstance(data, bytes):
        return "has image data that is not bytes"
    if _matches_image_format(data, normalized):
        return None
    return f"has image data that is not {normalized.upper()} data"


@dataclass(frozen=True)
class FigureArtifact:
    """A pre-rendered figure that QDash saves without Plotly or an image renderer.

    Attributes
    ----------
    png_bytes : bytes | None
        Encoded PNG image. QDash writes it as the figure's PNG file.
    plotly_json : Mapping[str, Any] | None
        A JSON-serializable Plotly figure (``{"data": [...], "layout": {...}}``).
        QDash writes it as the figure's interactive JSON file. The artifact keeps a
        deep, read-only copy, so later changes to the caller's dict do not affect it.
    role : str | None
        Optional figure role (``"raw"`` or ``"marked"``), added to the file name.
    image_bytes : bytes | None
        Encoded image in ``image_format``. QDash writes it as the figure's image file with
        that format's extension. Use it instead of ``png_bytes``, not together with it.
    image_format : str | None
        Format of ``image_bytes``: ``"png"``, ``"svg"``, ``"webp"``, or ``"jpg"`` (``"jpeg"``
        is accepted and stored as ``"jpg"``). Required with ``image_bytes``. The bytes must
        match the format.

    At least one of ``png_bytes``, ``image_bytes``, and ``plotly_json`` is required. The
    ``from_png``, ``from_svg``, ``from_image``, and ``from_plotly_json`` constructors build
    the common cases.

    """

    png_bytes: bytes | None = None
    plotly_json: Mapping[str, Any] | None = field(default=None, hash=False)
    role: str | None = None
    image_bytes: bytes | None = None
    image_format: str | None = None

    def __post_init__(self) -> None:
        """Validate the payload and normalize the role and image format."""
        if self.png_bytes is None and self.plotly_json is None and self.image_bytes is None:
            msg = "FigureArtifact needs png_bytes or plotly_json (or image_bytes with image_format)"
            raise ValueError(msg)
        if self.png_bytes is not None:
            if not isinstance(self.png_bytes, bytes):
                msg = "FigureArtifact.png_bytes must be bytes"
                raise TypeError(msg)
            if not self.png_bytes.startswith(PNG_SIGNATURE):
                msg = "FigureArtifact.png_bytes is not PNG data"
                raise ValueError(msg)
        self._validate_image()
        if self.plotly_json is not None:
            if not isinstance(self.plotly_json, Mapping):
                msg = "FigureArtifact.plotly_json must be a mapping"
                raise TypeError(msg)
            object.__setattr__(self, "plotly_json", freeze(self.plotly_json))
        if self.role is not None:
            normalized = normalize_figure_role(self.role)
            if not normalized:
                allowed = ", ".join(sorted(ALLOWED_FIGURE_ROLES))
                msg = f"Unsupported figure role {self.role!r}; expected one of: {allowed}"
                raise ValueError(msg)
            object.__setattr__(self, "role", normalized)

    def _validate_image(self) -> None:
        if self.image_bytes is None:
            if self.image_format is not None:
                msg = "FigureArtifact.image_format needs image_bytes"
                raise ValueError(msg)
            return
        if self.png_bytes is not None:
            msg = "FigureArtifact takes png_bytes or image_bytes, not both"
            raise ValueError(msg)
        if not isinstance(self.image_bytes, bytes):
            msg = "FigureArtifact.image_bytes must be bytes"
            raise TypeError(msg)
        if self.image_format is None:
            msg = "FigureArtifact.image_bytes needs image_format"
            raise ValueError(msg)
        problem = figure_image_problem(self.image_bytes, self.image_format)
        if problem is not None:
            msg = f"FigureArtifact {problem}"
            raise ValueError(msg)
        object.__setattr__(self, "image_format", normalize_image_format(self.image_format))

    @classmethod
    def from_png(
        cls,
        png_bytes: bytes,
        *,
        role: str | None = None,
        plotly_json: Mapping[str, Any] | None = None,
    ) -> FigureArtifact:
        """Build an artifact from encoded PNG bytes, with optional Plotly JSON."""
        return cls(png_bytes=png_bytes, plotly_json=plotly_json, role=role)

    @classmethod
    def from_svg(
        cls,
        svg: bytes | str,
        *,
        role: str | None = None,
        plotly_json: Mapping[str, Any] | None = None,
    ) -> FigureArtifact:
        """Build an artifact from an SVG document, given as text or UTF-8 bytes.

        QDash serves the saved SVG as an image, so scripts it contains do not run.
        """
        data = svg.encode("utf-8") if isinstance(svg, str) else svg
        return cls(image_bytes=data, image_format="svg", plotly_json=plotly_json, role=role)

    @classmethod
    def from_image(
        cls,
        image_bytes: bytes,
        image_format: str,
        *,
        role: str | None = None,
        plotly_json: Mapping[str, Any] | None = None,
    ) -> FigureArtifact:
        """Build an artifact from encoded image bytes in ``image_format``.

        ``image_format`` is ``"png"``, ``"svg"``, ``"webp"``, ``"jpg"``, or ``"jpeg"``.
        """
        return cls(
            image_bytes=image_bytes,
            image_format=image_format,
            plotly_json=plotly_json,
            role=role,
        )

    @classmethod
    def from_plotly_json(
        cls, plotly_json: Mapping[str, Any], *, role: str | None = None
    ) -> FigureArtifact:
        """Build an artifact from a JSON-serializable Plotly figure."""
        return cls(plotly_json=plotly_json, role=role)


def _with_mapping_role(fig: Mapping[str, Any], role: str) -> dict[str, Any]:
    layout = fig.get("layout")
    next_layout = dict(layout) if isinstance(layout, Mapping) else {}
    meta = next_layout.get("meta")
    next_meta = dict(meta) if isinstance(meta, Mapping) else {}
    next_meta[FIGURE_ROLE_META_KEY] = role
    next_layout["meta"] = next_meta
    return {**fig, "layout": next_layout}


def _mapping_role(fig: Mapping[str, Any]) -> object:
    layout = fig.get("layout")
    if not isinstance(layout, Mapping):
        return None
    meta = layout.get("meta")
    if not isinstance(meta, Mapping):
        return None
    return meta.get(FIGURE_ROLE_META_KEY)


def set_figure_role(fig: Any, role: str) -> Any:
    """Annotate a figure with a stable artifact role and return the annotated figure.

    A Plotly figure is updated in place. A :class:`FigureArtifact` or a Plotly JSON
    mapping is not modified; use the returned copy.
    """
    if isinstance(fig, FigureArtifact):
        return dataclasses.replace(fig, role=role)
    if isinstance(fig, Mapping):
        return _with_mapping_role(fig, role)
    meta = getattr(getattr(fig, "layout", None), "meta", None)
    next_meta = dict(meta) if isinstance(meta, dict) else {}
    next_meta[FIGURE_ROLE_META_KEY] = role
    fig.update_layout(meta=next_meta)
    return fig


def figure_role_suffix(fig: Any) -> str:
    """Return a safe filename suffix from a figure's role metadata."""
    if isinstance(fig, FigureArtifact):
        if fig.role:
            return fig.role
        return normalize_figure_role(_mapping_role(fig.plotly_json or {}))
    if isinstance(fig, Mapping):
        return normalize_figure_role(_mapping_role(fig))

    meta = getattr(getattr(fig, "layout", None), "meta", None)
    if not isinstance(meta, dict):
        return ""
    return normalize_figure_role(meta.get(FIGURE_ROLE_META_KEY))
