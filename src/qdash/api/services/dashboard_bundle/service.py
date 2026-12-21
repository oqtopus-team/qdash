"""Validate, apply and export portable dashboard bundles.

Applying a bundle reuses the dashboard and metric script services, so it keeps their
permissions, pin ordering and compare-and-set guards. MongoDB gives no transaction across
those documents; applying is ordered so a failure leaves nothing a re-apply cannot fix:

1. Plan the whole bundle (``plan_bundle``) and refuse it on any error, before any write.
2. Save the scripts: create new ones, save a new revision or metadata of bound ones (a
   compare-and-set on the revision read in step 1), and reuse unchanged revisions.
3. Create the dashboard, or update it with a compare-and-set on the version read in step 1,
   with panels pinned to the revisions of step 2.
4. Make bound scripts private that the bundle unshares. A script cannot become private
   while a shared dashboard pins it, so this waits until step 3 has made the target
   dashboard private and narrowed its pins.

If step 2 or 3 fails, scripts created in step 2 that no dashboard pins are deleted again.
New revisions of bound scripts stay: they are ordinary revisions, and applying the same
bundle again reuses them instead of adding more.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.api.lib.errors import ConflictError, PermissionDeniedError, ValidationError
from qdash.api.schemas.dashboard import DashboardCreateRequest, DashboardUpdateRequest
from qdash.api.schemas.dashboard_bundle import (
    DashboardBundleApplyResponse,
    DashboardBundleExportResponse,
    DashboardBundleRequest,
    DashboardBundleScriptReport,
    DashboardBundleValidateResponse,
)
from qdash.api.schemas.metric_script import MetricScriptUpdateRequest
from qdash.api.services.dashboard_bundle.plan import BundlePlan, ScriptPlan, plan_bundle
from qdash.api.services.dashboard_bundle.refs import derive_script_refs, pinned_keys
from qdash.datamodel.dashboard_bundle import (
    DashboardBundle,
    DashboardBundleDashboard,
    DashboardBundlePanel,
    DashboardBundleScript,
)

if TYPE_CHECKING:
    from qdash.api.lib.project import ProjectContext
    from qdash.api.schemas.dashboard import DashboardResponse
    from qdash.api.services.dashboard_service import DashboardService
    from qdash.api.services.metric_script_service import MetricScriptService
    from qdash.datamodel.dashboard import DashboardPanelModel
    from qdash.repository.metric_script import MetricScriptRecord, MongoMetricScriptRepository

MAX_REPORTED_ERRORS = 5


def _refusal(plan: BundlePlan) -> ValidationError:
    shown = "; ".join(f"{e.path}: {e.message}" for e in plan.errors[:MAX_REPORTED_ERRORS])
    more = len(plan.errors) - MAX_REPORTED_ERRORS
    suffix = f" (and {more} more; validate the bundle to see all)" if more > 0 else ""
    return ValidationError(f"Invalid dashboard bundle: {shown}{suffix}", status_code=422)


class DashboardBundleService:
    """Dashboard-as-code: dry-run, one-shot apply, and export of bundles."""

    def __init__(
        self,
        dashboard_service: DashboardService,
        metric_script_service: MetricScriptService,
        metric_script_repository: MongoMetricScriptRepository,
    ) -> None:
        self._dashboards = dashboard_service
        self._scripts = metric_script_service
        self._script_repo = metric_script_repository

    def validate(
        self, ctx: ProjectContext, body: DashboardBundleRequest
    ) -> DashboardBundleValidateResponse:
        """Check a bundle as applying it would, without writing anything."""
        plan = plan_bundle(ctx, body, self._dashboards, self._scripts)
        return DashboardBundleValidateResponse(
            ok=not plan.errors,
            dashboard_action=plan.dashboard_action,
            errors=plan.errors,
            warnings=plan.warnings,
            scripts=[script.report() for script in plan.scripts.values()],
        )

    # -- apply ---------------------------------------------------------------

    def apply(
        self, ctx: ProjectContext, body: DashboardBundleRequest
    ) -> DashboardBundleApplyResponse:
        """Save the bundle's scripts and create or update its dashboard.

        Raises:
            ValidationError: 422 when the bundle has errors; nothing is written.
            NotFoundError, PermissionDeniedError, ConflictError: As for the target
                dashboard or a bound script changed since it was read.
        """
        plan = plan_bundle(ctx, body, self._dashboards, self._scripts)
        if plan.errors:
            raise _refusal(plan)
        created: list[MetricScriptRecord] = []
        completed = False
        try:
            reports = [self._save_script(ctx, script, created) for script in plan.scripts.values()]
            pins = {
                report.ref: (report.script_id, report.revision)
                for report in reports
                if report.script_id is not None and report.revision is not None
            }
            dashboard = self._save_dashboard(ctx, plan, pins)
            for script in plan.scripts.values():
                if script.unshare and script.script is not None:
                    self._scripts.update(
                        ctx,
                        script.script.script_id,
                        MetricScriptUpdateRequest(visibility="private"),
                    )
            completed = True
        finally:
            if not completed:
                self._discard_unpinned(ctx, created)
        return DashboardBundleApplyResponse(
            dashboard_action=plan.dashboard_action,
            dashboard=dashboard,
            scripts=reports,
            warnings=plan.warnings,
        )

    def _save_script(
        self, ctx: ProjectContext, plan: ScriptPlan, created: list[MetricScriptRecord]
    ) -> DashboardBundleScriptReport:
        """Create, update or reuse one script; return the revision panels pin."""
        spec = plan.spec
        if plan.script is None:
            doc = self._scripts.create_document(
                ctx,
                name=spec.name,
                description=spec.description,
                visibility=spec.visibility,
                source=plan.source,
            )
            created.append(doc)
            revision = self._saved_valid_revision(spec.ref, doc.revision, doc.active_revision)
            return self._report(plan, doc.script_id, revision)
        if plan.update is None:
            return self._report(plan, plan.script.script_id, plan.revision)
        saved = self._scripts.update(ctx, plan.script.script_id, plan.update)
        revision = plan.revision
        if revision is None:
            revision = self._saved_valid_revision(spec.ref, saved.revision, saved.active_revision)
        return self._report(plan, saved.script_id, revision)

    @staticmethod
    def _saved_valid_revision(ref: str, revision: int, active: int | None) -> int:
        if active != revision:
            # The source compiled when planned; the runner disagreed on save.
            raise ValidationError(
                f"script '{ref}' failed validation while saving; validate the bundle again",
                status_code=422,
            )
        return revision

    @staticmethod
    def _report(
        plan: ScriptPlan, script_id: str, revision: int | None
    ) -> DashboardBundleScriptReport:
        report = plan.report()
        report.script_id = script_id
        report.revision = revision
        return report

    def _save_dashboard(
        self,
        ctx: ProjectContext,
        plan: BundlePlan,
        pins: dict[str, tuple[str, int]],
    ) -> DashboardResponse:
        panels = [panel.model_copy(deep=True) for panel in plan.panels]
        for ref_panel in plan.ref_panels:
            panel = panels[ref_panel.index]
            script_id, revision = pins[ref_panel.ref]
            config = {key: value for key, value in panel.config.items() if key != "script_ref"}
            panel.config = {"script_id": script_id, "script_revision": revision, **config}
        spec = plan.request.bundle.dashboard
        if plan.dashboard is None:
            return self._dashboards.create(
                ctx,
                DashboardCreateRequest(
                    name=spec.name,
                    description=spec.description,
                    visibility=spec.visibility,
                    chip_id=spec.chip_id,
                    panels=panels,
                ),
            )
        return self._dashboards.update(
            ctx,
            plan.dashboard.dashboard_id,
            DashboardUpdateRequest(
                name=spec.name,
                description=spec.description,
                visibility=spec.visibility,
                chip_id=spec.chip_id,
                panels=panels,
                # The state the plan checked; a save since then is a conflict.
                expected_version=plan.dashboard.version,
            ),
        )

    def _discard_unpinned(self, ctx: ProjectContext, created: list[MetricScriptRecord]) -> None:
        """Delete scripts this apply created when no dashboard pins them."""
        for doc in created:
            stored = self._script_repo.get(project_id=ctx.project_id, script_id=doc.script_id)
            if stored is None or any(pin.revisions for pin in stored.pins.values()):
                continue
            self._script_repo.delete_if_unchanged(stored, version=stored.version)

    # -- export --------------------------------------------------------------

    def export(self, ctx: ProjectContext, dashboard_id: str) -> DashboardBundleExportResponse:
        """Return a visible dashboard and the pinned source of its scripts as a bundle.

        Raises:
            NotFoundError: The dashboard is not visible to the caller.
            PermissionDeniedError: A panel uses a script the caller cannot view.
            ConflictError: A pinned revision is no longer stored.
        """
        doc = self._dashboards.visible_record(ctx, dashboard_id)
        keys = pinned_keys(doc.panels)
        scripts: dict[str, MetricScriptRecord] = {}
        for script_id, _ in keys:
            if script_id in scripts:
                continue
            script = self._scripts.find_visible(ctx, script_id)
            if script is None:
                raise PermissionDeniedError(
                    f"A panel uses metric script '{script_id}', which you cannot view; "
                    "the dashboard cannot be exported with its scripts"
                )
            scripts[script_id] = script
        refs = derive_script_refs(keys, {sid: script.name for sid, script in scripts.items()})
        bundle_scripts: list[DashboardBundleScript] = []
        for (script_id, revision), ref in refs.items():
            script = scripts[script_id]
            stored = script.find_revision(revision)
            if stored is None:
                raise ConflictError(
                    f"Revision {revision} of metric script '{script.name}' is no longer stored"
                )
            bundle_scripts.append(
                DashboardBundleScript(
                    ref=ref,
                    name=script.name,
                    description=script.description,
                    visibility=script.visibility,
                    source=stored.source,
                )
            )
        bundle = DashboardBundle(
            dashboard=DashboardBundleDashboard(
                name=doc.name,
                description=doc.description,
                visibility=doc.visibility,
                chip_id=doc.chip_id,
                panels=[self._export_panel(panel, refs) for panel in doc.panels],
            ),
            scripts=bundle_scripts,
        )
        return DashboardBundleExportResponse(
            bundle=bundle,
            dashboard_id=doc.dashboard_id,
            version=doc.version,
            script_bindings={ref: script_id for (script_id, _), ref in refs.items()},
        )

    @staticmethod
    def _export_panel(
        panel: DashboardPanelModel, refs: dict[tuple[str, int], str]
    ) -> DashboardBundlePanel:
        exported = DashboardBundlePanel.model_validate(panel.model_dump())
        if panel.type == "metric_script":
            config = dict(panel.config)
            key = (config.pop("script_id"), config.pop("script_revision"))
            exported.config = {"script_ref": refs[key], **config}
        return exported
