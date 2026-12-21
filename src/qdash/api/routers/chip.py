"""Chip router for QDash API.

This module provides HTTP endpoints for chip-related operations.
Business logic is delegated to ChipService for better testability.
"""

from __future__ import annotations

import datetime as dt  # noqa: TC003 - FastAPI resolves route annotations at runtime.
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from qdash.api.dependencies import get_chip_config_setup, get_reanalysis_service
from qdash.api.dependencies.aliases import ChipServiceDep
from qdash.api.dependencies.concurrency import HeavyRenderSlot
from qdash.api.lib.errors import OperationFailedError
from qdash.api.lib.project import EditorProjectContextDep, ProjectContextDep
from qdash.api.schemas.chip import (
    ChipConfigResult,
    ChipDatesResponse,
    ChipDeletionImpactResponse,
    ChipResponse,
    ConfigPresetResponse,
    ConfigSourceResponse,
    CouplingResponse,
    CreateChipRequest,
    CreateChipResponse,
    ListChipsResponse,
    ListConfigSourcesResponse,
    ListCouplingsResponse,
    ListMuxResponse,
    ListQubitsResponse,
    MetricHeatmapResponse,
    MetricsSummaryResponse,
    MuxDetailResponse,
    QubitResponse,
    UpdateChipRequest,
)
from qdash.api.schemas.error import OperationErrorDetail
from qdash.api.schemas.note import NoteUpsertRequest
from qdash.api.schemas.reanalysis import (
    ReanalyzeQubitSpectroscopyRequest,
    ReanalyzeResonatorSpectroscopyRequest,
    ReanalyzeResponse,
    ReanalyzeT1Request,
)
from qdash.api.schemas.success import SuccessResponse
from qdash.api.services.chip import ChipConfigError, ChipConfigSetup, ChipInitializer
from qdash.api.services.chip.initializer import ChipAlreadyExistsError
from qdash.api.services.reanalysis import ReanalysisService
from qdash.datamodel.note import NoteModel

router = APIRouter()

logger = logging.getLogger(__name__)


# =============================================================================
# Chip CRUD
# =============================================================================


@router.get(
    "/chips",
    response_model=ListChipsResponse,
    summary="List all chips",
    operation_id="listChips",
)
def list_chips(
    ctx: ProjectContextDep,
    chip_service: ChipServiceDep,
) -> ListChipsResponse:
    """List all chips with summary information.

    Returns chip metadata (id, size, topology, qubit/coupling counts).
    For detailed qubit/coupling data, use the dedicated endpoints.
    """
    logger.debug("Listing chips for project: %s", ctx.project_id)
    chips = chip_service.list_chips_summary(ctx.project_id)
    return ListChipsResponse(chips=chips, total=len(chips))


@router.get(
    "/chips/config-sources",
    response_model=ListConfigSourcesResponse,
    summary="List systems a new chip can copy wiring from",
    operation_id="listChipConfigSources",
)
def list_chip_config_sources(
    ctx: ProjectContextDep,
    config_setup: Annotated[ChipConfigSetup, Depends(get_chip_config_setup)],
    backend: Annotated[
        str | None,
        Query(
            description=(
                "Deployment backend whose configuration sources and presets to inspect; "
                "defaults to the configured default backend"
            )
        ),
    ] = None,
) -> ListConfigSourcesResponse:
    """List the systems in the backend's configuration tree a new chip can copy.

    QDash runs every chip with ``system_id == chip_id``, so each entry is also a
    chip directory of the tree. The response also lists the controller backends a new
    chip may run and the presets of the deployment backend.
    """
    try:
        active_setup = config_setup.for_backend(backend)
    except ChipConfigError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return ListConfigSourcesResponse(
        available=active_setup.available,
        deployment_backend=active_setup.deployment_backend,
        controller_backends=list(active_setup.controller_backends),
        default_controller_backend=active_setup.default_controller_backend,
        sources=[
            ConfigSourceResponse(
                system_id=source.system_id,
                backend=source.controller_backend,
                mux_count=source.mux_count,
                files=list(source.files),
            )
            for source in active_setup.list_sources()
        ],
        presets=[
            ConfigPresetResponse(
                preset_id=preset.preset_id,
                name=preset.name,
                description=preset.description,
                topology_id=preset.topology_id,
                n_qubits=preset.n_qubits,
                mux_count=preset.mux_count,
                workflow_template_id=preset.workflow_template_id,
            )
            for preset in active_setup.list_presets()
        ],
    )


