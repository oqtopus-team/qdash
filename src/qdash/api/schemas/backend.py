"""Schema definitions for backend router."""

from typing import Literal

from pydantic import BaseModel, Field

from qdash.common.work_pools import DEFAULT_WORK_POOL

BackendSource = Literal["plugin", "configured", "database"]


class BackendResponseModel(BaseModel):
    """One backend a project can run calibrations on."""

    name: str = Field(..., description="Backend name")
    username: str = Field(
        default="",
        description=(
            "Creator username for project database records, or empty for "
            "deployment-configured/plugin backends"
        ),
    )
    display_name: str = Field(
        default="",
        description="Human-readable backend display name from its manifest, or the backend name",
    )
    description: str = Field(
        default="", description="Backend description from plugins.yaml, when configured"
    )
    source: BackendSource = Field(
        default="database",
        description=(
            "Where the backend comes from: an enabled plugin, a plugins.yaml entry, or only "
            "a project database record"
        ),
    )
    work_pool: str = Field(
        default=DEFAULT_WORK_POOL, description="Prefect work pool that runs this backend"
    )
    is_default: bool = Field(
        default=False, description="Whether this backend is the deployment default backend"
    )


class ListBackendsResponse(BaseModel):
    """The backends of the deployment and of the current project."""

    backends: list[BackendResponseModel] = Field(..., description="Backends, deduplicated by name")
    default_backend: str = Field(
        default="",
        description="Deployment default backend name, or empty when none is configured",
    )
