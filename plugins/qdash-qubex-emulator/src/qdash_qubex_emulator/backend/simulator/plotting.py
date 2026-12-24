"""Plotly figure helpers for emulated Qubex experiment results."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping


def _display_if_interactive(figure: Any) -> None:
    try:
        from IPython import get_ipython
        from IPython.display import display
    except ImportError:
        return
    if get_ipython() is not None:
        display(figure)


def _make_figure(*, width: int | None = None, height: int | None = None) -> Any:
    try:
        import qubex.visualization as viz
    except ImportError:
        try:
            import plotly.graph_objects as go
        except ImportError:
            return None
        return go.Figure()
    return viz.make_figure(width=width, height=height)


def _show_figure(
    figure: Any,
    *,
    filename: str | None = None,
    width: int | None = None,
    height: int | None = None,
) -> None:
    try:
        import qubex.visualization as viz
    except ImportError:
        viz = None

    try:
        if viz is not None:
            figure.show(config=viz.get_config(filename=filename, width=width, height=height))
        else:
            figure.show()
    except Exception:  # noqa: S110 - no renderer available; fall back to inline display
        pass
    else:
        return
    _display_if_interactive(figure)


def _make_iq_scatter_figure(data: Mapping[str, Any], *, title: str | None = None) -> Any:
    try:
        import qubex.visualization as viz
    except ImportError:
        viz = None
    if viz is not None:
        figure = viz.make_iq_scatter_figure(data=data, title=title)
        if getattr(figure.layout.title, "text", None) is None:
            figure.update_layout(title=title or "I/Q plane")
        return figure

    try:
        import numpy as np
        import plotly.graph_objects as go
    except ImportError:
        return None

    colors = [
        (12, 93, 165, 0.8),
        (0, 185, 69, 0.8),
        (255, 149, 0, 0.8),
        (255, 44, 0, 0.8),
        (132, 91, 151, 0.8),
        (71, 71, 71, 0.8),
        (158, 158, 158, 0.8),
    ]
    figure = go.Figure()
    max_abs = 0.0
    for values in data.values():
        points = np.asarray(values, dtype=complex).reshape(-1)
        if points.size:
            max_abs = max(max_abs, float(np.max(np.abs(points))))
    if max_abs == 0.0:
        max_abs = 1.0
    axis_range = [-max_abs * 1.1, max_abs * 1.1]
    dtick = max_abs / 2
    for index, (target, values) in enumerate(data.items()):
        points = np.asarray(values, dtype=complex).reshape(-1)
        color = colors[index % len(colors)]
        figure.add_scatter(
            x=points.real,
            y=points.imag,
            mode="markers",
            name=target,
            text=target,
            marker={
                "size": 4,
                "color": f"rgba{color}",
            },
        )
    figure.update_layout(
        title=title or "I/Q plane",
        width=500,
        height=400,
        xaxis_title="In-phase (arb. units)",
        yaxis_title="Quadrature (arb. units)",
        margin={"l": 120, "r": 120},
        xaxis={
            "range": axis_range,
            "dtick": dtick,
            "tickformat": ".2g",
            "showticklabels": True,
            "zeroline": True,
            "zerolinecolor": "black",
            "showgrid": True,
        },
        yaxis={
            "range": axis_range,
            "scaleanchor": "x",
            "scaleratio": 1,
            "dtick": dtick,
            "tickformat": ".2g",
            "showticklabels": True,
            "zeroline": True,
            "zerolinecolor": "black",
            "showgrid": True,
        },
    )
    return figure


def _plot_iq_scatter(
    data: Mapping[str, Any],
    *,
    title: str | None = None,
    return_figure: bool = False,
) -> Any:
    figure = _make_iq_scatter_figure(data, title=title)
    if return_figure:
        return figure
    if figure is not None:
        _show_figure(figure, filename="plot_state_distribution")
    return None


def _plot_iq_series(
    *,
    target: str,
    x: Any,
    data: Any,
    title: str,
    xlabel: str,
    ylabel: str,
    filename: str,
    xaxis_type: str | None = None,
    yaxis_type: str | None = None,
    width: int | None = None,
    height: int | None = None,
    return_figure: bool = False,
    **_: Any,
) -> Any:
    try:
        import numpy as np
        import plotly.graph_objects as go
    except ImportError:
        return None

    values = np.asarray(data, dtype=complex)
    figure = _make_figure(width=width, height=height)
    if figure is None:
        return None
    figure.update_layout(
        title=title,
        xaxis_title=xlabel,
        yaxis_title=ylabel,
    )
    if xaxis_type is not None:
        figure.update_layout(xaxis_type=xaxis_type)
    if yaxis_type is not None:
        figure.update_layout(yaxis_type=yaxis_type)
    figure.add_trace(
        go.Scatter(
            mode="markers+lines",
            x=x,
            y=values.real,
            name="I",
        )
    )
    figure.add_trace(
        go.Scatter(
            mode="markers+lines",
            x=x,
            y=values.imag,
            name="Q",
        )
    )
    if return_figure:
        return figure
    _show_figure(figure, filename=f"{filename}_{target}", width=width, height=height)
    return None


def _plot_fit_series(
    *,
    target: str,
    x: Any,
    y: Any,
    fit_y: Any,
    title: str,
    xlabel: str,
    ylabel: str,
    filename: str,
    annotation: str | None = None,
    xaxis_type: str | None = None,
    yaxis_type: str | None = None,
    width: int | None = None,
    height: int | None = None,
    return_figure: bool = False,
    **_: Any,
) -> Any:
    try:
        import numpy as np
        import plotly.graph_objects as go
    except ImportError:
        return None

    x_values = np.asarray(x, dtype=float)
    y_values = np.asarray(y, dtype=float)
    fit_values = np.asarray(fit_y, dtype=float)
    x_plot = x_values * 1e-3
    figure = _make_figure(width=width, height=height)
    if figure is None:
        return None
    figure.add_trace(
        go.Scatter(
            x=x_plot,
            y=fit_values,
            mode="lines",
            name="Fit",
        )
    )
    figure.add_trace(
        go.Scatter(
            x=x_plot,
            y=y_values,
            mode="markers",
            name="Data",
        )
    )
    if annotation:
        figure.add_annotation(
            xref="paper",
            yref="paper",
            x=0.95,
            y=0.95,
            text=annotation,
            bgcolor="rgba(255, 255, 255, 0.8)",
            showarrow=False,
        )
    figure.update_layout(
        title=f"{title} : {target}",
        xaxis_title=xlabel,
        yaxis_title=ylabel,
    )
    if xaxis_type is not None:
        figure.update_layout(xaxis_type=xaxis_type)
    if yaxis_type is not None:
        figure.update_layout(yaxis_type=yaxis_type)
    if return_figure:
        return figure
    _show_figure(figure, filename=f"{filename}_{target}", width=width, height=height)
    return None


def _plot_amplitude_fit(
    *,
    target: str,
    x: Any,
    y: Any,
    fit_y: Any,
    title: str,
    annotation: str,
    calibrated: float,
) -> Any:
    """Measured points, the fitted curve and the chosen amplitude of a pulse calibration."""
    try:
        import numpy as np
        import plotly.graph_objects as go
    except ImportError:
        return None

    figure = _make_figure(width=None, height=None)
    if figure is None:
        return None
    x_values = np.asarray(x, dtype=float)
    figure.add_trace(
        go.Scatter(x=x_values, y=np.asarray(fit_y, dtype=float), mode="lines", name="Fit")
    )
    figure.add_trace(
        go.Scatter(x=x_values, y=np.asarray(y, dtype=float), mode="markers", name="Data")
    )
    figure.add_vline(x=calibrated, line_dash="dash", line_color="gray")
    # The signal peaks at the top centre and sits at -1 in both bottom corners, so the
    # top-left corner is the one place the label does not cover data.
    figure.add_annotation(
        xref="paper",
        yref="paper",
        x=0.02,
        y=0.95,
        xanchor="left",
        text=annotation,
        bgcolor="rgba(255, 255, 255, 0.8)",
        showarrow=False,
    )
    figure.update_layout(
        title=f"{title} : {target}",
        xaxis_title="Drive amplitude (a.u.)",
        yaxis_title="Normalized signal",
    )
    return figure


def _plot_normalized_series(
    *,
    target: str,
    x: Any,
    y: Any,
    title: str,
    xlabel: str,
    ylabel: str = "Normalized signal",
    filename: str,
    xaxis_type: str | None = None,
    yaxis_type: str | None = None,
    width: int | None = None,
    height: int | None = None,
    return_figure: bool = False,
    **_: Any,
) -> Any:
    try:
        import numpy as np
        import plotly.graph_objects as go
    except ImportError:
        return None

    figure = _make_figure(width=width, height=height)
    if figure is None:
        return None
    figure.add_trace(
        go.Scatter(
            mode="markers+lines",
            x=x,
            y=np.asarray(y, dtype=float),
        )
    )
    figure.update_layout(
        title=title,
        xaxis_title=xlabel,
        yaxis_title=ylabel,
    )
    if xaxis_type is not None:
        figure.update_layout(xaxis_type=xaxis_type)
    if yaxis_type is not None:
        figure.update_layout(yaxis_type=yaxis_type)
    figure.update_layout(yaxis_range=[-1.2, 1.2])
    if return_figure:
        return figure
    _show_figure(figure, filename=f"{filename}_{target}", width=width, height=height)
    return None