def _check_preset_topology(config_setup: ChipConfigSetup, preset_id: str, topology_id: str) -> None:
    """Raise ``ChipConfigError`` unless the preset targets the chip's topology."""
    preset = config_setup.resolve_preset(preset_id)
    if topology_id != preset.topology_id:
        raise ChipConfigError(f"The '{preset_id}' preset needs the {preset.topology_id} topology")


@router.post(
    "/chips",
    response_model=CreateChipResponse,
    summary="Create a new chip",
    operation_id="createChip",
    responses={
        500: {"model": OperationErrorDetail, "description": "The chip could not be created"},
    },
)
def create_chip(
    request: CreateChipRequest,
    ctx: EditorProjectContextDep,
    config_setup: Annotated[ChipConfigSetup, Depends(get_chip_config_setup)],
) -> CreateChipResponse:
    """Create a new chip in the current project.

    Besides the database records, this has the deployment backend create
    ``<chip_id>/`` in its configuration tree (``system_id == chip_id``) unless
    ``config.create`` is false, the backend keeps chips in the database only, or the
    directory already exists. Hardware files are copied from
    ``config.source_system_id`` when given; parameter files always start from the
    backend's templates. ``config.preset`` writes a complete virtual
    configuration instead; a preset is accepted only when the deployment backend
    publishes it and the chip uses the preset's topology. ``config.deployment_backend``
    selects another backend's configuration tree and presets.

    Parameters
    ----------
    request : CreateChipRequest
        Chip creation request containing chip_id, size and configuration options
    ctx : ProjectContext
        Project context with editor permission
    config_setup : ChipConfigSetup
        Creator of the chip's configuration directory

    Returns
    -------
    CreateChipResponse
        Created chip information and the configuration outcome

    Raises
    ------
    HTTPException
        If chip_id already exists, size is invalid, or the configuration
        source cannot be used
    HTTP 500 with code ``chip_create_failed``
        If the chip cannot be created for an unexpected reason

    """
    logger.debug("Creating chip %s for project: %s", request.chip_id, ctx.project_id)
    options = request.config
    create_config = options is None or options.create

    try:
        active_setup = config_setup.for_backend(options.deployment_backend if options else None)
        ChipInitializer.check_chip_available(request.chip_id, ctx.project_id)
        topology_id, topology = ChipInitializer._load_topology(request.topology_id, request.size)
        preset_id = options.preset if options else None
        if preset_id is not None:
            _check_preset_topology(active_setup, preset_id, topology_id)
        config_result = None
        if create_config:
            outcome = active_setup.create(
                chip_id=request.chip_id,
                n_qubits=topology.num_qubits,
                source_system_id=options.source_system_id if options else None,
                backend=options.backend if options else None,
                preset=preset_id,
            )
            config_result = ChipConfigResult(
                status=outcome.status,
                path=outcome.path,
                source_system_id=outcome.source_system_id,
                backend=outcome.backend,
                preset=outcome.preset,
                files=outcome.files,
                message=outcome.message,
            )

        try:
            chip = ChipInitializer.create_chip(
                username=ctx.user.username,
                chip_id=request.chip_id,
                size=request.size,
                project_id=ctx.project_id,
                topology_id=request.topology_id,
            )
        except ChipAlreadyExistsError:
            # A concurrent creator may already be using this configuration tree.
            raise
        except Exception:
            if config_result is not None and config_result.status == "created":
                active_setup.remove(request.chip_id)
            raise

        # qubit_count and coupling_count are derived from topology
        # For a new chip, this equals the topology's defined qubits/couplings
        return CreateChipResponse(
            chip_id=chip.chip_id,
            size=chip.size,
            topology_id=chip.topology_id,
            qubit_count=chip.size,  # Qubits are created based on size
            coupling_count=0,  # Will be populated by ChipInitializer
            installed_at=chip.installed_at,
            activity_status=chip.activity_status,
            config=config_result,
        )
    except (ValueError, ChipConfigError) as e:
        # Handle validation errors (duplicate chip, invalid size, bad config source, etc.)
        logger.warning("Validation error creating chip %s: %s", request.chip_id, e)
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise OperationFailedError(
            code="chip_create_failed", message="Failed to create chip"
        ) from e


