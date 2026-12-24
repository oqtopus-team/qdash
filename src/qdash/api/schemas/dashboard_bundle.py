"""Schemas for dashboard bundle endpoints."""

from typing import Annotated, Literal

from pydantic import BaseModel, Field

from qdash.api.schemas.dashboard import DashboardResponse
from qdash.datamodel.dashboard_bundle import DashboardBundle
from qdash.datamodel.metric_script import MetricInfo, ScriptDiagnostic

ScriptBindings = dict[
    Annotated[str, Field(min_length=1, max_length=64)],
    Annotated[str, Field(min_length=1, max_length=64)],
]

BundleScriptAction = Literal["create", "update", "reuse"]
BundleDashboardAction = Literal["create", "update"]


class DashboardBundleRequest(BaseModel):
    """Body for validating or applying a bundle.

    The target fields say where the bundle goes and which stored scripts its refs stand for.
    """

    bundle: DashboardBundle
    dashboard_id: str | None = Field(
        default=None,
        max_length=64,
        description="Dashboard to update; omit to create a new dashboard owned by the caller",
    )
    expected_version: Annotated[int, Field(strict=True, ge=0)] | None = Field(
        default=None,
        description=(
            "With dashboard_id: reject with 409 unless the dashboard is still at this version"
        ),
    )
    script_bindings: ScriptBindings = Field(
        default_factory=dict,
        description=(
            "Script ID each script ref stands for. A bound script gets a new revision only "
            "when the bundle source matches none of its valid revisions. When updating a "
            "dashboard, an unbound ref is matched to a script the dashboard pins: by the ref "
            "its export gives the script, then by identical source, then by panel_id"
        ),
    )


class DashboardBundleIssue(BaseModel):
    """A problem found in a bundle, located by a dotted path such as ``panels.2.config``."""

    path: str
    message: str


class DashboardBundleScriptReport(BaseModel):
    """What validating or applying a bundle does with one of its scripts."""

    ref: str
    action: BundleScriptAction = Field(
        ...,
        description=(
            "create: a new script; update: a new revision or metadata of a bound script; "
            "reuse: a bound script's existing revision, unchanged"
        ),
    )
    script_id: str | None = Field(..., description="Bound or created script; None until created")
    revision: int | None = Field(
        ..., description="Revision the panels pin; None until a new revision is saved"
    )
    ok: bool = Field(..., description="The source compiled")
    metrics: list[MetricInfo]
    diagnostics: list[ScriptDiagnostic]


class DashboardBundleValidateResponse(BaseModel):
    """Dry-run outcome of a bundle. Validating writes nothing."""

    ok: bool = Field(..., description="No errors: applying the bundle now would succeed")
    dashboard_action: BundleDashboardAction
    errors: list[DashboardBundleIssue]
    warnings: list[DashboardBundleIssue] = Field(
        ..., description="Problems that do not block applying, such as overlapping panels"
    )
    scripts: list[DashboardBundleScriptReport]


class DashboardBundleApplyResponse(BaseModel):
    """The dashboard a bundle created or updated, and what happened to each script."""

    dashboard_action: BundleDashboardAction
    dashboard: DashboardResponse
    scripts: list[DashboardBundleScriptReport]
    warnings: list[DashboardBundleIssue]


class DashboardBundleExportResponse(BaseModel):
    """A dashboard as a portable bundle.

    ``bundle`` carries no project IDs. ``script_bindings``, ``dashboard_id`` and ``version``
    let the caller apply an edited bundle back onto this dashboard and its scripts.
    """

    bundle: DashboardBundle
    dashboard_id: str
    version: int
    script_bindings: dict[str, str] = Field(
        ..., description="Script ID each script ref of the bundle was exported from"
    )
