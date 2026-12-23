"""Dry-run planning of a dashboard bundle.

``plan_bundle`` checks a bundle the way applying it would and decides what applying does
with each script, without writing anything. Problems in the bundle become ``errors`` (which
block applying) or ``warnings``; problems with the target, such as a dashboard the caller
cannot edit or a stale ``expected_version``, raise instead, as they would on apply.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError as PydanticValidationError

from qdash.api.lib.errors import ConflictError
from qdash.api.schemas.dashboard_bundle import (
    BundleDashboardAction,
    BundleScriptAction,
    DashboardBundleIssue,
    DashboardBundleRequest,
    DashboardBundleScriptReport,
)
from qdash.api.schemas.metric_script import MAX_SOURCE_BYTES, MetricScriptUpdateRequest
from qdash.api.services.dashboard_bundle.bindings import implicit_bindings
from qdash.api.services.dashboard_service import (
    STALE,
    check_metric_config,
    format_validation_error,
)
from qdash.api.services.metric_script_service import (
    MetricScriptService,
    ValidationResult,
    source_to_store,
    validate_source,
)
from qdash.datamodel.dashboard import (
    PANEL_CONFIG_MODELS,
    DashboardPanelModel,
    MetricScriptPanelConfig,
)

if TYPE_CHECKING:
    from qdash.api.lib.project import ProjectContext
    from qdash.api.services.dashboard_service import DashboardService
    from qdash.datamodel.dashboard_bundle import DashboardBundlePanel, DashboardBundleScript
    from qdash.repository.dashboard import DashboardRecord
    from qdash.repository.metric_script import MetricScriptRecord

PLACEHOLDER_SCRIPT_ID = "bundle-script-ref"
"""Stands in for the script ID while a ref-based panel config is checked for shape."""


@dataclass
class ScriptPlan:
    """What applying a bundle does with one bundle script."""

    spec: DashboardBundleScript
    source: str
    """The source as a save stores it (formatted)."""
    action: BundleScriptAction = "create"
    script: MetricScriptRecord | None = None
    """The bound script, for ``update`` and ``reuse``."""
    revision: int | None = None
    """An existing valid revision whose source equals ``source``."""
    update: MetricScriptUpdateRequest | None = None
    """Saved before the dashboard: new source, name, description, or sharing."""
    unshare: bool = False
    """Make the bound script private after the dashboard is saved, which releases a shared
    pin the dashboard may hold on it."""
    result: ValidationResult = field(default_factory=lambda: ValidationResult(ok=False))

    def report(self) -> DashboardBundleScriptReport:
        return DashboardBundleScriptReport(
            ref=self.spec.ref,
            action=self.action,
            script_id=self.script.script_id if self.script is not None else None,
            revision=self.revision,
            ok=self.result.ok,
            metrics=self.result.metrics,
            diagnostics=self.result.diagnostics,
        )


@dataclass
class RefPanel:
    """A metric_script panel whose config still names its script by ref."""

    index: int
    ref: str


@dataclass
class BundlePlan:
    """The checked bundle and everything applying it needs."""

    request: DashboardBundleRequest
    dashboard: DashboardRecord | None
    """The dashboard to update; None to create one."""
    scripts: dict[str, ScriptPlan]
    panels: list[DashboardPanelModel]
    """Normalized panels; ``ref_panels`` still carry ``script_ref`` instead of a pin."""
    ref_panels: list[RefPanel]
    errors: list[DashboardBundleIssue] = field(default_factory=list)
    warnings: list[DashboardBundleIssue] = field(default_factory=list)

    @property
    def dashboard_action(self) -> BundleDashboardAction:
        return "create" if self.dashboard is None else "update"


class _Issues:
    def __init__(self) -> None:
        self.errors: list[DashboardBundleIssue] = []
        self.warnings: list[DashboardBundleIssue] = []

    def error(self, path: str, message: str) -> None:
        self.errors.append(DashboardBundleIssue(path=path, message=message))

    def warn(self, path: str, message: str) -> None:
        self.warnings.append(DashboardBundleIssue(path=path, message=message))


def _matching_revision(script: MetricScriptRecord, source: str) -> int | None:
    """The newest valid revision of ``script`` whose source is ``source``."""
    for revision in sorted(script.revisions, key=lambda r: r.revision, reverse=True):
        if revision.status == "valid" and revision.source == source:
            return revision.revision
    return None


def _plan_script(
    ctx: ProjectContext,
    spec: DashboardBundleScript,
    path: str,
    script: MetricScriptRecord | None,
    issues: _Issues,
) -> ScriptPlan:
    if len(spec.source.encode("utf-8")) > MAX_SOURCE_BYTES:
        issues.error(f"{path}.source", f"Script source exceeds {MAX_SOURCE_BYTES // 1024} KiB")
        return ScriptPlan(spec=spec, source=spec.source, script=script)
    source = source_to_store(spec.source)
    plan = ScriptPlan(spec=spec, source=source, script=script)
    if script is not None:
        plan.revision = _matching_revision(script, source)
        changes: dict[str, Any] = {
            key: getattr(spec, key)
            for key in ("name", "description", "visibility")
            if getattr(spec, key) != getattr(script, key)
        }
        if plan.revision is None:
            changes["source"] = source
        if changes:
            plan.action = "update"
            plan.unshare = changes.get("visibility") == "private"
            early = dict(changes)
            if plan.unshare:
                del early["visibility"]
            if early:
                plan.update = MetricScriptUpdateRequest(**early, expected_revision=script.revision)
            if not MetricScriptService.can_edit(script, ctx):
                fields = ", ".join(sorted(changes))
                issues.error(
                    path,
                    f"the bundle changes {fields} of metric script '{script.name}', which only "
                    "its owner or a project owner can modify",
                )
        else:
            plan.action = "reuse"
    if plan.revision is not None and script is not None:
        stored = script.find_revision(plan.revision)
        plan.result = ValidationResult(ok=True, metrics=list(stored.metrics) if stored else [])
        return plan
    plan.result = validate_source(source)
    if not plan.result.ok:
        detail = "; ".join(d.message for d in plan.result.diagnostics[:3])
        issues.error(f"{path}.source", f"script '{spec.ref}' does not compile: {detail}")
    return plan


def _check_shared_use(
    plan: ScriptPlan, path: str, dashboard_id: str | None, issues: _Issues
) -> None:
    """Refuse unsharing a script that other shared dashboards pin."""
    script = plan.script
    if script is None or plan.spec.visibility != "private" or script.visibility != "project":
        return
    others = [
        key
        for key, pin in script.pins.items()
        if pin.shared and pin.revisions and key != dashboard_id
    ]
    if others:
        issues.error(
            f"{path}.visibility",
            f"metric script '{script.name}' is used by {len(others)} shared dashboard(s); "
            "it must stay shared",
        )


def _coalesce_updates(planned: dict[str, ScriptPlan], issues: _Issues) -> None:
    """Merge the updates of refs bound to one script into one save, or refuse them.

    An exported dashboard that pins several revisions of a script binds one ref to each.
    When any of them changes the script, every ref bound to it must agree on its name,
    description and visibility, and at most one source may be new; those refs share one
    save and each keeps its own revision. Anything else would let the last save win, or
    leave a ref describing the script differently from what was stored, so it is an error.
    """
    groups: dict[str, list[ScriptPlan]] = {}
    for plan in planned.values():
        if plan.script is not None:
            groups.setdefault(plan.script.script_id, []).append(plan)
    for script_id, group in groups.items():
        if len(group) < 2 or all(p.action != "update" for p in group):
            continue
        metadata = {(p.spec.name, p.spec.description, p.spec.visibility) for p in group}
        sources = {p.source for p in group if p.revision is None}
        if len(metadata) > 1 or len(sources) > 1:
            refs = ", ".join(p.spec.ref for p in group)
            issues.error(
                "script_bindings",
                f"refs {refs} would change metric script '{script_id}' in different ways; give "
                "them the same name, description and visibility and at most one new source, "
                "or bind them to different scripts",
            )
            continue
        # With equal metadata, the update of a ref with the new source also carries every
        # metadata change; the other updates only carry those changes.
        updaters = [p for p in group if p.action == "update"]
        merged = next(
            (p.update for p in updaters if p.update is not None and p.update.source is not None),
            updaters[0].update,
        )
        for plan in updaters:
            plan.update = merged


def _check_layout(panels: list[DashboardBundlePanel], issues: _Issues) -> None:
    for i, a in enumerate(panels):
        for j in range(i + 1, len(panels)):
            b = panels[j]
            if (
                a.layout.x < b.layout.x + b.layout.w
                and b.layout.x < a.layout.x + a.layout.w
                and a.layout.y < b.layout.y + b.layout.h
                and b.layout.y < a.layout.y + a.layout.h
            ):
                issues.warn(
                    f"dashboard.panels.{j}.layout",
                    f"panel '{b.panel_id}' overlaps panel '{a.panel_id}'; the grid moves it down",
                )


def _plan_panel(
    index: int,
    panel: DashboardBundlePanel,
    scripts: dict[str, ScriptPlan],
    issues: _Issues,
) -> tuple[DashboardPanelModel, RefPanel | None]:
    path = f"dashboard.panels.{index}.config"
    stored = DashboardPanelModel.model_validate(panel.model_dump())
    config = dict(panel.config)
    if panel.type != "metric_script":
        try:
            parsed = PANEL_CONFIG_MODELS[panel.type].model_validate(config)
        except PydanticValidationError as exc:
            issues.error(path, format_validation_error(exc))
            return stored, None
        stored.config = {**config, **parsed.model_dump(mode="json")}
        return stored, None
    pinned = sorted({"script_id", "script_revision"} & set(config))
    if pinned:
        issues.error(
            path,
            f"bundle panels name their script by script_ref; remove {', '.join(pinned)}",
        )
        return stored, None
    ref = config.pop("script_ref", None)
    if not isinstance(ref, str) or not ref:
        issues.error(f"{path}.script_ref", "metric_script panels need a script_ref")
        return stored, None
    script = scripts.get(ref)
    if script is None:
        issues.error(f"{path}.script_ref", f"no bundle script has ref '{ref}'")
        return stored, None
    try:
        parsed = MetricScriptPanelConfig.model_validate(
            {**config, "script_id": PLACEHOLDER_SCRIPT_ID, "script_revision": 1}
        )
    except PydanticValidationError as exc:
        issues.error(path, format_validation_error(exc))
        return stored, None
    normalized = parsed.model_dump(mode="json")
    if script.result.ok:
        try:
            keys = check_metric_config(parsed, script.result.metrics, f"script '{ref}'")
        except ValueError as exc:
            issues.error(path, str(exc))
        else:
            if keys is not None:
                normalized["targets"] = keys
    del normalized["script_id"], normalized["script_revision"]
    stored.config = {"script_ref": ref, **normalized}
    return stored, RefPanel(index=index, ref=ref)


def plan_bundle(
    ctx: ProjectContext,
    request: DashboardBundleRequest,
    dashboards: DashboardService,
    scripts: MetricScriptService,
) -> BundlePlan:
    """Check ``request`` and decide what applying it would do. Writes nothing.

    Raises:
        NotFoundError: The target dashboard is not visible to the caller.
        PermissionDeniedError: The caller cannot edit the target dashboard.
        ConflictError: The target dashboard is no longer at ``expected_version``.
        HTTPException: 429 or 503 when the metric runner cannot compile the sources.
    """
    bundle = request.bundle
    issues = _Issues()
    target: DashboardRecord | None = None
    bindings = dict(request.script_bindings)
    if request.dashboard_id is not None:
        target = dashboards.editable_record(ctx, request.dashboard_id)
        if request.expected_version is not None and request.expected_version != target.version:
            raise ConflictError(STALE)
        bindings, inferred_warnings = implicit_bindings(ctx, target, bundle, scripts, bindings)
        issues.warnings.extend(inferred_warnings)
    elif request.expected_version is not None:
        issues.error("expected_version", "expected_version applies only with dashboard_id")

    refs = [spec.ref for spec in bundle.scripts]
    for ref in sorted(set(request.script_bindings) - set(refs)):
        issues.error(f"script_bindings.{ref}", f"no bundle script has ref '{ref}'")

    planned: dict[str, ScriptPlan] = {}
    for i, spec in enumerate(bundle.scripts):
        path = f"scripts.{i}"
        if spec.ref in planned:
            issues.error(f"{path}.ref", f"duplicate script ref '{spec.ref}'")
            continue
        script = None
        script_id = bindings.get(spec.ref)
        if script_id is not None:
            script = scripts.find_visible(ctx, script_id)
            if script is None:
                issues.error(
                    f"script_bindings.{spec.ref}", f"metric script '{script_id}' not found"
                )
        plan = _plan_script(ctx, spec, path, script, issues)
        _check_shared_use(plan, path, request.dashboard_id, issues)
        if bundle.dashboard.visibility == "project" and spec.visibility != "project":
            issues.error(
                f"{path}.visibility",
                f"script '{spec.ref}' must be shared with the project to be used on a shared "
                "dashboard",
            )
        planned[spec.ref] = plan

    _coalesce_updates(planned, issues)

    panels: list[DashboardPanelModel] = []
    ref_panels: list[RefPanel] = []
    seen: set[str] = set()
    for i, panel in enumerate(bundle.dashboard.panels):
        if panel.panel_id in seen:
            issues.error(f"dashboard.panels.{i}.panel_id", f"duplicate panel_id '{panel.panel_id}'")
        seen.add(panel.panel_id)
        stored, ref_panel = _plan_panel(i, panel, planned, issues)
        panels.append(stored)
        if ref_panel is not None:
            ref_panels.append(ref_panel)
    _check_layout(bundle.dashboard.panels, issues)
    used = {item.ref for item in ref_panels}
    for i, spec in enumerate(bundle.scripts):
        if spec.ref not in used:
            issues.warn(f"scripts.{i}", f"no panel uses script '{spec.ref}'; it is still saved")

    return BundlePlan(
        request=request,
        dashboard=target,
        scripts=planned,
        panels=panels,
        ref_panels=ref_panels,
        errors=issues.errors,
        warnings=issues.warnings,
    )
