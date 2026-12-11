"""Figure contract that QDash reads when it saves a task's figures.

A task returns figures in :attr:`PostProcessResult.figures`. QDash saves each entry
according to its type, so a plugin does not need Plotly or an image renderer:

* a Plotly ``Figure`` or ``FigureWidget``: QDash saves its JSON and, when an image
  renderer (Kaleido and a browser) is available, a PNG;
* a :class:`FigureArtifact`: QDash writes the PNG bytes and Plotly JSON it carries;
* a Plotly figure as a plain JSON mapping (``{"data": [...], "layout": {...}}``);
* PNG ``bytes``;
* a Matplotlib-like figure, meaning any object with a ``savefig`` method.

This module imports neither Plotly nor Matplotlib.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, TypeAlias

FIGURE_ROLE_META_KEY = "qdash_figure_role"
ALLOWED_FIGURE_ROLES = {"raw", "marked"}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

FigureLike: TypeAlias = Any
"""A figure QDash can save; see the module docstring for the accepted types."""


def _freeze(value: object) -> object:
    """Return a deep, read-only copy of JSON-like ``value``.

    Mappings become ``MappingProxyType`` and lists and tuples become tuples, recursively.
    Array-likes with ``tolist`` (such as NumPy arrays and scalars) are copied through
    ``tolist()`` so the caller's buffer is not shared, and ``bytearray`` becomes ``bytes``.
    """
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list | tuple):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, str | bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    tolist = getattr(value, "tolist", None)
    if callable(tolist):
        converted = tolist()
        if converted is not value:
            return _freeze(converted)
    return value


def normalize_figure_role(role: object) -> str:
    """Return the canonical role for ``role``, or ``""`` when it is not an allowed role."""
    if not isinstance(role, str):
        return ""
    normalized = role.strip().lower().replace(" ", "_")
    return normalized if normalized in ALLOWED_FIGURE_ROLES else ""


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

    At least one of ``png_bytes`` and ``plotly_json`` is required.

    """

    png_bytes: bytes | None = None
    plotly_json: Mapping[str, Any] | None = field(default=None, hash=False)
    role: str | None = None

    def __post_init__(self) -> None:
        """Validate the payload and normalize the role."""
        if self.png_bytes is None and self.plotly_json is None:
            msg = "FigureArtifact needs png_bytes or plotly_json"
            raise ValueError(msg)
        if self.png_bytes is not None:
            if not isinstance(self.png_bytes, bytes):
                msg = "FigureArtifact.png_bytes must be bytes"
                raise TypeError(msg)
            if not self.png_bytes.startswith(PNG_SIGNATURE):
                msg = "FigureArtifact.png_bytes is not PNG data"
                raise ValueError(msg)
        if self.plotly_json is not None:
            if not isinstance(self.plotly_json, Mapping):
                msg = "FigureArtifact.plotly_json must be a mapping"
                raise TypeError(msg)
            object.__setattr__(self, "plotly_json", _freeze(self.plotly_json))
        if self.role is not None:
            normalized = normalize_figure_role(self.role)
            if not normalized:
                allowed = ", ".join(sorted(ALLOWED_FIGURE_ROLES))
                msg = f"Unsupported figure role {self.role!r}; expected one of: {allowed}"
                raise ValueError(msg)
            object.__setattr__(self, "role", normalized)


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
