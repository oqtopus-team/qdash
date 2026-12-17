import numpy as np
import plotly.graph_objects as go

from qdash_qubex.analysis.spectroscopy import BareShiftBoundary
from qdash_qubex.analysis.spectroscopy.estimate_resonator_frequency import (
    Peak,
    PeakGroup,
    Resonance,
    create_marked_figure,
)

XS = [6.00 + 0.005 * i for i in range(20)]
YS = [-40.0 + 2.0 * i for i in range(10)]


def _heatmap() -> go.Figure:
    return go.Figure(go.Heatmap(x=XS, y=YS, z=np.zeros((len(YS), len(XS)))))


def _resonance(x: int) -> Resonance:
    return Resonance(
        high_power_peaks=PeakGroup([Peak(x, 8, 1.0), Peak(x + 1, 9, 1.0)]),
        low_power_peak=Peak(x + 3, 2, 1.0),
        complementary_peaks=[Peak(x + 2, 5, 0.5)],
    )


def _marked() -> go.Figure:
    return create_marked_figure(
        _heatmap(),
        [_resonance(2)],
        rejected_resonances=[_resonance(10)],
        local_boundaries=[BareShiftBoundary(-30.0, None, None)] * 2,
        optimal_powers=[-34.0, -34.0],
        minimum_usable_power=-38.0,
    )


def _markers(figure: go.Figure, symbol: str) -> list[go.Scatter]:
    return [trace for trace in figure.data[1:] if trace.marker.symbol == symbol]


def test_marked_figure_keeps_heatmap_and_draws_every_overlay() -> None:
    figure = _marked()

    assert isinstance(figure.data[0], go.Heatmap)
    for symbol in ("x", "circle-open", "diamond", "triangle-left", "star"):
        assert len(_markers(figure, symbol)) == 2, symbol


def test_marked_figure_overlays_are_small_and_translucent() -> None:
    figure = _marked()

    expected = {
        "x": (5, 0.55),
        "circle-open": (7, 0.85),
        "diamond": (5, 0.6),
        "triangle-left": (5, 0.75),
        "star": (8, 0.85),
    }
    for symbol, (size, opacity) in expected.items():
        for trace in _markers(figure, symbol):
            assert (trace.marker.size, trace.marker.opacity) == (size, opacity), symbol
    low_power = _markers(figure, "circle-open")[0]
    assert low_power.marker.line.width == 1.5
    star = _markers(figure, "star")[0]
    assert (star.marker.line.color, star.marker.line.width) == ("white", 0.8)


def test_marked_figure_resonance_lines_are_translucent_dashes() -> None:
    figure = _marked()

    vlines = [shape for shape in figure.layout.shapes if shape.x0 == shape.x1]
    assert [shape.line.color for shape in vlines] == ["red", "orange"]
    assert [shape.x0 for shape in vlines] == [XS[_resonance(2).x], XS[_resonance(10).x]]
    for shape in vlines:
        assert shape.line.dash == "dash"
        assert shape.line.width == 1
        assert shape.opacity == 0.5
    (hline,) = [shape for shape in figure.layout.shapes if shape.y0 == shape.y1]
    assert hline.line.color == "yellow"


def test_marked_figure_can_hide_high_power_peaks() -> None:
    figure = create_marked_figure(_heatmap(), [_resonance(2)], show_high_power_peaks=False)

    assert _markers(figure, "x") == []
    assert len(_markers(figure, "circle-open")) == 1