@router.patch(
    "/chips/{chip_id}",
    response_model=ChipResponse,
    summary="Update chip metadata (topology_id, note)",
    operation_id="updateChip",
)
def update_chip(
    chip_id: str,
    body: UpdateChipRequest,
    ctx: EditorProjectContextDep,
    service: ChipServiceDep,
) -> ChipResponse:
    return service.update_chip(
        project_id=ctx.project_id,
        chip_id=chip_id,
        body=body,
        username=ctx.user.username,
    )


@router.get(
    "/chips/{chip_id}/deletion-impact",
    response_model=ChipDeletionImpactResponse,
    summary="Preview what would be affected by deleting this chip",
    operation_id="getChipDeletionImpact",
)
def get_chip_deletion_impact(
    chip_id: str,
    ctx: ProjectContextDep,
    service: ChipServiceDep,
) -> ChipDeletionImpactResponse:
    return service.get_deletion_impact(project_id=ctx.project_id, chip_id=chip_id)


@router.delete(
    "/chips/{chip_id}",
    response_model=SuccessResponse,
    summary="Delete a chip (refuses if related data exists unless force=true)",
    operation_id="deleteChip",
)
def delete_chip(
    chip_id: str,
    ctx: EditorProjectContextDep,
    service: ChipServiceDep,
    force: Annotated[
        bool,
        Query(
            description="If true, also delete the chip's qubits and couplings (history retained for audit).",
        ),
    ] = False,
) -> SuccessResponse:
    return service.delete_chip(project_id=ctx.project_id, chip_id=chip_id, force=force)


@router.get(
    "/chips/{chip_id}/dates",
    response_model=ChipDatesResponse,
    summary="Get available dates for a chip",
    operation_id="getChipDates",
)
def get_chip_dates(
    chip_id: str,
    ctx: ProjectContextDep,
    chip_service: ChipServiceDep,
) -> ChipDatesResponse:
    """Fetch available dates for a chip from execution counter.

    Parameters
    ----------
    chip_id : str
        ID of the chip
    ctx : ProjectContext
        Project context with user and project information
    chip_service : ChipService
        Service for chip operations

    Returns
    -------
    ChipDatesResponse
        List of available dates

    """
    logger.debug("Fetching dates for chip %s, project: %s", chip_id, ctx.project_id)
    dates = chip_service.get_chip_dates(ctx.project_id, chip_id)
    return ChipDatesResponse(data=dates)


# =============================================================================
# Mux (Multiplexer) - chip structure information
# =============================================================================


@router.get(
    "/chips/{chip_id}/muxes/{mux_id}",
    response_model=MuxDetailResponse,
    summary="Get multiplexer details",
    operation_id="getChipMux",
)
def get_chip_mux(
    chip_id: str,
    mux_id: int,
    ctx: ProjectContextDep,
    chip_service: ChipServiceDep,
) -> MuxDetailResponse:
    """Get the multiplexer details.

    Parameters
    ----------
    chip_id : str
        ID of the chip
    mux_id : int
        ID of the multiplexer
    ctx : ProjectContext
        Project context with user and project information
    chip_service : ChipService
        Service for chip operations

    Returns
    -------
    MuxDetailResponse
        Multiplexer details

    """
    logger.debug("Fetching mux details for chip %s, project: %s", chip_id, ctx.project_id)

    return chip_service.get_mux_detail(
        project_id=ctx.project_id,
        chip_id=chip_id,
        mux_id=mux_id,
    )


