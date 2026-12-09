"""Service that re-runs spectroscopy analysis on previously stored task results.

This is the preview-only first slice: load the original (raw) Plotly figure
that the workflow saved, re-run the resonator/qubit frequency estimator with new
parameters, and return the marked figure plus the same seed outputs the workflow
task would publish. Optionally the marked figure is also rendered to PNG for
image-based evaluation. The DB is not mutated.

The figure loading, inline-figure validation, and stored-parameter helpers live in this
package's modules. ``ReanalysisService`` reaches the loaders and config builders through
static hooks, so a test can replace one on the class.
"""

from __future__ import annotations

import base64
import logging
import math
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from qdash.analysis.spectroscopy import (
    compute_coarse_control_amplitude,
    create_bare_shift_boundary_estimator,
    create_marked_figure,
    estimate_and_mark_qubit_figure,
    estimate_resonator_frequency_from_figure,
    mark_coarse_control_amplitude,
    remove_known_false_spikes_from_figure,
)
from qdash.api.schemas.reanalysis import (
    ReanalyzeOutputParameter,
    ReanalyzeQubitSpectroscopyParams,
    ReanalyzeResonatorSpectroscopyParams,
    ReanalyzeResponse,
)
from qdash.api.services.reanalysis import (
    inline_figure,
    resonator_assignment,
    source_loader,
    stored_params,
)
from qdash.api.services.reanalysis.source_loader import ReanalysisSource
from qdash.common.units import convert_unit
from qdash.plugin_sdk import Unit

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

    import plotly.graph_objs as go

    from qdash.analysis.spectroscopy import (
        EstimateQubitFrequencyConfig,
        EstimateResonatorFrequencyConfig,
    )
    from qdash.repository.task_result_history import TaskResultHistoryRecord

logger = logging.getLogger(__name__)

RESONATOR_TASK_NAME = "CheckResonatorSpectroscopy"
QUBIT_TASK_NAME = "CheckQubitSpectroscopy"
PNG_MEDIA_TYPE = "image/png"
PREVIEW_IMAGE_ERROR = "Preview image rendering failed."
INVALID_PARAMETERS_ERROR = "Invalid analysis configuration parameters."


def _invalid_parameters(task_name: str, cause: Exception) -> HTTPException:
    """HTTP 422 for an analysis configuration that cannot be built.

    The cause can quote stored run-parameter values, so it is logged, not returned.
    """
    logger.warning("Invalid %s analysis configuration", task_name, exc_info=cause)
    return HTTPException(status_code=422, detail=INVALID_PARAMETERS_ERROR)


@contextmanager
def _analysis_errors(source: ReanalysisSource) -> Generator[None, None, None]:
    """Report an analysis that cannot run on an inline figure as HTTP 422.

    The estimators raise ``ValueError`` and similar on degenerate grids. For a
    caller's figure that is a bad request; the cause is logged, not returned.
    Errors on stored results keep propagating as before.
    """
    try:
        yield
    except HTTPException:
        raise
    except (ValueError, IndexError, ZeroDivisionError) as exc:
        if source.task_id is not None:
            raise
        logger.warning("Reanalysis of an inline %s figure failed", source.task_name, exc_info=True)
        raise HTTPException(
            status_code=422,
            detail=(
                "Invalid inline figure: the analysis could not run on this heatmap, "
                "for example because it has too few points or no usable signal."
            ),
        ) from exc


