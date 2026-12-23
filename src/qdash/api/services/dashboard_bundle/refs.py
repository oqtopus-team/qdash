"""Deterministic script refs for exported bundles.

Export names each pinned ``(script_id, revision)`` of a dashboard by a ref derived from the
script name. Apply derives the same refs from the stored dashboard, so a bundle exported,
edited and applied back maps its refs to the same scripts without explicit bindings.
"""

from __future__ import annotations

import re

from qdash.datamodel.dashboard import DashboardPanelModel, MetricScriptPanelConfig

MAX_SLUG_LENGTH = 32
"""Leaves room for revision and collision suffixes within the 64-character ref limit."""
_NON_REF = re.compile(r"[^a-z0-9_-]+")

ScriptPinKey = tuple[str, int]
"""A ``(script_id, script_revision)`` pinned by a panel."""


def _slug(name: str) -> str:
    slug = _NON_REF.sub("-", name.lower()).strip("-_")[:MAX_SLUG_LENGTH].strip("-_")
    return slug or "script"


def pinned_keys(panels: list[DashboardPanelModel]) -> list[ScriptPinKey]:
    """Pinned ``(script_id, revision)`` pairs of stored panels, in first-use order."""
    keys: list[ScriptPinKey] = []
    for panel in panels:
        if panel.type != "metric_script":
            continue
        config = MetricScriptPanelConfig.model_validate(panel.config)
        key = (config.script_id, config.script_revision)
        if key not in keys:
            keys.append(key)
    return keys


def derive_script_refs(
    keys: list[ScriptPinKey], script_names: dict[str, str]
) -> dict[ScriptPinKey, str]:
    """Name each pinned key by a ref unique within the bundle.

    The ref is the slug of the script name; a script pinned at several revisions gets a
    ``-r<revision>`` suffix per revision, and a later collision gets ``-2``, ``-3`` and so on.
    Scripts missing from ``script_names`` are named after their ID.
    """
    revisions: dict[str, int] = {}
    for script_id, _ in keys:
        revisions[script_id] = revisions.get(script_id, 0) + 1
    refs: dict[ScriptPinKey, str] = {}
    used: set[str] = set()
    for script_id, revision in keys:
        base = _slug(script_names.get(script_id, script_id))
        if revisions[script_id] > 1:
            base = f"{base}-r{revision}"
        ref = base
        counter = 2
        while ref in used:
            ref = f"{base}-{counter}"
            counter += 1
        used.add(ref)
        refs[(script_id, revision)] = ref
    return refs
