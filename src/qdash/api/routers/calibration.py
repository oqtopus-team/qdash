"""Calibration router for QDash API."""

from logging import getLogger
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from qdash.api.dependencies import (
    get_calibration_service,
    get_manual_update_service,
    get_seed_import_service,
)
from qdash.api.lib.project import ProjectContext, get_project_context, get_project_context_editor
from qdash.api.schemas.calibration import (
    CalibrationGitHubSync,
    CalibrationNoteResponse,
    CalibrationParameterDeleteResponse,
    ManualEditsResponse,
    ManualParameterUpdateRequest,
    ManualParameterUpdateResponse,
    SeedImportRequest,
    SeedImportResponse,
)
from qdash.api.services.calibration_service import CalibrationService
from qdash.api.services.manual_update_service import ManualUpdateService
from qdash.api.services.seed_import_service import SeedImportService

router = APIRouter()
logger = getLogger("uvicorn.app")


@router.post(
    "/calibrations/manual-edits/{task_id}/github-sync",
    response_model=CalibrationGitHubSync,
    operation_id="retryCalibrationGitHubSync",
)
def retry_calibration_github_sync(
    task_id: str,
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor)],
    service: Annotated[ManualUpdateService, Depends(get_manual_update_service)],
) -> CalibrationGitHubSync:
    """Publish current mapped YAML for a completed manual edit without changing DB values."""
    return service.retry_github_sync(task_id, ctx.project_id)


@router.get(
    "/calibrations/note",
    response_model=CalibrationNoteResponse,
    summary="Get the calibration note",
    operation_id="getCalibrationNote",
)
def get_calibration_note(
    ctx: Annotated[ProjectContext, Depends(get_project_context)],
    calibration_service: Annotated[CalibrationService, Depends(get_calibration_service)],
) -> CalibrationNoteResponse:
    """Get the latest calibration note for the master task.

    Retrieves the most recent calibration note from the database, sorted by timestamp
    in descending order. The note contains metadata about calibration parameters
    and configuration.

    Parameters
    ----------
    ctx : ProjectContext
        Project context with user and project information
    calibration_service : CalibrationService
        Service for calibration operations

    Returns
    -------
    CalibrationNoteResponse
        The latest calibration note containing username, execution_id, task_id,
        note content, and timestamp

    Raises
    ------
    HTTPException
        404 if no calibration note is found

    """
    logger.info(f"project: {ctx.project_id}, user: {ctx.user.username}")
    note = calibration_service.get_latest_note(ctx.project_id)
    if note is None:
        raise HTTPException(status_code=404, detail="Calibration note not found")
    return note


