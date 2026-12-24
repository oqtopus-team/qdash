"""Portable dashboard bundles ("dashboard as code").

A bundle holds a dashboard, its panels and the source of every metric script the panels
use. Script panels name a script by a bundle-local ``script_ref`` instead of a stored
``script_id`` and ``script_revision``, so a bundle carries no project-specific IDs and can
be kept in version control, validated, and applied to any project.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from qdash.datamodel.dashboard import DashboardPanelModel, DashboardVisibility
from qdash.datamodel.metric_script import MetricScriptVisibility

BUNDLE_SCHEMA_VERSION = 1
"""The ``schema_version`` this server reads and writes."""

MAX_BUNDLE_PANELS = 50
"""Equals ``MAX_PANELS`` of the dashboard request schemas."""
MAX_BUNDLE_SCRIPTS = MAX_BUNDLE_PANELS
"""Every panel may pin a different script or revision, and export names each by a ref."""
MAX_SCRIPT_SOURCE_BYTES = 256 * 1024
"""Equals ``MAX_SOURCE_BYTES`` of the metric script request schemas."""

SCRIPT_REF_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"
ScriptRef = str
"""A bundle-local script key: lowercase letters, digits, ``-`` and ``_``, at most 64."""


class DashboardBundleScript(BaseModel):
    """A metric script carried by a bundle, addressed by its ``ref``."""

    model_config = ConfigDict(extra="forbid")

    ref: ScriptRef = Field(
        ...,
        pattern=SCRIPT_REF_PATTERN,
        description="Bundle-local key that metric_script panels use as config.script_ref",
    )
    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    visibility: MetricScriptVisibility = Field(
        default="private",
        description="Visibility of a script the bundle creates; a shared dashboard needs project",
    )
    source: str = Field(
        ..., max_length=MAX_SCRIPT_SOURCE_BYTES, description="Python source (≤ 256 KiB)"
    )


class DashboardBundlePanel(DashboardPanelModel):
    """A panel of a bundle.

    A ``metric_script`` panel sets ``config.script_ref`` to the ``ref`` of a bundle script
    and omits ``script_id`` and ``script_revision``; applying the bundle pins the revision
    it saves or reuses. Every other config field and every other panel type is the same as
    on a stored dashboard.
    """


class DashboardBundleDashboard(BaseModel):
    """The dashboard part of a bundle."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    visibility: DashboardVisibility = "private"
    chip_id: str | None = Field(default=None, max_length=100)
    panels: list[DashboardBundlePanel] = Field(default_factory=list, max_length=MAX_BUNDLE_PANELS)


class DashboardBundle(BaseModel):
    """A dashboard with its panels and the metric scripts they use."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = Field(
        default=BUNDLE_SCHEMA_VERSION, description="Bundle format version"
    )
    dashboard: DashboardBundleDashboard
    scripts: list[DashboardBundleScript] = Field(
        default_factory=list, max_length=MAX_BUNDLE_SCRIPTS
    )