class ReanalysisService:
    """Re-execute spectroscopy analyses against stored task results (preview only)."""

    def reanalyze_resonator_spectroscopy(
        self,
        *,
        project_id: str,
        chip_id: str,
        qid: str,
        params: ReanalyzeResonatorSpectroscopyParams,
        source_task_id: str | None = None,
        figure: dict[str, Any] | None = None,
        include_image: bool = False,
    ) -> ReanalyzeResponse:
        """Re-run resonator-spectroscopy analysis with the given overrides.

        Mirrors ``CheckResonatorSpectroscopy.postprocess``: known instrument spikes
        are removed, the bare-shift boundary is estimated, and the optimal readout
        power and amplitude are derived for the requested qubit.
        """
        source = self._resolve_source(
            project_id=project_id,
            chip_id=chip_id,
            qid=qid,
            task_name=RESONATOR_TASK_NAME,
            source_task_id=source_task_id,
            figure=figure,
        )
        with _analysis_errors(source):
            return self._analyze_resonator(source, qid, params, include_image=include_image)

    def _analyze_resonator(
        self,
        source: ReanalysisSource,
        qid: str,
        params: ReanalyzeResonatorSpectroscopyParams,
        *,
        include_image: bool,
    ) -> ReanalyzeResponse:
        run_parameters = source.run_parameters
        try:
            config = self._build_resonator_config(params, run_parameters)
        except ValueError as exc:
            raise _invalid_parameters(source.task_name, exc) from exc

        denoised_fig = remove_known_false_spikes_from_figure(source.raw_figure)
        # Partial-MUX slot guessing compares the resonances with the measured sweep's
        # bounds, so it keeps the whole sweep's frequencies when a window is cut.
        scan_xs = list(denoised_fig.data[0].x)
        # The spike ranges depend on the whole sweep's band, so the window is cut afterwards.
        analysis_fig = inline_figure.apply_frequency_window(
            denoised_fig, params.frequency_min, params.frequency_max
        )
        window_trims_sweep = len(analysis_fig.data[0].x) < len(scan_xs)

        # Older results stored analysis settings as run parameters. Newer results use
        # the task's internal analysis default when no explicit reanalysis override exists.
        estimator_type = params.bare_shift_estimator_type or stored_params.stored_value(
            run_parameters, "bare_shift_estimator_type", default="high_frequency_strength"
        )
        if estimator_type and estimator_type != "config":
            strength_limit = params.bare_shift_strength_limit
            if strength_limit is None:
                stored_limit = stored_params.stored_value(
                    run_parameters, "bare_shift_strength_limit", default=4.0
                )
                strength_limit = float(stored_limit) if stored_limit is not None else 4.0
            estimator = create_bare_shift_boundary_estimator(
                type=estimator_type, args={"strength_limit": strength_limit}
            )
            trace = analysis_fig.data[0]
            boundary = estimator.estimate_bare_shift_boundary(
                list(trace.x), list(trace.y), list(trace.z)
            )
            config = config.with_boundary(boundary)

        resonances, rejected, frequencies = estimate_resonator_frequency_from_figure(
            analysis_fig, config
        )

        trace = analysis_fig.data[0]
        local_boundaries, optimal_powers = resonator_assignment.estimate_resonator_powers(
            qid, list(trace.y), list(trace.z), config, resonances, rejected
        )
        # Boundaries cover the selected resonances followed by the rejected ones;
        # optimal powers cover the selected ones, which come first.
        marked_fig = create_marked_figure(
            analysis_fig,
            resonances,
            rejected_resonances=rejected,
            local_boundaries=local_boundaries,
            optimal_powers=optimal_powers,
        )

        assignment_order = self._pick_resonator_assignment_order(params, run_parameters)
        resonance_index = resonator_assignment.resonance_index_for_qid(
            qid,
            scan_xs,
            frequencies,
            assignment_order=assignment_order,
            marked_fig=marked_fig,
            guess_partial_mux=not window_trims_sweep,
        )
        readout_frequency = (
            float(frequencies[resonance_index]) if resonance_index is not None else 0.0
        )
        outputs = [
            ReanalyzeOutputParameter(name="readout_frequency", value=readout_frequency, unit="GHz")
        ]
        if (
            resonance_index is not None
            and optimal_powers is not None
            and resonance_index < len(optimal_powers)
        ):
            optimal_power = float(optimal_powers[resonance_index])
            outputs.append(
                ReanalyzeOutputParameter(name="optimal_power", value=optimal_power, unit="dB")
            )
            outputs.append(
                ReanalyzeOutputParameter(
                    name="readout_amplitude",
                    value=float(10 ** (optimal_power / 20)),
                    unit="a.u.",
                )
            )
        return self._build_response(source, qid, marked_fig, outputs, include_image=include_image)

    def reanalyze_qubit_spectroscopy(
        self,
        *,
        project_id: str,
        chip_id: str,
        qid: str,
        params: ReanalyzeQubitSpectroscopyParams,
        source_task_id: str | None = None,
        figure: dict[str, Any] | None = None,
        include_image: bool = False,
    ) -> ReanalyzeResponse:
        """Re-run qubit-spectroscopy analysis with the given overrides.

        Mirrors ``CheckQubitSpectroscopy.postprocess``: besides the f01 estimate it
        returns the ``coarse_qubit_frequency`` and ``coarse_control_amplitude``
        seeds and draws the coarse amplitude on the marked figure.
        ``qubit_frequency`` is kept as an alias of the coarse f01 for existing
        callers.
        """
        source = self._resolve_source(
            project_id=project_id,
            chip_id=chip_id,
            qid=qid,
            task_name=QUBIT_TASK_NAME,
            source_task_id=source_task_id,
            figure=figure,
        )
        with _analysis_errors(source):
            return self._analyze_qubit(source, qid, params, include_image=include_image)

    def _analyze_qubit(
        self,
        source: ReanalysisSource,
        qid: str,
        params: ReanalyzeQubitSpectroscopyParams,
        *,
        include_image: bool,
    ) -> ReanalyzeResponse:
        try:
            config = self._build_qubit_config(params, source.run_parameters)
        except ValueError as exc:
            raise _invalid_parameters(source.task_name, exc) from exc

        analysis_fig = inline_figure.apply_frequency_window(
            source.raw_figure, params.frequency_min, params.frequency_max
        )
        analysis_fig = inline_figure.drop_rows_from_top_power(analysis_fig, config.top_power)
        marked_fig, freq_result = estimate_and_mark_qubit_figure(
            analysis_fig, config, retry_with_trim=bool(params.retry_with_trim)
        )

        outputs: list[ReanalyzeOutputParameter] = []
        if freq_result.f01 is not None:
            f01_frequency = float(freq_result.f01.frequency)
            repr_db = float(freq_result.f01.repr_db)
            coarse_control_amplitude, marker_db = compute_coarse_control_amplitude(repr_db)
            mark_coarse_control_amplitude(marked_fig, coarse_control_amplitude, marker_db)
            outputs.extend(
                [
                    ReanalyzeOutputParameter(
                        name="qubit_frequency", value=f01_frequency, unit="GHz"
                    ),
                    ReanalyzeOutputParameter(
                        name="coarse_qubit_frequency", value=f01_frequency, unit="GHz"
                    ),
                    ReanalyzeOutputParameter(
                        name="coarse_control_amplitude",
                        value=float(coarse_control_amplitude),
                        unit="a.u.",
                    ),
                    ReanalyzeOutputParameter(name="f01_repr_db", value=repr_db, unit="dB"),
                    ReanalyzeOutputParameter(
                        name="f01_quality_level",
                        value=float(freq_result.f01.quality_level),
                        unit="a.u.",
                    ),
                ]
            )
        alpha_ghz = freq_result.anharmonicity
        if alpha_ghz is not None and math.isfinite(alpha_ghz):
            alpha_mhz = convert_unit(float(alpha_ghz), Unit.GHz, Unit.MHz)
            outputs.append(
                ReanalyzeOutputParameter(name="qubit_anharmonicity", value=alpha_mhz, unit="MHz")
            )

        return self._build_response(source, qid, marked_fig, outputs, include_image=include_image)

    def _resolve_source(
        self,
        *,
        project_id: str,
        chip_id: str,
        qid: str,
        task_name: str,
        source_task_id: str | None,
        figure: Mapping[str, Any] | None,
    ) -> ReanalysisSource:
        """The raw figure and stored run parameters to re-analyze.

        An inline ``figure`` is used as given with no stored run parameters;
        otherwise the stored task result is loaded.
        """
        if figure is not None:
            if source_task_id is not None and source_task_id != "":
                raise HTTPException(
                    status_code=422,
                    detail="Give either source_task_id or figure, not both.",
                )
            return ReanalysisSource(
                task_id=None,
                task_name=task_name,
                run_parameters={},
                raw_figure=self._parse_inline_figure(figure),
            )
        doc = self._load_source_doc(
            project_id=project_id,
            chip_id=chip_id,
            qid=qid,
            task_name=task_name,
            source_task_id=source_task_id,
        )
        return ReanalysisSource(
            task_id=doc.task_id,
            task_name=doc.name,
            run_parameters=doc.run_parameters,
            raw_figure=self._load_raw_figure(doc),
        )

    def _build_response(
        self,
        source: ReanalysisSource,
        qid: str,
        marked_fig: go.Figure,
        outputs: list[ReanalyzeOutputParameter],
        *,
        include_image: bool,
    ) -> ReanalyzeResponse:
        image_base64: str | None = None
        image_media_type: str | None = None
        image_error: str | None = None
        if include_image:
            try:
                png = self._render_png(marked_fig)
            except Exception:
                logger.warning(
                    "Could not render reanalysis figure for task %s as PNG",
                    source.task_id or f"inline {source.task_name} figure",
                    exc_info=True,
                )
                # Renderer errors can name server paths; the details stay in the log.
                image_error = PREVIEW_IMAGE_ERROR
            else:
                image_base64 = base64.b64encode(png).decode("ascii")
                image_media_type = PNG_MEDIA_TYPE
        return ReanalyzeResponse(
            source_task_id=source.task_id,
            source_task_name=source.task_name,
            qid=qid,
            figure=source_loader.figure_to_dict(marked_fig),
            output_parameters=outputs,
            image_base64=image_base64,
            image_media_type=image_media_type,
            image_error=image_error,
        )

    # Hooks over the package helpers, called through ``self`` so a test can replace one.

    @staticmethod
    def _parse_inline_figure(figure: Mapping[str, Any]) -> go.Figure:
        """Rebuild a caller's spectroscopy figure from its validated heatmap only."""
        return inline_figure.build_inline_figure(figure)

    def _load_source_doc(
        self,
        *,
        project_id: str,
        chip_id: str,
        qid: str,
        task_name: str,
        source_task_id: str | None,
    ) -> TaskResultHistoryRecord:
        return source_loader.load_source_doc(
            project_id=project_id,
            chip_id=chip_id,
            qid=qid,
            task_name=task_name,
            source_task_id=source_task_id,
        )

    @staticmethod
    def _load_raw_figure(doc: TaskResultHistoryRecord) -> go.Figure:
        return source_loader.load_raw_figure(doc)

    @staticmethod
    def _render_png(fig: go.Figure) -> bytes:
        return source_loader.render_png(fig)

    @staticmethod
    def _build_resonator_config(
        params: ReanalyzeResonatorSpectroscopyParams, stored_run_parameters: Mapping[str, Any]
    ) -> EstimateResonatorFrequencyConfig:
        return stored_params.build_resonator_config(params, stored_run_parameters)

    @staticmethod
    def _build_qubit_config(
        params: ReanalyzeQubitSpectroscopyParams, stored_run_parameters: Mapping[str, Any]
    ) -> EstimateQubitFrequencyConfig:
        return stored_params.build_qubit_config(params, stored_run_parameters)

    @staticmethod
    def _pick_resonator_assignment_order(
        params: ReanalyzeResonatorSpectroscopyParams, stored_run_parameters: Mapping[str, Any]
    ) -> list[int]:
        return resonator_assignment.pick_resonator_assignment_order(params, stored_run_parameters)
