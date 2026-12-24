"""Figures of the ``demo_emulator`` tasks: Plotly JSON plus an SVG image, both standard library.

The SVG gives every result an image file without a plotting library or an image renderer;
the Plotly JSON is the interactive figure. Both titles say the data is synthetic.
"""

from __future__ import annotations

from typing import Any, Final
from xml.sax.saxutils import escape

from qdash.plugin_sdk import FigureArtifact

WIDTH: Final = 480
HEIGHT: Final = 320
MARGIN: Final = 48
WATERMARK: Final = "SYNTHETIC DEMO DATA"


def _scale(values: list[float], low_px: float, high_px: float) -> list[float]:
    low, high = min(values), max(values)
    span = high - low or 1.0
    return [low_px + (value - low) / span * (high_px - low_px) for value in values]


def line_svg(title: str, x: list[float], y: list[float], x_label: str, y_label: str) -> bytes:
    """A line chart of ``y`` against ``x`` as SVG, watermarked as synthetic demo data."""
    xs = _scale(x, MARGIN, WIDTH - MARGIN / 2)
    ys = _scale(y, HEIGHT - MARGIN, MARGIN)
    points = " ".join(f"{px:.1f},{py:.1f}" for px, py in zip(xs, ys, strict=True))
    bottom, right = HEIGHT - MARGIN, WIDTH - MARGIN / 2
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" '
        f'viewBox="0 0 {WIDTH} {HEIGHT}" font-family="sans-serif" font-size="12">'
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="white"/>'
        f'<text x="{WIDTH / 2}" y="{HEIGHT / 2}" text-anchor="middle" font-size="28" '
        f'fill="#d0d0d0" transform="rotate(-20 {WIDTH / 2} {HEIGHT / 2})">{WATERMARK}</text>'
        f'<rect x="{MARGIN}" y="{MARGIN}" width="{right - MARGIN}" height="{bottom - MARGIN}" '
        f'fill="none" stroke="#888"/>'
        f'<polyline points="{points}" fill="none" stroke="#1f77b4" stroke-width="1.5"/>'
        f'<text x="{WIDTH / 2}" y="24" text-anchor="middle" font-size="14">'
        f"{escape(title)} [{WATERMARK}]</text>"
        f'<text x="{WIDTH / 2}" y="{HEIGHT - 12}" text-anchor="middle">{escape(x_label)}</text>'
        f'<text x="14" y="{HEIGHT / 2}" text-anchor="middle" '
        f'transform="rotate(-90 14 {HEIGHT / 2})">{escape(y_label)}</text>'
        f'<text x="{MARGIN}" y="{bottom + 14}">{min(x):.4g}</text>'
        f'<text x="{right}" y="{bottom + 14}" text-anchor="end">{max(x):.4g}</text>'
        "</svg>"
    )
    return svg.encode("utf-8")


def plotly_line(
    title: str, x: list[float], y: list[float], x_label: str, y_label: str
) -> dict[str, Any]:
    """The same chart as a Plotly figure, as JSON."""
    return {
        "data": [{"type": "scatter", "mode": "lines+markers", "x": x, "y": y}],
        "layout": {
            "title": {"text": f"{title} [{WATERMARK}]"},
            "xaxis": {"title": {"text": x_label}},
            "yaxis": {"title": {"text": y_label}},
        },
    }


def synthetic_figure(
    title: str, x: list[float], y: list[float], x_label: str, y_label: str
) -> FigureArtifact:
    """A figure with an SVG image and Plotly JSON, both titled as synthetic demo data."""
    return FigureArtifact(
        image_bytes=line_svg(title, x, y, x_label, y_label),
        image_format="svg",
        plotly_json=plotly_line(title, x, y, x_label, y_label),
    )
