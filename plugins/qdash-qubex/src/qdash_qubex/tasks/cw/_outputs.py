"""Build accepted cw results without changing how incomplete estimates are stored."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.plugin_sdk import PostProcessResult

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    import plotly.graph_objs as go

    from qdash.plugin_sdk import TaskWarning
    from qdash_qubex.tasks.base import QubexTask


def accept_estimate(
    task: QubexTask,
    values: Mapping[str, float],
    *,
    figures: Sequence[go.Figure],
    warnings: Sequence[TaskWarning],
) -> PostProcessResult:
    """Accept ``values``, keeping every declared output when the estimate is incomplete.

    A complete estimate goes through ``accept``. ``accept`` would drop an output the
    estimate lacks, whereas these tasks have always returned every declared output,
    the missing ones at their declared default, so an incomplete estimate keeps that.
    """
    if set(task.output_parameters) <= set(values):
        return task.accept(outputs=values, figures=figures, warnings=warnings)
    return PostProcessResult(
        output_parameters=task.build_output_parameters(values),
        figures=list(figures),
        warnings=list(warnings),
    )
