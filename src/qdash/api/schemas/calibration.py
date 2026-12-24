"""Schema definitions for calibration router."""

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class CalibrationNoteResponse(BaseModel):
    """CalibrationNote is a subclass of BaseModel."""

    username: str
    execution_id: str
    task_id: str
    note: dict[str, Any]
    timestamp: datetime | None = None


class SeedImportSource(StrEnum):
    """Source of seed parameters.

    ``backend_params`` reads the chip's parameter files in the deployment backend's
    configuration tree; ``manual`` takes the values in the request.
    """

    BACKEND_PARAMS = "backend_params"
    MANUAL = "manual"


class SeedImportRequest(BaseModel):
    """Request to import seed parameters from the backend's parameter files or manual input.

    Attributes
    ----------
    chip_id : str
        Target chip ID (e.g., "64Qv3")
    source : SeedImportSource
        Source of the parameters
    parameters : list[str] | None
        List of parameter names to import. If None, imports all available.
    qids : list[str] | None
        List of qubit IDs to import. If None, imports all available.
    manual_data : dict[str, dict[str, Any]] | None
        Manual data when source is MANUAL.
        Format: {"parameter_name": {"Q0": value, "Q1": value, ...}}

    """

    chip_id: str = Field(..., description="Target chip ID")
    source: SeedImportSource = Field(
        SeedImportSource.BACKEND_PARAMS, description="Source of parameters"
    )
    parameters: list[str] | None = Field(
        None,
        description="Parameter names to import (None = all available)",
        examples=[["qubit_frequency", "readout_amplitude", "control_amplitude"]],
    )
    qids: list[str] | None = Field(
        None,
        description="Qubit IDs to import (None = all available)",
        examples=[["Q00", "Q01", "Q02"]],
    )
    manual_data: dict[str, dict[str, Any]] | None = Field(
        None,
        description="Manual data when source is MANUAL",
    )


class SeedImportResultItem(BaseModel):
    """Result for a single parameter import."""

    parameter_name: str
    qid: str
    value: float | int | str
    unit: str
    status: str = Field(..., description="'imported' or 'skipped' or 'error'")
    message: str | None = None


class SeedImportResponse(BaseModel):
    """Response from seed import operation."""

    chip_id: str
    source: str
    imported_count: int
    skipped_count: int
    error_count: int
    results: list[SeedImportResultItem]
    provenance_activity_id: str | None = Field(
        None, description="Activity ID for provenance tracking"
    )


class ManualCorrectionPoint(BaseModel):
    """A point selected from the source spectroscopy figure."""

    x: float = Field(..., allow_inf_nan=False, description="Selected frequency coordinate")
    y: float = Field(..., allow_inf_nan=False, description="Selected power coordinate")


class ManualParameterUpdateRequest(BaseModel):
    """Request to manually correct calibration parameters from a task result.

    Corrections must reference a supported spectroscopy result, and only the
    operational parameters mapped for that task can be written: readout
    frequency and amplitude for resonator spectroscopy, control frequency and
    coarse control amplitude for qubit spectroscopy. Measured frequencies are
    never corrected by hand. Parameters are written to the DB and provenance
    is recorded.
    The qid format determines target type: "0" for qubit, "0-1" for coupling.
    """

    chip_id: str = Field(..., description="Target chip ID")
    qid: str = Field(..., description="Qubit ID (e.g. '0') or coupling ID (e.g. '0-1')")
    parameters: dict[str, dict[str, Any]] = Field(
        ...,
        description='Parameters to update. Format: {"param_name": {"value": 4.85, "unit": "GHz"}}',
    )
    source_task_id: str = Field(
        ...,
        description="Task result whose output values are being manually corrected",
    )
    correction_point: ManualCorrectionPoint | None = Field(
        default=None,
        description="Plotly point selected as the visual basis for this correction",
    )


class CalibrationGitHubSync(BaseModel):
    """GitHub synchronization result, independent of the applied calibration values."""

    status: Literal["disabled", "synced", "failed"] = "disabled"
    commit: str | None = None
    message: str = ""


class ManualParameterUpdateResponse(BaseModel):
    """Response from manual parameter update."""

    updated_count: int
    task_id: str = Field(..., description="Created ManualParameterEdit task result ID")
    execution_id: str = Field(..., description="Created manual edit execution ID")
    provenance_activity_id: str | None = None
    github_sync: CalibrationGitHubSync = Field(default_factory=CalibrationGitHubSync)


class CalibrationParameterDeleteResponse(BaseModel):
    """Response from deleting one current calibration parameter value."""

    chip_id: str
    qid: str
    parameter_name: str
    deleted: bool = True


class ManualEditItem(BaseModel):
    """A single manual edit record."""

    parameter_name: str
    value: float | int | str
    unit: str = ""
    edited_at: datetime
    execution_id: str = ""


class ManualEditsResponse(BaseModel):
    """All manual edits for a qid."""

    qid: str
    edits: list[ManualEditItem]


class SeedQubitComparison(BaseModel):
    """A seed value next to the value QDash holds for the same qubit."""

    yaml_qid: str
    yaml_value: Any
    qdash_value: Any
    qdash_unit: str = Field(
        default="",
        description="Unit QDash stores the value in; empty when the stored record has none.",
    )
    status: Literal["new", "same", "different"]


class SeedParameterComparison(BaseModel):
    """Seed comparison of one parameter, keyed by the QDash qubit ID."""

    unit: str
    qubits: dict[str, SeedQubitComparison] = Field(default_factory=dict)


class SeedCompareResponse(BaseModel):
    """Seed values of a chip compared with the values QDash holds."""

    chip_id: str
    parameters: dict[str, SeedParameterComparison] = Field(default_factory=dict)
