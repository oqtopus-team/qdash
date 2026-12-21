"""Service that re-runs a task's analysis on a stored or uploaded raw figure, or raw data.

This is the preview-only first slice: load the original (raw) Plotly figure that the
workflow saved, or validate one the caller sends, and hand it to the analyzer the backend
plugin registers for the task through a ``ReanalysisSpec`` capability; a stored result is
re-analyzed only by the backend it was measured on (see ``resolution``). An analyzer
registered with ``reads_raw_data`` gets the stored raw-data files (such as NetCDF) instead
of a figure, so a task like CheckT1 is re-fitted offline. The analyzer re-runs the task's
analysis with new parameters and returns the marked figure plus the outputs the workflow
task would publish; the response compares them with the outputs the stored result recorded.
Optionally the marked figure is also rendered to PNG for image-based evaluation. Neither the
DB nor the calibration data directory is written.

QDash itself ships no analysis: the ``qubex`` plugin, for example, registers the resonator
and qubit spectroscopy analyzers and the CheckT1 raw-data analyzer. ``ReanalysisService``
reaches the loaders and the analyzer lookup through static hooks, so a test can replace one
on the class.
"""

from __future__ import annotations

import base64
import logging
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from qdash.api.schemas.reanalysis import (
    ReanalyzeOutputParameter,
    ReanalyzeQubitSpectroscopyParams,
    ReanalyzeResonatorSpectroscopyParams,
    ReanalyzeResponse,
    ReanalyzeT1Params,
)
from qdash.api.services.reanalysis import comparison, inline_figure, source_loader
from qdash.api.services.reanalysis.resolution import find_reanalyzer
from qdash.api.services.reanalysis.source_loader import ReanalysisSource
from qdash.plugin_sdk import (
    ReanalysisInputError,
    ReanalysisParameterError,
    ReanalysisQubitError,
    ReanalysisRequest,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping

    import plotly.graph_objs as go
    from pydantic import BaseModel

    from qdash.plugin_sdk import ReanalysisResult, TaskReanalyzer
    from qdash.repository.task_result_history import TaskResultHistoryRecord

    Analyzer = Callable[[ReanalysisRequest], ReanalysisResult]

logger = logging.getLogger(__name__)

RESONATOR_TASK_NAME = "CheckResonatorSpectroscopy"
QUBIT_TASK_NAME = "CheckQubitSpectroscopy"
T1_TASK_NAME = "CheckT1"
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
    """Map an analyzer's errors to HTTP errors.

    The analyzer's input errors carry a message for the caller. Estimators raise
    ``ValueError`` and similar on degenerate grids: for a caller's figure that is a bad
    request whose cause is logged, not returned, and errors on stored results keep
    propagating as before.
    """
    try:
        yield
    except HTTPException:
        raise
    except ReanalysisParameterError as exc:
        raise _invalid_parameters(source.task_name, exc) from exc
    except ReanalysisQubitError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ReanalysisInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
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


def _raw_data_analyzer_needs_stored_result(task_name: str) -> HTTPException:
    """HTTP 422 for an inline figure sent to an analyzer that reads stored raw data."""
    return HTTPException(
        status_code=422,
        detail=(
            f"{task_name} results are re-analyzed from their stored raw data; "
            "give source_task_id instead of figure."
        ),
    )


def _no_analyzer(task_name: str, backend: str | None, task_id: str | None) -> HTTPException:
    """HTTP 404 for a result no backend that may re-analyze it registers an analyzer for."""
    if backend is None:
        detail = f"No installed backend plugin re-analyzes {task_name} results."
    else:
        detail = (
            f"The {backend!r} backend does not re-analyze {task_name} results; "
            f"task result {task_id!r} was measured on it."
        )
    return HTTPException(status_code=404, detail=detail)


class ReanalysisService:
    """Re-execute task analyses against stored task results (preview only)."""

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
        source, analyzer = self._resolve_source(
            project_id=project_id,
            chip_id=chip_id,
            qid=qid,
            task_name=RESONATOR_TASK_NAME,
            source_task_id=source_task_id,
            figure=figure,
        )
        return self._analyze(source, analyzer, qid, params, include_image=include_image)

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
        source, analyzer = self._resolve_source(
            project_id=project_id,
            chip_id=chip_id,
            qid=qid,
            task_name=QUBIT_TASK_NAME,
            source_task_id=source_task_id,
            figure=figure,
        )
        return self._analyze(source, analyzer, qid, params, include_image=include_image)

    def reanalyze_t1(
        self,
        *,
        project_id: str,
        chip_id: str,
        qid: str,
        params: ReanalyzeT1Params,
        source_task_id: str | None = None,
        include_image: bool = False,
    ) -> ReanalyzeResponse:
        """Re-fit a stored CheckT1 result from its NetCDF raw data with the given overrides.

        Mirrors ``CheckT1.postprocess``: the stored IQ points are normalized with the
        Rabi parameters the result recorded as inputs, and an exponential decay is fitted
        to publish ``t1`` in μs. No hardware or live backend session is used.
        """
        source, analyzer = self._resolve_source(
            project_id=project_id,
            chip_id=chip_id,
            qid=qid,
            task_name=T1_TASK_NAME,
            source_task_id=source_task_id,
            figure=None,
        )
        return self._analyze(source, analyzer, qid, params, include_image=include_image)

    def _analyze(
        self,
        source: ReanalysisSource,
        analyzer: Analyzer,
        qid: str,
        params: BaseModel,
        *,
        include_image: bool,
    ) -> ReanalyzeResponse:
        request = ReanalysisRequest(
            qid=qid,
            figure=source.raw_figure,
            run_parameters=source.run_parameters,
            overrides=params.model_dump(),
            source_task_id=source.task_id,
            raw_data_paths=source.raw_data_paths,
            input_parameters=source.input_parameters,
        )
        with _analysis_errors(source):
            result = analyzer(request)
        outputs = [
            ReanalyzeOutputParameter(name=output.name, value=output.value, unit=output.unit)
            for output in result.outputs
        ]
        return self._build_response(
            source, qid, result.figure, outputs, include_image=include_image
        )

    def _resolve_source(
        self,
        *,
        project_id: str,
        chip_id: str,
        qid: str,
        task_name: str,
        source_task_id: str | None,
        figure: Mapping[str, Any] | None,
    ) -> tuple[ReanalysisSource, Analyzer]:
        """What to re-analyze, and the analyzer that may re-analyze it.

        An inline ``figure`` is used as given with no stored run parameters and no backend;
        otherwise the stored task result is loaded with the backend it recorded. The analyzer
        is resolved before any figure or raw-data file is read, so a result its backend
        cannot re-analyze is a 404 whether or not its files are readable. An analyzer that
        reads raw data gets the stored raw-data files and no figure.
        """
        if figure is not None:
            if source_task_id is not None and source_task_id != "":
                raise HTTPException(
                    status_code=422,
                    detail="Give either source_task_id or figure, not both.",
                )
            reanalyzer = self._require_analyzer(task_name, None, None)
            if reanalyzer.reads_raw_data:
                raise _raw_data_analyzer_needs_stored_result(task_name)
            return ReanalysisSource(
                task_id=None,
                task_name=task_name,
                run_parameters={},
                raw_figure=self._parse_inline_figure(figure),
                backend=None,
            ), reanalyzer.analyze
        doc = self._load_source_doc(
            project_id=project_id,
            chip_id=chip_id,
            qid=qid,
            task_name=task_name,
            source_task_id=source_task_id,
        )
        backend = doc.backend or None
        reanalyzer = self._require_analyzer(doc.name, backend, doc.task_id)
        if reanalyzer.reads_raw_data:
            raw_figure = None
            raw_data_paths = self._require_raw_data_paths(doc)
        else:
            raw_figure = self._load_raw_figure(doc)
            raw_data_paths = self._existing_raw_data_paths(doc)
        return ReanalysisSource(
            task_id=doc.task_id,
            task_name=doc.name,
            run_parameters=doc.run_parameters,
            raw_figure=raw_figure,
            backend=backend,
            input_parameters=doc.input_parameters,
            output_parameters=doc.output_parameters,
            raw_data_paths=raw_data_paths,
        ), reanalyzer.analyze

    def _require_analyzer(
        self, task_name: str, backend: str | None, task_id: str | None
    ) -> TaskReanalyzer:
        """The analyzer of ``task_name`` results measured on ``backend``; HTTP 404 without one."""
        reanalyzer = self._find_reanalyzer(task_name, backend)
        if reanalyzer is None:
            raise _no_analyzer(task_name, backend, task_id)
        return reanalyzer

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
            original_output_parameters=comparison.original_outputs(source.output_parameters),
            parameter_deltas=(
                comparison.compare_outputs(outputs, source.output_parameters)
                if source.task_id is not None
                else []
            ),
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
    def _require_raw_data_paths(doc: TaskResultHistoryRecord) -> tuple[str, ...]:
        return source_loader.require_raw_data_paths(doc)

    @staticmethod
    def _existing_raw_data_paths(doc: TaskResultHistoryRecord) -> tuple[str, ...]:
        return source_loader.existing_raw_data_paths(doc)

    @staticmethod
    def _render_png(fig: go.Figure) -> bytes:
        return source_loader.render_png(fig)

    @staticmethod
    def _find_reanalyzer(task_name: str, backend_name: str | None) -> TaskReanalyzer | None:
        return find_reanalyzer(task_name, backend_name)