@router.post(
    "/calibrations/seed-import",
    response_model=SeedImportResponse,
    summary="Import seed parameters from qubex or manual input",
    operation_id="importSeedParameters",
)
def import_seed_parameters(
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor)],
    service: Annotated[SeedImportService, Depends(get_seed_import_service)],
    request: SeedImportRequest,
) -> SeedImportResponse:
    """Import initial calibration parameters from qubex params or manual input.

    This endpoint allows importing seed parameters that are typically loaded
    from qubex's params directory (e.g., qubit_frequency, readout_amplitude)
    into QDash's calibration database for tracking and provenance.

    Parameters
    ----------
    ctx : ProjectContext
        Project context with user and project information
    service : SeedImportService
        Service for seed import operations
    request : SeedImportRequest
        Import request specifying source, chip_id, and parameters

    Returns
    -------
    SeedImportResponse
        Results of the import operation including counts and individual results

    Examples
    --------
    Import from qubex params:
    ```json
    {
        "chip_id": "64Qv3",
        "source": "qubex_params",
        "parameters": ["qubit_frequency", "readout_amplitude"]
    }
    ```

    Manual import:
    ```json
    {
        "chip_id": "64Qv3",
        "source": "manual",
        "manual_data": {
            "qubit_frequency": {"Q00": 7.9, "Q01": 8.6}
        }
    }
    ```

    """
    logger.info(
        f"Seed import: project={ctx.project_id}, user={ctx.user.username}, "
        f"chip={request.chip_id}, source={request.source}"
    )
    try:
        return service.import_seeds(
            request=request,
            project_id=ctx.project_id,
            username=ctx.user.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get(
    "/calibrations/seed-parameters/{chip_id}",
    response_model=list[str],
    summary="Get available seed parameters for a chip",
    operation_id="getAvailableSeedParameters",
)
def get_available_seed_parameters(
    ctx: Annotated[ProjectContext, Depends(get_project_context)],
    service: Annotated[SeedImportService, Depends(get_seed_import_service)],
    chip_id: str,
) -> list[str]:
    """Get list of available parameter files in qubex params directory.

    Parameters
    ----------
    ctx : ProjectContext
        Project context with user and project information
    service : SeedImportService
        Service for seed import operations
    chip_id : str
        Chip ID to check parameters for

    Returns
    -------
    list[str]
        List of available parameter names (e.g., ["qubit_frequency", "readout_amplitude"])

    """
    return service.get_available_parameters(chip_id)


@router.get(
    "/calibrations/seed-compare/{chip_id}",
    summary="Compare YAML seed values with QDash values",
    operation_id="compareSeedValues",
)
def compare_seed_values(
    ctx: Annotated[ProjectContext, Depends(get_project_context)],
    service: Annotated[SeedImportService, Depends(get_seed_import_service)],
    chip_id: str,
    parameters: str | None = None,
) -> dict[str, Any]:
    """Compare seed parameter values from YAML files with current QDash values.

    This endpoint allows users to preview what will be imported and see
    the difference between YAML source values and current QDash values.

    Parameters
    ----------
    ctx : ProjectContext
        Project context with user and project information
    service : SeedImportService
        Service for seed import operations
    chip_id : str
        Chip ID to compare parameters for
    parameters : str | None
        Comma-separated list of parameters to compare (None = all available)

    Returns
    -------
    dict
        Comparison data with structure:
        {
            "chip_id": str,
            "parameters": {
                "param_name": {
                    "unit": str,
                    "qubits": {
                        "Q0": {
                            "yaml_value": float | None,
                            "qdash_value": float | None,
                            "status": "new" | "same" | "different"
                        }
                    }
                }
            }
        }

    """
    param_list = parameters.split(",") if parameters is not None and parameters != "" else None
    return service.compare_seed_values(
        chip_id=chip_id,
        project_id=ctx.project_id,
        username=ctx.user.username,
        parameters=param_list,
    )


@router.patch(
    "/calibrations/parameters",
    response_model=ManualParameterUpdateResponse,
    summary="Manually update calibration parameters",
    operation_id="updateCalibrationParameters",
)
def update_calibration_parameters(
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor)],
    service: Annotated[ManualUpdateService, Depends(get_manual_update_service)],
    request: ManualParameterUpdateRequest,
) -> ManualParameterUpdateResponse:
    """Manually update calibration parameters for a qubit or coupling.

    Updates the specified parameters in the database and records provenance.
    The target type (qubit vs coupling) is determined by the qid format:
    "0" for qubit, "0-1" for coupling.
    """
    logger.info(
        f"Manual parameter update: project={ctx.project_id}, user={ctx.user.username}, "
        f"chip={request.chip_id}, qid={request.qid}, params={list(request.parameters.keys())}"
    )
    return service.update_parameters(
        request=request,
        project_id=ctx.project_id,
        username=ctx.user.username,
    )


@router.delete(
    "/calibrations/parameters/{chip_id}/{qid}/{parameter_name}",
    response_model=CalibrationParameterDeleteResponse,
    summary="Delete a current calibration parameter",
    operation_id="deleteCalibrationParameter",
)
def delete_calibration_parameter(
    chip_id: str,
    qid: str,
    parameter_name: str,
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor)],
    service: Annotated[ManualUpdateService, Depends(get_manual_update_service)],
) -> CalibrationParameterDeleteResponse:
    """Delete one current qubit or coupling value without deleting its history."""
    return service.delete_parameter(
        chip_id=chip_id,
        qid=qid,
        parameter_name=parameter_name,
        project_id=ctx.project_id,
        username=ctx.user.username,
    )


@router.get(
    "/calibrations/manual-edits/{qid}",
    response_model=ManualEditsResponse,
    summary="Get manual edits for a qubit or coupling",
    operation_id="getManualEdits",
)
def get_manual_edits(
    ctx: Annotated[ProjectContext, Depends(get_project_context)],
    service: Annotated[ManualUpdateService, Depends(get_manual_update_service)],
    qid: str,
) -> ManualEditsResponse:
    """Get the most recent manual edit for each parameter of a qid."""
    return service.get_manual_edits(
        project_id=ctx.project_id,
        qid=qid,
    )
