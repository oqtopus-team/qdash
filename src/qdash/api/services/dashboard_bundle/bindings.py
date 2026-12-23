"""Implicit script bindings when a bundle is applied onto an existing dashboard.

A ref without an explicit ``script_bindings`` entry is matched to a script the dashboard
already pins, trying in order:

1. The ref the dashboard's own export gives the script (derived from the script name).
2. The only pinned script with a valid revision whose source equals the bundle source, when
   no other unbound ref has that source, so panels that swap scripts keep each source with
   its script.
3. The script the bundle's panels pinned before, matched by ``panel_id``, so a custom ref or
   a renamed script still updates the script it replaced.

A ref the panels match to several scripts is left unbound, with a warning; applying creates
a new script for it. Only scripts the caller can view are ever matched.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.api.schemas.dashboard_bundle import DashboardBundleIssue
from qdash.api.services.dashboard_bundle.refs import derive_script_refs, pinned_keys
from qdash.api.services.metric_script_service import source_to_store
from qdash.datamodel.dashboard import MetricScriptPanelConfig
from qdash.datamodel.dashboard_bundle import MAX_SCRIPT_SOURCE_BYTES

if TYPE_CHECKING:
    from qdash.api.lib.project import ProjectContext
    from qdash.api.services.metric_script_service import MetricScriptService
    from qdash.datamodel.dashboard_bundle import DashboardBundle
    from qdash.repository.dashboard import DashboardRecord
    from qdash.repository.metric_script import MetricScriptRecord


def _has_source(script: MetricScriptRecord, source: str) -> bool:
    return any(r.status == "valid" and r.source == source for r in script.revisions)


def implicit_bindings(
    ctx: ProjectContext,
    dashboard: DashboardRecord,
    bundle: DashboardBundle,
    scripts: MetricScriptService,
    explicit: dict[str, str],
) -> tuple[dict[str, str], list[DashboardBundleIssue]]:
    """Bind each ref of ``bundle`` that ``explicit`` leaves unbound; return bindings, warnings."""
    keys = pinned_keys(dashboard.panels)
    visible: dict[str, MetricScriptRecord] = {}
    for script_id, _ in keys:
        if script_id not in visible:
            doc = scripts.find_visible(ctx, script_id)
            if doc is not None:
                visible[script_id] = doc
    bindings = dict(explicit)
    refs = {spec.ref for spec in bundle.scripts}

    derived = derive_script_refs(keys, {sid: doc.name for sid, doc in visible.items()})
    for (script_id, _), ref in derived.items():
        if script_id in visible and ref in refs:
            bindings.setdefault(ref, script_id)

    unbound_sources: dict[str, str] = {
        spec.ref: source_to_store(spec.source)
        for spec in bundle.scripts
        if spec.ref not in bindings and len(spec.source.encode("utf-8")) <= MAX_SCRIPT_SOURCE_BYTES
    }
    sources = list(unbound_sources.values())
    for ref, source in unbound_sources.items():
        matches = [sid for sid, doc in visible.items() if _has_source(doc, source)]
        # Identical sources say nothing about which script is which; leave them to panel_id.
        if len(matches) == 1 and sources.count(source) == 1:
            bindings[ref] = matches[0]

    stored_scripts = {
        panel.panel_id: MetricScriptPanelConfig.model_validate(panel.config).script_id
        for panel in dashboard.panels
        if panel.type == "metric_script"
    }
    candidates: dict[str, list[str]] = {}
    for panel in bundle.dashboard.panels:
        ref = panel.config.get("script_ref") if panel.type == "metric_script" else None
        script_id = stored_scripts.get(panel.panel_id)
        if isinstance(ref, str) and script_id in visible:
            found = candidates.setdefault(ref, [])
            if script_id not in found:
                found.append(script_id)
    warnings: list[DashboardBundleIssue] = []
    for i, spec in enumerate(bundle.scripts):
        found = candidates.get(spec.ref, [])
        if spec.ref in bindings or not found:
            continue
        if len(found) == 1:
            bindings[spec.ref] = found[0]
            continue
        warnings.append(
            DashboardBundleIssue(
                path=f"scripts.{i}",
                message=(
                    f"the panels using ref '{spec.ref}' pinned different scripts "
                    f"({', '.join(found)}); it is saved as a new script unless "
                    "script_bindings names one"
                ),
            )
        )
    return bindings, warnings
