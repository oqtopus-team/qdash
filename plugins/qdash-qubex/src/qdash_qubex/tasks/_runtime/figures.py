"""Figure construction that cannot discard a task's analysis result."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, TypeVar

from qdash.plugin_sdk import TaskWarning, run_logger

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

logger = logging.getLogger(__name__)

FigureT = TypeVar("FigureT")

FIGURE_GENERATION_FAILED = "figure_generation_failed"
"""``TaskWarning`` code for figures a task could not build."""


def figure_generation_warning(task_name: str, qid: str, error: Exception) -> TaskWarning:
    """Describe a figure-building failure that leaves the analysis result in place."""
    return TaskWarning(
        code=FIGURE_GENERATION_FAILED,
        message=(
            f"{task_name} figures for qid={qid} could not be generated "
            f"({type(error).__name__}: {error}); the analysis result is kept"
        ),
    )


def build_figures(
    build: Callable[[], Iterable[FigureT]], *, task_name: str, qid: str
) -> tuple[list[FigureT], list[TaskWarning]]:
    """Build a task's figures, isolating plotting failures from its analysis.

    Call this after the outputs and validation error are computed. A failure in
    ``build`` is logged and returned as a ``figure_generation_failed`` warning with
    no figures, so the outputs are still validated and published.

    Returns
    -------
    tuple[list[FigureT], list[TaskWarning]]
        The figures, and the warning when they could not be built.

    """
    try:
        return list(build()), []
    except Exception as error:
        warning = figure_generation_warning(task_name, qid, error)
        run_logger(logger).warning(warning.message)
        logger.debug("Figure generation traceback for %s qid=%s", task_name, qid, exc_info=True)
        return [], [warning]


def missing_figures_warning(task_name: str, qid: str, missing: Sequence[str]) -> TaskWarning:
    """Report figures Qubex did not return, while the fit result is kept."""
    return TaskWarning(
        code=FIGURE_GENERATION_FAILED,
        message=(
            f"{task_name} figures for qid={qid} are missing from the Qubex result "
            f"({', '.join(missing)}); the analysis result is kept"
        ),
    )