@router.get(
    "/chips/{chip_id}/muxes",
    response_model=ListMuxResponse,
    summary="List all multiplexers for a chip",
    operation_id="listChipMuxes",
    response_model_exclude_none=True,
)
def list_chip_muxes(
    chip_id: str,
    ctx: ProjectContextDep,
    chip_service: ChipServiceDep,
) -> ListMuxResponse:
    """List all multiplexers for a chip.

    Parameters
    ----------
    chip_id : str
        ID of the chip
    ctx : ProjectContext
        Project context with user and project information
    chip_service : ChipService
        Service for chip operations

    Returns
    -------
    ListMuxResponse
        List of multiplexer details

    """
    # Get chip size
    chip_size = chip_service.get_chip_size(ctx.project_id, chip_id)
    if chip_size is None:
        raise HTTPException(
            status_code=404,
            detail=f"Chip {chip_id} not found in project {ctx.project_id}",
        )

    muxes = chip_service.get_all_mux_details(
        project_id=ctx.project_id,
        chip_id=chip_id,
        chip_size=chip_size,
    )

    return ListMuxResponse(muxes=muxes)


# =============================================================================
# Optimized endpoints for scalability (256+ qubits)
# =============================================================================


@router.get(
    "/chips/{chip_id}",
    response_model=ChipResponse,
    summary="Get chip details",
    operation_id="getChip",
)
def get_chip(
    chip_id: str,
    ctx: ProjectContextDep,
    chip_service: ChipServiceDep,
) -> ChipResponse:
    """Get chip details including metadata and counts.

    Returns chip metadata (size, topology, qubit/coupling counts).
    For detailed qubit/coupling data, use the dedicated endpoints.

    Parameters
    ----------
    chip_id : str
        ID of the chip
    ctx : ProjectContext
        Project context with user and project information
    chip_service : ChipService
        Service for chip operations

    Returns
    -------
    ChipResponse
        Chip details

    """
    logger.debug("Fetching chip %s, project: %s", chip_id, ctx.project_id)
    summary = chip_service.get_chip_summary(ctx.project_id, chip_id)
    if summary is None:
        raise HTTPException(status_code=404, detail=f"Chip {chip_id} not found")
    return summary


@router.get(
    "/chips/{chip_id}/note",
    response_model=NoteModel,
    summary="Get chip note",
    operation_id="getChipNote",
)
def get_chip_note(
    chip_id: str,
    ctx: ProjectContextDep,
    chip_service: ChipServiceDep,
    cooldown_id: Annotated[str | None, Query()] = None,
    start_at: Annotated[dt.datetime | None, Query()] = None,
    end_at: Annotated[dt.datetime | None, Query()] = None,
) -> NoteModel:
    return chip_service.get_chip_note(
        project_id=ctx.project_id,
        chip_id=chip_id,
        cooldown_id=cooldown_id,
        start_at=start_at,
        end_at=end_at,
    )


@router.put(
    "/chips/{chip_id}/note",
    response_model=NoteModel,
    summary="Upsert chip note",
    operation_id="upsertChipNote",
)
def upsert_chip_note(
    chip_id: str,
    body: NoteUpsertRequest,
    ctx: EditorProjectContextDep,
    chip_service: ChipServiceDep,
    cooldown_id: Annotated[str | None, Query()] = None,
    start_at: Annotated[dt.datetime | None, Query()] = None,
    end_at: Annotated[dt.datetime | None, Query()] = None,
) -> NoteModel:
    return chip_service.upsert_chip_note(
        project_id=ctx.project_id,
        chip_id=chip_id,
        content=body.content,
        username=ctx.user.username,
        cooldown_id=cooldown_id,
        start_at=start_at,
        end_at=end_at,
    )


@router.delete(
    "/chips/{chip_id}/note",
    response_model=SuccessResponse,
    summary="Clear chip note",
    operation_id="deleteChipNote",
)
def delete_chip_note(
    chip_id: str,
    ctx: EditorProjectContextDep,
    chip_service: ChipServiceDep,
    cooldown_id: Annotated[str | None, Query()] = None,
    start_at: Annotated[dt.datetime | None, Query()] = None,
    end_at: Annotated[dt.datetime | None, Query()] = None,
) -> SuccessResponse:
    return chip_service.delete_chip_note(
        project_id=ctx.project_id,
        chip_id=chip_id,
        cooldown_id=cooldown_id,
        start_at=start_at,
        end_at=end_at,
    )


