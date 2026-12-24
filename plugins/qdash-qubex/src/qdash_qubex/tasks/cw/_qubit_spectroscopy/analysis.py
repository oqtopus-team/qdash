"""f01 estimation from a CheckQubitSpectroscopy heatmap."""

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from qdash.plugin_sdk import TaskWarning, run_logger
from qdash_qubex.analysis.spectroscopy import (
    EstimateQubitFrequencyConfig,
    create_qubit_marked_figure,
    estimate_qubit_frequency_from_figure,
)
from qdash_qubex.tasks._runtime.figures import build_figures

if TYPE_CHECKING:
    import plotly.graph_objs as go

logger = logging.getLogger(__name__)

# An f01 peak at or below this quality level is reported as a low-quality result.
LOW_QUALITY_LEVEL = 2


@dataclass(frozen=True)
class F01Estimate:
    """The marked figure and f01 read from one spectroscopy heatmap."""

    marked_fig: "go.Figure | None"
    """The raw figure with detected frequencies annotated, or None when analysis failed."""
    frequency: float
    """Estimated f01 in GHz, or 0.0 when no f01 peak was found."""
    repr_db: float | None
    quality_level: int | None
    figure_warnings: tuple[TaskWarning, ...] = ()
    """Why the marked figure is missing although the analysis ran."""


def estimate_f01(
    raw_fig: "go.Figure",
    config: EstimateQubitFrequencyConfig,
    *,
    retry_with_trim: bool,
    qid: str,
) -> F01Estimate:
    """Estimate f01 (and log any f12 and anharmonicity) and mark them on a copy of ``raw_fig``.

    A failing analysis is logged and returns no marked figure and no f01, so the
    caller still publishes the raw figure. A failure drawing the marked figure keeps
    the estimate and is reported in ``figure_warnings``.
    """
    frequency = 0.0
    repr_db: float | None = None
    quality_level: int | None = None
    marked_fig = None
    figure_warnings: tuple[TaskWarning, ...] = ()
    try:
        freq_result = estimate_qubit_frequency_from_figure(
            raw_fig, config, retry_with_trim=retry_with_trim
        )
        marked_figures, warnings = build_figures(
            lambda: [create_qubit_marked_figure(raw_fig, freq_result)],
            task_name="CheckQubitSpectroscopy",
            qid=qid,
        )
        marked_fig = marked_figures[0] if marked_figures else None
        figure_warnings = tuple(warnings)
        if freq_result.f01 is not None:
            frequency = freq_result.f01.frequency
            repr_db = freq_result.f01.repr_db
            quality_level = freq_result.f01.quality_level

            # The run logger forwards these to the Prefect UI
            if quality_level <= LOW_QUALITY_LEVEL:
                run_logger(logger).warning(
                    f"Low quality qubit frequency for qid={qid}: "
                    f"f01={frequency:.6f} GHz (quality_level={quality_level}/5)"
                )
            else:
                run_logger(logger).info(
                    f"Estimated qubit frequency for qid={qid}: "
                    f"f01={frequency:.6f} GHz (quality_level={quality_level}/5)"
                )

            if freq_result.f12 is not None:
                run_logger(logger).info(
                    f"Estimated f12 frequency for qid={qid}: {freq_result.f12.frequency:.6f} GHz"
                )
                # The second peak is the two-photon f02/2 line: α = 2 * (f02/2 - f01)
                anharmonicity = freq_result.anharmonicity
                if anharmonicity is not None:
                    run_logger(logger).info(
                        f"Estimated anharmonicity for qid={qid}: "
                        f"{anharmonicity:.6f} GHz ({anharmonicity * 1000:.1f} MHz)"
                    )
        else:
            run_logger(logger).warning(
                f"Failed to detect qubit frequency for qid={qid}: no f01 peak found"
            )
    except Exception:
        logger.warning("Failed to estimate qubit frequency for qid=%s", qid, exc_info=True)
    return F01Estimate(marked_fig, frequency, repr_db, quality_level, figure_warnings)