@router.get(
    "/chips/{chip_id}/qubits",
    response_model=ListQubitsResponse,
    summary="List qubits for a chip",
    operation_id="listChipQubits",
)
def list_chip_qubits(
    chip_id: str,
    ctx: ProjectContextDep,
    chip_service: ChipServiceDep,
    limit: Annotated[int, Query(le=256, ge=1)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    qids: Annotated[list[str] | None, Query()] = None,
) -> ListQubitsResponse:
    """List qubits for a chip with pagination.

    Retrieves qubit data from the separate QubitDocument collection.
    Supports filtering by specific qubit IDs.

    Parameters
    ----------
    chip_id : str
        ID of the chip
    ctx : ProjectContext
        Project context with user and project information
    chip_service : ChipService
        Service for chip operations
    limit : int
        Maximum number of qubits to return (default 50, max 256)
    offset : int
        Number of qubits to skip for pagination
    qids : list[str] | None
        Optional list of specific qubit IDs to fetch

    Returns
    -------
    ListQubitsResponse
        List of qubits with pagination info

    """
    logger.debug("Listing qubits for chip %s, project: %s", chip_id, ctx.project_id)
    qubits, total = chip_service.list_qubits(
        project_id=ctx.project_id,
        chip_id=chip_id,
        limit=limit,
        offset=offset,
        qids=qids,
    )
    return ListQubitsResponse(qubits=qubits, total=total, limit=limit, offset=offset)


@router.get(
    "/chips/{chip_id}/qubits/{qid}",
    response_model=QubitResponse,
    summary="Get a single qubit",
    operation_id="getChipQubit",
)
def get_chip_qubit(
    chip_id: str,
    qid: str,
    ctx: ProjectContextDep,
    chip_service: ChipServiceDep,
) -> QubitResponse:
    """Get a single qubit by ID.

    This is 10-18x faster than fetching the full chip and extracting one qubit.

    Parameters
    ----------
    chip_id : str
        ID of the chip
    qid : str
        ID of the qubit
    ctx : ProjectContext
        Project context with user and project information
    chip_service : ChipService
        Service for chip operations

    Returns
    -------
    QubitResponse
        Qubit data

    """
    logger.debug("Fetching qubit %s for chip %s, project: %s", qid, chip_id, ctx.project_id)
    qubit = chip_service.get_qubit(ctx.project_id, chip_id, qid)
    if qubit is None:
        raise HTTPException(status_code=404, detail=f"Qubit {qid} not found in chip {chip_id}")
    return qubit


@router.post(
    "/chips/{chip_id}/qubits/{qid}/reanalyze/resonator-spectroscopy",
    response_model=ReanalyzeResponse,
    summary="Re-run resonator spectroscopy analysis on a stored task result (preview)",
    operation_id="reanalyzeResonatorSpectroscopy",
    responses={
        500: {
            "model": OperationErrorDetail,
            "description": "The stored figure JSON could not be parsed",
        },
    },
)
def reanalyze_resonator_spectroscopy(
    chip_id: str,
    qid: str,
    request: ReanalyzeResonatorSpectroscopyRequest,
    ctx: ProjectContextDep,
    reanalysis_service: Annotated[ReanalysisService, Depends(get_reanalysis_service)],
    _render_slot: HeavyRenderSlot,
) -> ReanalyzeResponse:
    """Re-run the resonator-spectroscopy analysis on a stored or inline figure.

    The figure is the stored raw figure of `source_task_id` (or the qubit's
    latest result), or the Plotly JSON given in `figure`.

    Returns the marked figure and the re-estimated `readout_frequency`,
    `optimal_power`, and `readout_amplitude` for the requested qubit, plus a PNG
    of the marked figure when `include_image` is true. The DB is **not**
    mutated; this is a preview only.
    """
    return reanalysis_service.reanalyze_resonator_spectroscopy(
        project_id=ctx.project_id,
        chip_id=chip_id,
        qid=qid,
        params=request.parameters,
        source_task_id=request.source_task_id,
        figure=request.figure,
        include_image=request.include_image,
    )


@router.post(
    "/chips/{chip_id}/qubits/{qid}/reanalyze/qubit-spectroscopy",
    response_model=ReanalyzeResponse,
    summary="Re-run qubit spectroscopy analysis on a stored task result (preview)",
    operation_id="reanalyzeQubitSpectroscopy",
    responses={
        500: {
            "model": OperationErrorDetail,
            "description": "The stored figure JSON could not be parsed",
        },
    },
)
def reanalyze_qubit_spectroscopy(
    chip_id: str,
    qid: str,
    request: ReanalyzeQubitSpectroscopyRequest,
    ctx: ProjectContextDep,
    reanalysis_service: Annotated[ReanalysisService, Depends(get_reanalysis_service)],
    _render_slot: HeavyRenderSlot,
) -> ReanalyzeResponse:
    """Re-run the qubit-spectroscopy analysis on a stored or inline figure.

    The figure is the stored raw figure of `source_task_id` (or the qubit's
    latest result), or the Plotly JSON given in `figure`.

    Returns the marked figure and the re-estimated `qubit_frequency`
    (also as `coarse_qubit_frequency`), `coarse_control_amplitude`,
    `f01_repr_db`, `f01_quality_level`, and `qubit_anharmonicity` for the
    requested qubit, plus a PNG of the marked figure when `include_image` is
    true. The DB is **not** mutated; this is a preview only.
    """
    return reanalysis_service.reanalyze_qubit_spectroscopy(
        project_id=ctx.project_id,
        chip_id=chip_id,
        qid=qid,
        params=request.parameters,
        source_task_id=request.source_task_id,
        figure=request.figure,
        include_image=request.include_image,
    )


@router.post(
    "/chips/{chip_id}/qubits/{qid}/reanalyze/t1",
    response_model=ReanalyzeResponse,
    summary="Re-fit T1 from a stored task result's NetCDF raw data (preview)",
    operation_id="reanalyzeT1",
)
def reanalyze_t1(
    chip_id: str,
    qid: str,
    request: ReanalyzeT1Request,
    ctx: ProjectContextDep,
    reanalysis_service: Annotated[ReanalysisService, Depends(get_reanalysis_service)],
    _render_slot: HeavyRenderSlot,
) -> ReanalyzeResponse:
    """Re-fit the T1 decay of a stored CheckT1 result offline.

    The stored NetCDF raw data of `source_task_id` (or the qubit's latest CheckT1
    result) is normalized with the Rabi inputs the result recorded and fitted again,
    optionally within the `time_min`/`time_max` window. Returns the fitted figure, the
    re-estimated `t1` (μs), the recorded outputs, and their differences, plus a PNG when
    `include_image` is true. The DB is **not** mutated; this is a preview only.
    """
    return reanalysis_service.reanalyze_t1(
        project_id=ctx.project_id,
        chip_id=chip_id,
        qid=qid,
        params=request.parameters,
        source_task_id=request.source_task_id,
        include_image=request.include_image,
    )


@router.get(
    "/chips/{chip_id}/couplings",
    response_model=ListCouplingsResponse,
    summary="List couplings for a chip",
    operation_id="listChipCouplings",
)
def list_chip_couplings(
    chip_id: str,
    ctx: ProjectContextDep,
    chip_service: ChipServiceDep,
    limit: Annotated[int, Query(le=512, ge=1)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ListCouplingsResponse:
    """List couplings for a chip with pagination.

    Retrieves coupling data from the separate CouplingDocument collection.

    Parameters
    ----------
    chip_id : str
        ID of the chip
    ctx : ProjectContext
        Project context with user and project information
    chip_service : ChipService
        Service for chip operations
    limit : int
        Maximum number of couplings to return (default 100, max 512)
    offset : int
        Number of couplings to skip for pagination

    Returns
    -------
    ListCouplingsResponse
        List of couplings with pagination info

    """
    logger.debug("Listing couplings for chip %s, project: %s", chip_id, ctx.project_id)
    couplings, total = chip_service.list_couplings(
        project_id=ctx.project_id,
        chip_id=chip_id,
        limit=limit,
        offset=offset,
    )
    return ListCouplingsResponse(couplings=couplings, total=total, limit=limit, offset=offset)


@router.get(
    "/chips/{chip_id}/couplings/{coupling_id}",
    response_model=CouplingResponse,
    summary="Get a single coupling",
    operation_id="getChipCoupling",
)
def get_chip_coupling(
    chip_id: str,
    coupling_id: str,
    ctx: ProjectContextDep,
    chip_service: ChipServiceDep,
) -> CouplingResponse:
    """Get a single coupling by ID.

    Parameters
    ----------
    chip_id : str
        ID of the chip
    coupling_id : str
        ID of the coupling (e.g., "0-1")
    ctx : ProjectContext
        Project context with user and project information
    chip_service : ChipService
        Service for chip operations

    Returns
    -------
    CouplingResponse
        Coupling data

    """
    logger.debug(
        "Fetching coupling %s for chip %s, project: %s", coupling_id, chip_id, ctx.project_id
    )
    coupling = chip_service.get_coupling(ctx.project_id, chip_id, coupling_id)
    if coupling is None:
        raise HTTPException(
            status_code=404, detail=f"Coupling {coupling_id} not found in chip {chip_id}"
        )
    return coupling


@router.get(
    "/chips/{chip_id}/metrics/summary",
    response_model=MetricsSummaryResponse,
    summary="Get aggregated metrics summary",
    operation_id="getChipMetricsSummary",
)
def get_chip_metrics_summary(
    chip_id: str,
    ctx: ProjectContextDep,
    chip_service: ChipServiceDep,
) -> MetricsSummaryResponse:
    """Get aggregated metrics summary for a chip.

    Computes statistics (averages, counts) on the database side.
    Returns ~0.1KB of data, ideal for dashboard overview.

    Parameters
    ----------
    chip_id : str
        ID of the chip
    ctx : ProjectContext
        Project context with user and project information
    chip_service : ChipService
        Service for chip operations

    Returns
    -------
    MetricsSummaryResponse
        Aggregated metrics summary

    """
    logger.debug("Fetching metrics summary for chip %s, project: %s", chip_id, ctx.project_id)
    summary = chip_service.get_metrics_summary(ctx.project_id, chip_id)
    if summary is None:
        raise HTTPException(status_code=404, detail=f"Chip {chip_id} not found")
    return summary


@router.get(
    "/chips/{chip_id}/metrics/heatmap/{metric}",
    response_model=MetricHeatmapResponse,
    summary="Get heatmap data for a single metric",
    operation_id="getChipMetricHeatmap",
)
def get_chip_metric_heatmap(
    chip_id: str,
    metric: str,
    ctx: ProjectContextDep,
    chip_service: ChipServiceDep,
) -> MetricHeatmapResponse:
    """Get heatmap data for a single metric.

    Returns only the values needed for heatmap visualization (~5KB).
    Much more efficient than fetching full chip data (~300KB+).

    Supported metrics:
    - Qubit: t1, t2_echo, t2_star, qubit_frequency, qubit_anharmonicity,
             average_readout_fidelity, x90_gate_fidelity, x180_gate_fidelity
    - Coupling: zx90_gate_fidelity, bell_state_fidelity, static_zz_interaction,
                qubit_qubit_coupling_strength

    Coupling strength is stored and returned in GHz, and scaled to MHz for display.

    Parameters
    ----------
    chip_id : str
        ID of the chip
    metric : str
        Name of the metric to retrieve
    ctx : ProjectContext
        Project context with user and project information
    chip_service : ChipService
        Service for chip operations

    Returns
    -------
    MetricHeatmapResponse
        Metric values keyed by qubit/coupling ID

    """
    logger.debug("Fetching heatmap for %s on chip %s, project: %s", metric, chip_id, ctx.project_id)
    heatmap = chip_service.get_metric_heatmap(ctx.project_id, chip_id, metric)
    if heatmap is None:
        raise HTTPException(status_code=404, detail=f"Chip {chip_id} not found")
    return heatmap
