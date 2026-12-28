"""Tests for dashboard bundle validate, apply and export endpoints."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from fastapi import HTTPException
from pymongo.errors import NetworkTimeout

from qdash.api.schemas.metric_script import MAX_REVISIONS
from qdash.api.services.dashboard_bundle.refs import derive_script_refs
from qdash.api.services.dashboard_service import DashboardService
from qdash.api.services.metric_script_service import MetricScriptService
from qdash.datamodel.project import ProjectRole
from qdash.dbmodel.workspace.dashboard import DashboardDocument
from qdash.dbmodel.workspace.metric_script import MetricScriptDocument
from qdash.repository.dashboard import MongoDashboardRepository
from qdash.repository.metric_script import MongoMetricScriptRepository
from tests.qdash.api.routers.test_dashboard import (
    _create_project_member,
    _create_project_owner,
)

RATIO = """\
from qdash_metrics import Parameter, metric


@metric(
    title="Scaled frequency",
    unit="GHz",
    parameters={"factor": Parameter(default=1.0, min=0, label="Factor")},
)
def scaled_frequency(target, ctx):
    return ctx.data["qubit_frequency"][target].latest() * ctx.params["factor"]
"""

TREND = """\
from qdash_metrics import metric


@metric(title="Frequency trend", unit="GHz", result="series")
def frequency_trend(target, ctx):
    return ctx.data["qubit_frequency"][target].daily().median()
"""

BROKEN = "from qdash_metrics import metric\n\ndef broken(:\n"


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.qdash.api.metric_runtime.fakes import install_inprocess_runtime

    install_inprocess_runtime(monkeypatch)


def _script_panel(ref: str = "ratio", **config: Any) -> dict[str, Any]:
    return {
        "panel_id": "s1",
        "type": "metric_script",
        "title": "Scaled",
        "layout": {"x": 0, "y": 0, "w": 6, "h": 4},
        "config": {
            "script_ref": ref,
            "metric_id": "scaled_frequency",
            "params": {"factor": 2.0},
            "view": "map",
            **config,
        },
    }


def _pinned_panel(panel_id: str, script_id: str, revision: int = 1) -> dict[str, Any]:
    """A stored-form metric_script panel, pinned to ``script_id`` as a dashboard save sends it."""
    config: dict[str, Any] = {
        "script_id": script_id,
        "script_revision": revision,
        "metric_id": "scaled_frequency",
        "params": {"factor": 2.0},
        "view": "map",
    }
    return {
        "panel_id": panel_id,
        "type": "metric_script",
        "title": "Scaled",
        "layout": {"x": 0, "y": 8, "w": 6, "h": 4},
        "config": config,
    }


def _bundle(**dashboard: Any) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "dashboard": {
            "name": "Bundle board",
            "description": "From code",
            "visibility": "project",
            "chip_id": "chip-1",
            "panels": [
                _script_panel(),
                {
                    "panel_id": "m1",
                    "type": "markdown",
                    "title": "Notes",
                    "layout": {"x": 6, "y": 0, "w": 6, "h": 2},
                    "config": {"content": "# Notes"},
                },
            ],
            **dashboard,
        },
        "scripts": [
            {"ref": "ratio", "name": "Ratio", "visibility": "project", "source": RATIO},
        ],
    }


def _post(client: Any, action: str, headers: dict[str, str], bundle: Any, **target: Any) -> Any:
    return client.post(
        f"/dashboards/bundles/{action}", json={"bundle": bundle, **target}, headers=headers
    )


def _apply(client: Any, headers: dict[str, str], bundle: Any, **target: Any) -> dict[str, Any]:
    response = _post(client, "apply", headers, bundle, **target)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _export(client: Any, headers: dict[str, str], dashboard_id: str) -> dict[str, Any]:
    response = client.get(f"/dashboards/{dashboard_id}/export", headers=headers)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _stored_script(script_id: str) -> MetricScriptDocument:
    doc = MetricScriptDocument.find_one({"script_id": script_id}).run()
    assert doc is not None
    return doc


def _counts() -> tuple[int, int]:
    return (
        len(list(MetricScriptDocument.find({}).run())),
        len(list(DashboardDocument.find({}).run())),
    )


def _messages(body: dict[str, Any]) -> list[str]:
    return [f"{e['path']}: {e['message']}" for e in body["errors"]]


def test_validate_reports_the_plan_and_writes_nothing(test_client, init_db, runtime):
    owner = _create_project_owner()
    response = _post(test_client, "validate", owner, _bundle())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["errors"] == []
    assert body["dashboard_action"] == "create"
    [script] = body["scripts"]
    assert script["ref"] == "ratio"
    assert script["action"] == "create"
    assert script["script_id"] is None
    assert [m["id"] for m in script["metrics"]] == ["scaled_frequency"]
    assert _counts() == (0, 0)


def test_validate_collects_every_bundle_error(test_client, init_db, runtime):
    owner = _create_project_owner()
    bundle = _bundle()
    bundle["scripts"].append({"ref": "broken", "name": "Broken", "source": BROKEN})
    bundle["scripts"].append({"ref": "ratio", "name": "Dup", "source": RATIO})
    bundle["dashboard"]["panels"] = [
        _script_panel("missing"),
        {**_script_panel(), "panel_id": "s2", "layout": {"x": 6, "y": 0, "w": 6, "h": 4}},
        _script_panel(metric_id="nope") | {"panel_id": "s3"},
        _script_panel(script_id="metric_x", script_revision=1) | {"panel_id": "s4"},
        _script_panel(view="timeseries") | {"panel_id": "s5"},
        _script_panel(params={"factor": "high"}) | {"panel_id": "s6"},
        {
            "panel_id": "q1",
            "type": "qubit_metric",
            "layout": {"x": 0, "y": 8, "w": 4, "h": 2},
            "config": {},
        },
        {
            "panel_id": "q1",
            "type": "markdown",
            "layout": {"x": 4, "y": 8, "w": 4, "h": 2},
            "config": {},
        },
    ]
    body = _post(test_client, "validate", owner, bundle).json()
    assert body["ok"] is False
    errors = "\n".join(_messages(body))
    assert "scripts.1.source: script 'broken' does not compile" in errors
    assert "scripts.1.visibility" in errors  # private script on a shared dashboard
    assert "scripts.2.ref: duplicate script ref 'ratio'" in errors
    assert "panels.0.config.script_ref: no bundle script has ref 'missing'" in errors
    assert "panels.2.config: unknown metric 'nope' in script 'ratio'" in errors
    assert "panels.3.config: bundle panels name their script by script_ref" in errors
    assert "panels.4.config: metric 'scaled_frequency' returns one value per target" in errors
    assert "panels.5.config" in errors
    assert "panels.6.config: metric: Field required" in errors
    assert "panels.7.panel_id: duplicate panel_id 'q1'" in errors
    # s1 is missing, so s2 covers the same cell as s3 to s6.
    assert any("overlaps" in w["message"] for w in body["warnings"])
    assert any(w["path"] == "scripts.1" for w in body["warnings"])  # unused script
    assert _counts() == (0, 0)

    applied = _post(test_client, "apply", owner, bundle)
    assert applied.status_code == 422
    assert "Invalid dashboard bundle" in applied.json()["detail"]
    assert _counts() == (0, 0)


def test_bundle_shape_is_checked_by_the_schema(test_client, init_db):
    owner = _create_project_owner()
    future = _bundle()
    future["schema_version"] = 2
    assert _post(test_client, "validate", owner, future).status_code == 422
    wide = _bundle()
    wide["dashboard"]["panels"][0]["layout"] = {"x": 8, "y": 0, "w": 6, "h": 4}
    assert _post(test_client, "validate", owner, wide).status_code == 422
    bad_ref = _bundle()
    bad_ref["scripts"][0]["ref"] = "Not A Ref"
    assert _post(test_client, "validate", owner, bad_ref).status_code == 422


def test_series_panel_targets_are_normalized(test_client, init_db, runtime):
    owner = _create_project_owner()
    bundle = _bundle()
    bundle["scripts"].append(
        {"ref": "trend", "name": "Trend", "visibility": "project", "source": TREND}
    )
    bundle["dashboard"]["panels"].append(
        {
            "panel_id": "t1",
            "type": "metric_script",
            "layout": {"x": 0, "y": 4, "w": 12, "h": 4},
            "config": {
                "script_ref": "trend",
                "metric_id": "frequency_trend",
                "view": "timeseries",
                "targets": [" 3", "1"],
            },
        }
    )
    applied = _apply(test_client, owner, bundle)
    panel = applied["dashboard"]["panels"][2]
    assert panel["config"]["targets"] == ["3", "1"]
    exported = _export(test_client, owner, applied["dashboard"]["dashboard_id"])
    assert exported["bundle"]["dashboard"]["panels"][2]["config"]["script_ref"] == "trend"


def test_apply_creates_scripts_and_a_pinned_dashboard(test_client, init_db, runtime):
    owner = _create_project_owner()
    applied = _apply(test_client, owner, _bundle())
    assert applied["dashboard_action"] == "create"
    [script] = applied["scripts"]
    assert script["action"] == "create"
    assert script["revision"] == 1
    dashboard = applied["dashboard"]
    assert dashboard["visibility"] == "project"
    assert dashboard["chip_id"] == "chip-1"
    config = dashboard["panels"][0]["config"]
    assert config["script_id"] == script["script_id"]
    assert config["script_revision"] == 1
    assert "script_ref" not in config
    stored = _stored_script(script["script_id"])
    assert stored.visibility == "project"
    assert stored.pins[dashboard["dashboard_id"]].revisions == [1]
    assert stored.pins[dashboard["dashboard_id"]].shared is True


def test_reapplying_onto_the_dashboard_is_idempotent(test_client, init_db, runtime):
    owner = _create_project_owner()
    first = _apply(test_client, owner, _bundle())
    dashboard_id = first["dashboard"]["dashboard_id"]
    again = _apply(test_client, owner, _bundle(), dashboard_id=dashboard_id)
    assert again["dashboard_action"] == "update"
    [script] = again["scripts"]
    assert script["action"] == "reuse"
    assert script["script_id"] == first["scripts"][0]["script_id"]
    assert _stored_script(script["script_id"]).revision == 1
    assert _counts() == (1, 1)


def test_export_validate_apply_round_trip(test_client, init_db, runtime):
    owner = _create_project_owner()
    first = _apply(test_client, owner, _bundle())
    dashboard_id = first["dashboard"]["dashboard_id"]
    script_id = first["scripts"][0]["script_id"]

    exported = _export(test_client, owner, dashboard_id)
    assert exported["dashboard_id"] == dashboard_id
    assert exported["version"] == first["dashboard"]["version"]
    assert exported["script_bindings"] == {"ratio": script_id}
    bundle = exported["bundle"]
    assert bundle["schema_version"] == 1
    [script] = bundle["scripts"]
    assert script["ref"] == "ratio"
    assert script["source"] == _stored_script(script_id).source
    config = bundle["dashboard"]["panels"][0]["config"]
    assert config["script_ref"] == "ratio"
    assert "script_id" not in config and "script_revision" not in config

    checked = _post(test_client, "validate", owner, bundle, dashboard_id=dashboard_id).json()
    assert checked["ok"] is True, checked
    assert checked["dashboard_action"] == "update"
    assert [s["action"] for s in checked["scripts"]] == ["reuse"]

    reapplied = _apply(
        test_client, owner, bundle, dashboard_id=dashboard_id, expected_version=exported["version"]
    )
    assert reapplied["scripts"][0]["action"] == "reuse"
    assert _stored_script(script_id).revision == 1
    assert _export(test_client, owner, dashboard_id)["bundle"] == bundle

    # The same bundle builds an equivalent dashboard in another project.
    other = _create_project_owner(project_id="bundle_other", username="other_owner")
    copied = _apply(test_client, other, bundle)
    assert copied["scripts"][0]["action"] == "create"
    assert copied["scripts"][0]["script_id"] != script_id
    assert _export(test_client, other, copied["dashboard"]["dashboard_id"])["bundle"] == bundle


def test_edited_source_adds_a_revision_and_moves_the_pin(test_client, init_db, runtime):
    owner = _create_project_owner()
    first = _apply(test_client, owner, _bundle())
    dashboard_id = first["dashboard"]["dashboard_id"]
    script_id = first["scripts"][0]["script_id"]
    exported = _export(test_client, owner, dashboard_id)
    bundle = copy.deepcopy(exported["bundle"])
    bundle["scripts"][0]["source"] = RATIO + "\n# tuned\n"

    applied = _apply(test_client, owner, bundle, dashboard_id=dashboard_id)
    [script] = applied["scripts"]
    assert script == {**script, "action": "update", "script_id": script_id, "revision": 2}
    assert applied["dashboard"]["panels"][0]["config"]["script_revision"] == 2
    assert _stored_script(script_id).pins[dashboard_id].revisions == [2]

    # Going back to the original source pins the existing revision 1 again.
    reverted = _apply(test_client, owner, exported["bundle"], dashboard_id=dashboard_id)
    assert reverted["scripts"][0]["action"] == "reuse"
    assert reverted["scripts"][0]["revision"] == 1
    assert _stored_script(script_id).revision == 2


def test_explicit_bindings_reuse_an_existing_script(test_client, init_db, runtime):
    owner = _create_project_owner()
    created = test_client.post(
        "/metric-scripts",
        json={"name": "Ratio", "visibility": "project", "source": RATIO},
        headers=owner,
    ).json()
    bundle = _bundle()
    applied = _apply(test_client, owner, bundle, script_bindings={"ratio": created["script_id"]})
    assert applied["scripts"][0]["action"] == "reuse"
    assert applied["scripts"][0]["script_id"] == created["script_id"]
    assert _counts() == (1, 1)

    unknown = _post(test_client, "validate", owner, bundle, script_bindings={"other": "x"})
    assert "script_bindings.other" in "\n".join(_messages(unknown.json()))
    missing = _post(test_client, "validate", owner, bundle, script_bindings={"ratio": "x"})
    assert "metric script 'x' not found" in "\n".join(_messages(missing.json()))


def test_apply_respects_dashboard_and_script_permissions(test_client, init_db, runtime):
    owner = _create_project_owner()
    editor = _create_project_member(username="bundle_editor")
    viewer = _create_project_member(username="bundle_viewer", role=ProjectRole.VIEWER)
    shared = _apply(test_client, owner, _bundle())
    dashboard_id = shared["dashboard"]["dashboard_id"]
    private = _apply(test_client, owner, _bundle(visibility="private"))

    assert _post(test_client, "apply", viewer, _bundle()).status_code == 403
    assert _post(test_client, "validate", viewer, _bundle()).status_code == 403
    target = {"dashboard_id": dashboard_id}
    assert _post(test_client, "apply", editor, _bundle(), **target).status_code == 403
    hidden = {"dashboard_id": private["dashboard"]["dashboard_id"]}
    assert _post(test_client, "apply", editor, _bundle(), **hidden).status_code == 404

    # Viewers may export a shared dashboard; an editor may build a copy from it but may not
    # change the owner's script through a binding.
    exported = _export(test_client, viewer, dashboard_id)
    edited = copy.deepcopy(exported["bundle"])
    edited["scripts"][0]["source"] = RATIO + "\n# editor\n"
    refused = _post(
        test_client, "validate", editor, edited, script_bindings=exported["script_bindings"]
    ).json()
    assert refused["ok"] is False
    assert "only its owner or a project owner" in "\n".join(_messages(refused))
    reused = _apply(
        test_client, editor, exported["bundle"], script_bindings=exported["script_bindings"]
    )
    assert reused["scripts"][0]["action"] == "reuse"
    assert reused["dashboard"]["owner_username"] == "bundle_editor"


def test_export_needs_every_script_to_be_visible(test_client, init_db, runtime):
    owner = _create_project_owner()
    editor = _create_project_member(username="bundle_editor")
    shared = _apply(test_client, editor, _bundle())
    dashboard_id = shared["dashboard"]["dashboard_id"]
    assert _export(test_client, owner, dashboard_id)["bundle"]["scripts"][0]["ref"] == "ratio"
    # Legacy data: a shared dashboard whose script is no longer visible to the caller.
    MetricScriptDocument.get_collection().update_one(
        {"script_id": shared["scripts"][0]["script_id"]}, {"$set": {"visibility": "private"}}
    )
    hidden = test_client.get(f"/dashboards/{dashboard_id}/export", headers=owner)
    assert hidden.status_code == 403
    assert "cannot view" in hidden.json()["detail"]
    assert _export(test_client, editor, dashboard_id)["bundle"]["scripts"][0]["ref"] == "ratio"
    assert test_client.get("/dashboards/dash_missing/export", headers=owner).status_code == 404


def test_stale_expected_version_is_a_conflict(test_client, init_db, runtime):
    owner = _create_project_owner()
    first = _apply(test_client, owner, _bundle())
    dashboard_id = first["dashboard"]["dashboard_id"]
    stale = {"dashboard_id": dashboard_id, "expected_version": first["dashboard"]["version"] + 1}
    assert _post(test_client, "validate", owner, _bundle(), **stale).status_code == 409
    assert _post(test_client, "apply", owner, _bundle(), **stale).status_code == 409
    orphan = _post(test_client, "validate", owner, _bundle(), expected_version=0).json()
    assert "expected_version" in "\n".join(_messages(orphan))


def test_refused_dashboard_save_removes_created_scripts(
    test_client, init_db, runtime, monkeypatch: pytest.MonkeyPatch
):
    owner = _create_project_owner()

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise HTTPException(status_code=422, detail="dashboard refused")

    monkeypatch.setattr(DashboardService, "create", refuse)
    assert _post(test_client, "apply", owner, _bundle()).status_code == 422
    assert _counts() == (0, 0)


def _two_ref_bundle(first: str, second: str, script_id: str) -> tuple[dict[str, Any], Any]:
    """A bundle with two refs bound to one script, each used by a panel."""
    bundle = _bundle()
    bundle["scripts"] = [
        {"ref": "first", "name": "Ratio", "visibility": "project", "source": first},
        {"ref": "second", "name": "Ratio", "visibility": "project", "source": second},
    ]
    panel = _script_panel("second") | {"panel_id": "s2", "layout": {"x": 6, "y": 0, "w": 6, "h": 4}}
    bundle["dashboard"]["panels"] = [_script_panel("first"), panel]
    return bundle, {"first": script_id, "second": script_id}


def test_apply_keeps_a_reused_revision_when_a_new_one_reaches_the_cap(
    test_client, init_db, runtime
):
    owner = _create_project_owner()
    created = test_client.post(
        "/metric-scripts",
        json={"name": "Ratio", "visibility": "project", "source": RATIO},
        headers=owner,
    ).json()
    script_id = created["script_id"]
    for i in range(2, MAX_REVISIONS + 1):
        saved = test_client.patch(
            f"/metric-scripts/{script_id}", json={"source": RATIO + f"\n# v{i}\n"}, headers=owner
        )
        assert saved.status_code == 200, saved.text
    assert len(_stored_script(script_id).revisions) == MAX_REVISIONS

    # 'first' reuses revision 1; 'second' saves revision 51, which must not evict it.
    bundle, bindings = _two_ref_bundle(RATIO, RATIO + "\n# new\n", script_id)
    checked = _post(test_client, "validate", owner, bundle, script_bindings=bindings).json()
    assert checked["ok"] is True, checked
    applied = _apply(test_client, owner, bundle, script_bindings=bindings)
    revisions = {s["ref"]: s["revision"] for s in applied["scripts"]}
    assert revisions == {"first": 1, "second": MAX_REVISIONS + 1}
    stored = _stored_script(script_id)
    assert stored.find_revision(1) is not None
    assert len(stored.revisions) == MAX_REVISIONS
    assert stored.pins[applied["dashboard"]["dashboard_id"]].revisions == [1, MAX_REVISIONS + 1]


def test_failed_dashboard_update_leaves_no_undeletable_script(
    test_client, init_db, runtime, monkeypatch: pytest.MonkeyPatch
):
    owner = _create_project_owner()
    first = _apply(test_client, owner, _bundle())
    dashboard_id = first["dashboard"]["dashboard_id"]
    bundle = _bundle()
    bundle["scripts"].append(
        {"ref": "fresh", "name": "Fresh", "visibility": "project", "source": RATIO + "\n# f\n"}
    )
    bundle["dashboard"]["panels"].append(
        _script_panel("fresh") | {"panel_id": "s2", "layout": {"x": 0, "y": 4, "w": 6, "h": 4}}
    )

    # A concurrent save of the dashboard wins the compare-and-set after the pins are added.
    with monkeypatch.context() as patch:
        patch.setattr(MongoDashboardRepository, "save_if_unchanged", lambda *_a, **_k: False)
        lost = _post(test_client, "apply", owner, bundle, dashboard_id=dashboard_id)
    assert lost.status_code == 409, lost.text
    assert _counts() == (1, 1)
    kept = _stored_script(first["scripts"][0]["script_id"])
    assert dashboard_id in kept.pins

    retried = _apply(test_client, owner, bundle, dashboard_id=dashboard_id)
    assert _counts() == (2, 1)
    fresh = next(s for s in retried["scripts"] if s["ref"] == "fresh")
    assert _stored_script(fresh["script_id"]).pins[dashboard_id].revisions == [1]

    # Once the panel is gone, nothing stale keeps the script from being deleted.
    bundle["scripts"].pop()
    bundle["dashboard"]["panels"].pop()
    _apply(test_client, owner, bundle, dashboard_id=dashboard_id)
    deleted = test_client.delete(f"/metric-scripts/{fresh['script_id']}", headers=owner)
    assert deleted.status_code == 200, deleted.text


def test_failed_dashboard_update_keeps_a_new_script_another_dashboard_pins(
    test_client, init_db, runtime, monkeypatch: pytest.MonkeyPatch
):
    owner = _create_project_owner()
    target = _apply(test_client, owner, _bundle())["dashboard"]["dashboard_id"]
    fresh_source = RATIO + "\n# f\n"
    bundle = _bundle()
    bundle["scripts"].append(
        {"ref": "fresh", "name": "Fresh", "visibility": "project", "source": fresh_source}
    )
    bundle["dashboard"]["panels"].append(
        _script_panel("fresh") | {"panel_id": "s2", "layout": {"x": 0, "y": 4, "w": 6, "h": 4}}
    )
    original = DashboardService.update
    pinned_by: list[str] = []

    def update_then_lose(
        self: DashboardService, ctx: Any, dashboard_id: str, body: Any, **kwargs: Any
    ) -> Any:
        # Another dashboard starts using the new script before this save loses its race.
        script_id = body.panels[2].config["script_id"]
        other_bundle = _bundle()
        other_bundle["scripts"][0] |= {"name": "Fresh", "source": fresh_source}
        other = _apply(test_client, owner, other_bundle, script_bindings={"ratio": script_id})
        assert other["scripts"][0]["action"] == "reuse"
        pinned_by.append(other["dashboard"]["dashboard_id"])
        with monkeypatch.context() as patch:
            patch.setattr(MongoDashboardRepository, "save_if_unchanged", lambda *_a, **_k: False)
            return original(self, ctx, dashboard_id, body, **kwargs)

    monkeypatch.setattr(DashboardService, "update", update_then_lose)
    lost = _post(test_client, "apply", owner, bundle, dashboard_id=target)
    assert lost.status_code == 409, lost.text
    assert _counts() == (2, 2)
    survivor = MetricScriptDocument.find_one({"name": "Fresh"}).run()
    assert survivor is not None
    # Cleanup never narrows pins: the other dashboard's pin stays, and so does the lost
    # update's own surplus pin.
    assert set(survivor.pins) == {pinned_by[0], target}


def _fresh_bundle() -> dict[str, Any]:
    """``_bundle()`` plus a second panel that uses a new script, 'fresh'."""
    bundle = _bundle()
    bundle["scripts"].append(
        {"ref": "fresh", "name": "Fresh", "visibility": "project", "source": RATIO + "\n# f\n"}
    )
    bundle["dashboard"]["panels"].append(
        _script_panel("fresh") | {"panel_id": "s2", "layout": {"x": 0, "y": 4, "w": 6, "h": 4}}
    )
    return bundle


def _lose_next_dashboard_save(monkeypatch: pytest.MonkeyPatch, before: Any = None) -> None:
    """Make the next dashboard compare-and-set fail, as if another save landed first."""
    original = MongoDashboardRepository.save_if_unchanged
    calls: list[int] = []

    def save(self: MongoDashboardRepository, doc: Any, *, version: int) -> bool:
        calls.append(version)
        if len(calls) > 1:
            return original(self, doc, version=version)
        if before is not None:
            before(doc)
        return False

    monkeypatch.setattr(MongoDashboardRepository, "save_if_unchanged", save)


def test_cleanup_keeps_a_new_script_a_concurrent_save_commits(
    test_client, init_db, runtime, monkeypatch: pytest.MonkeyPatch
):
    owner = _create_project_owner()
    first = _apply(test_client, owner, _bundle())
    dashboard_id = first["dashboard"]["dashboard_id"]
    _lose_next_dashboard_save(monkeypatch)
    original = MongoMetricScriptRepository.delete_if_unchanged
    committed: list[dict[str, Any]] = []

    def commit_then_delete(self: MongoMetricScriptRepository, doc: Any, *, version: int) -> bool:
        # The worst moment: the cleanup has read the script with only its own pin, and a
        # concurrent save of the same dashboard now commits a reference to it.
        fresh = doc
        panel = _pinned_panel("w1", fresh.script_id)
        saved = test_client.patch(
            f"/dashboards/{dashboard_id}",
            json={"panels": [*first["dashboard"]["panels"], panel]},
            headers=owner,
        )
        assert saved.status_code == 200, saved.text
        committed.append(saved.json())
        return original(self, doc, version=version)

    monkeypatch.setattr(MongoMetricScriptRepository, "delete_if_unchanged", commit_then_delete)
    lost = _post(test_client, "apply", owner, _fresh_bundle(), dashboard_id=dashboard_id)
    assert lost.status_code == 409, lost.text
    [winner] = committed
    fresh_id = winner["panels"][-1]["config"]["script_id"]
    assert _stored_script(fresh_id).pins[dashboard_id].revisions == [1]
    stored = DashboardDocument.find_one({"dashboard_id": dashboard_id}).run()
    assert stored is not None
    assert fresh_id in {p.config.get("script_id") for p in stored.panels}


def test_cleanup_keeps_a_new_script_an_earlier_pending_save_pinned(
    test_client, init_db, runtime, monkeypatch: pytest.MonkeyPatch
):
    owner = _create_project_owner()
    first = _apply(test_client, owner, _bundle())
    dashboard_id = first["dashboard"]["dashboard_id"]
    bundle = _fresh_bundle()
    bundle["scripts"].append(
        {"ref": "fresh2", "name": "Fresh 2", "visibility": "project", "source": RATIO + "\n# 2\n"}
    )
    bundle["dashboard"]["panels"].append(
        _script_panel("fresh2") | {"panel_id": "s3", "layout": {"x": 6, "y": 4, "w": 6, "h": 4}}
    )
    original = DashboardService.update
    original_add_pin = MongoMetricScriptRepository.add_pin
    scripts = MongoMetricScriptRepository()
    pending: list[str] = []

    def race(self: DashboardService, ctx: Any, target: str, body: Any, **kwargs: Any) -> Any:
        # This apply pins its scripts in ID order: it pins `kept`, then fails on `gone`.
        kept, gone = sorted(body.panels[i].config["script_id"] for i in (2, 3))
        # An earlier save of the dashboard pins `kept` and is still in flight.
        assert scripts.add_pin(
            project_id=ctx.project_id,
            script_id=kept,
            dashboard_id=target,
            revisions=[1],
            shared=True,
            writer="earlier-writer",
        )
        pending.append(kept)

        def add_pin(repo: MongoMetricScriptRepository, **pin: Any) -> bool:
            added = original_add_pin(repo, **pin)
            if pin["script_id"] == kept:
                # This apply's pin took over the writer token; now another request deletes
                # `gone` after the panels were checked and before it is pinned.
                assert _stored_script(kept).pins[target].writer == pin["writer"]
                MetricScriptDocument.get_collection().delete_one({"script_id": gone})
            return added

        with monkeypatch.context() as patch:
            patch.setattr(MongoMetricScriptRepository, "add_pin", add_pin)
            return original(self, ctx, target, body, **kwargs)

    monkeypatch.setattr(DashboardService, "update", race)
    refused = _post(test_client, "apply", owner, bundle, dashboard_id=dashboard_id)
    assert refused.status_code == 422, refused.text
    [kept] = pending
    assert _stored_script(kept).pins[dashboard_id].revisions == [1]

    # The earlier save commits; the script it references is still there.
    monkeypatch.undo()
    panel = _pinned_panel("e1", kept)
    committed = test_client.patch(
        f"/dashboards/{dashboard_id}",
        json={"panels": [*first["dashboard"]["panels"], panel]},
        headers=owner,
    )
    assert committed.status_code == 200, committed.text
    assert _stored_script(kept).pins[dashboard_id].revisions == [1]


def test_lost_update_of_a_deleted_dashboard_still_conflicts_and_cleans_up(
    test_client, init_db, runtime, monkeypatch: pytest.MonkeyPatch
):
    owner = _create_project_owner()
    first = _apply(test_client, owner, _bundle())
    dashboard_id = first["dashboard"]["dashboard_id"]

    def delete_dashboard(_doc: Any) -> None:
        DashboardDocument.get_collection().delete_one({"dashboard_id": dashboard_id})

    _lose_next_dashboard_save(monkeypatch, before=delete_dashboard)
    lost = _post(test_client, "apply", owner, _fresh_bundle(), dashboard_id=dashboard_id)
    assert lost.status_code == 409, lost.text
    assert _counts() == (1, 0)
    assert MetricScriptDocument.find_one({"name": "Fresh"}).run() is None


def test_failed_unshare_after_the_dashboard_save_keeps_new_scripts(
    test_client, init_db, runtime, monkeypatch: pytest.MonkeyPatch
):
    owner = _create_project_owner()
    editor = _create_project_member(username="bundle_editor")
    dashboard_id = _apply(test_client, editor, _bundle())["dashboard"]["dashboard_id"]
    bundle = _fresh_bundle()
    bundle["dashboard"]["visibility"] = "private"
    for script in bundle["scripts"]:
        script["visibility"] = "private"
    original = MetricScriptService.update

    def refuse_unshare(self: MetricScriptService, ctx: Any, script_id: str, body: Any) -> Any:
        if body.visibility == "private":
            raise HTTPException(status_code=409, detail="unshare lost a race")
        return original(self, ctx, script_id, body)

    monkeypatch.setattr(MetricScriptService, "update", refuse_unshare)
    failed = _post(test_client, "apply", owner, bundle, dashboard_id=dashboard_id)
    assert failed.status_code == 409, failed.text
    # The editor's dashboard is now private, so the project owner cannot see it, but it was
    # saved and still uses the new script.
    stored = DashboardDocument.find_one({"dashboard_id": dashboard_id}).run()
    assert stored is not None
    assert stored.visibility == "private"
    fresh = MetricScriptDocument.find_one({"name": "Fresh"}).run()
    assert fresh is not None
    assert fresh.script_id in {p.config.get("script_id") for p in stored.panels}
    assert fresh.pins[dashboard_id].revisions == [1]


def test_timed_out_dashboard_save_keeps_new_scripts_for_a_late_commit(
    test_client, init_db, runtime, monkeypatch: pytest.MonkeyPatch
):
    owner = _create_project_owner()
    dashboard_id = _apply(test_client, owner, _bundle())["dashboard"]["dashboard_id"]
    original = MongoDashboardRepository.save_if_unchanged
    in_flight: list[tuple[MongoDashboardRepository, Any, int]] = []

    def time_out(self: MongoDashboardRepository, doc: Any, *, version: int) -> bool:
        # The write reached the server, but the acknowledgement did not come back.
        in_flight.append((self, doc.model_copy(deep=True), version))
        raise NetworkTimeout("timed out")

    monkeypatch.setattr(MongoDashboardRepository, "save_if_unchanged", time_out)
    with pytest.raises(NetworkTimeout):
        _post(test_client, "apply", owner, _fresh_bundle(), dashboard_id=dashboard_id)
    fresh = MetricScriptDocument.find_one({"name": "Fresh"}).run()
    assert fresh is not None
    assert fresh.pins[dashboard_id].revisions == [1]

    [(repo, doc, version)] = in_flight
    assert original(repo, doc, version=version)
    stored = DashboardDocument.find_one({"dashboard_id": dashboard_id}).run()
    assert stored is not None
    referenced = {p.config["script_id"] for p in stored.panels if p.type == "metric_script"}
    assert fresh.script_id in referenced
    assert all(_stored_script(script_id) for script_id in referenced)


def test_refs_pinning_two_revisions_share_one_metadata_update(test_client, init_db, runtime):
    owner = _create_project_owner()
    created = test_client.post(
        "/metric-scripts",
        json={"name": "Ratio", "visibility": "project", "source": RATIO},
        headers=owner,
    ).json()
    script_id = created["script_id"]
    bundle, bindings = _two_ref_bundle(RATIO, RATIO + "\n# r2\n", script_id)
    dashboard_id = _apply(test_client, owner, bundle, script_bindings=bindings)["dashboard"][
        "dashboard_id"
    ]
    exported = _export(test_client, owner, dashboard_id)
    assert len(exported["bundle"]["scripts"]) == 2
    assert set(exported["script_bindings"].values()) == {script_id}

    described = copy.deepcopy(exported["bundle"])
    for script in described["scripts"]:
        script["description"] = "Shared description"
    checked = _post(test_client, "validate", owner, described, dashboard_id=dashboard_id).json()
    assert checked["ok"] is True, checked
    applied = _apply(test_client, owner, described, dashboard_id=dashboard_id)
    assert [s["action"] for s in applied["scripts"]] == ["update", "update"]
    assert sorted(s["revision"] for s in applied["scripts"]) == [1, 2]
    stored = _stored_script(script_id)
    assert stored.description == "Shared description"
    assert stored.revision == 2

    # The same metadata with one new source saves one revision; the other ref keeps its own.
    renamed = copy.deepcopy(described)
    for script in renamed["scripts"]:
        script["name"] = "Ratio v2"
    renamed["scripts"][1]["source"] = RATIO + "\n# r3\n"
    applied = _apply(test_client, owner, renamed, dashboard_id=dashboard_id)
    assert [s["revision"] for s in applied["scripts"]] == [1, 3]
    stored = _stored_script(script_id)
    assert (stored.name, stored.revision) == ("Ratio v2", 3)

    conflicting = copy.deepcopy(renamed)
    conflicting["scripts"][0]["description"] = "Something else"
    two_sources = copy.deepcopy(renamed)
    two_sources["scripts"][0]["source"] = RATIO + "\n# x\n"
    two_sources["scripts"][1]["source"] = RATIO + "\n# y\n"
    for refused in (conflicting, two_sources):
        body = _post(test_client, "validate", owner, refused, dashboard_id=dashboard_id).json()
        assert body["ok"] is False
        assert "in different ways" in "\n".join(_messages(body))
        assert (
            _post(test_client, "apply", owner, refused, dashboard_id=dashboard_id).status_code
            == 422
        )
    assert _stored_script(script_id).revision == 3


def test_derived_refs_are_unique_and_stable():
    keys = [("a", 1), ("b", 3), ("a", 2), ("c", 1)]
    names = {"a": "Median ZX90!", "b": "median zx90", "c": "  "}
    assert derive_script_refs(keys, names) == {
        ("a", 1): "median-zx90-r1",
        ("b", 3): "median-zx90",
        ("a", 2): "median-zx90-r2",
        ("c", 1): "script",
    }
    assert derive_script_refs([("x", 1), ("y", 1)], {"x": "Same", "y": "Same"}) == {
        ("x", 1): "same",
        ("y", 1): "same-2",
    }
    assert derive_script_refs([("z", 1)], {}) == {("z", 1): "z"}


def test_project_isolation_of_bindings(test_client, init_db, runtime):
    owner = _create_project_owner()
    first = _apply(test_client, owner, _bundle())
    other = _create_project_owner(project_id="bundle_other", username="other_owner")
    foreign = {"ratio": first["scripts"][0]["script_id"]}
    body = _post(test_client, "validate", other, _bundle(), script_bindings=foreign).json()
    assert body["ok"] is False
    assert "not found" in "\n".join(_messages(body))
    target = {"dashboard_id": first["dashboard"]["dashboard_id"]}
    assert _post(test_client, "apply", other, _bundle(), **target).status_code == 404


def test_exported_shared_dashboard_can_be_made_private_with_its_script(
    test_client, init_db, runtime
):
    owner = _create_project_owner()
    first = _apply(test_client, owner, _bundle())
    dashboard_id = first["dashboard"]["dashboard_id"]
    script_id = first["scripts"][0]["script_id"]
    bundle = copy.deepcopy(_export(test_client, owner, dashboard_id)["bundle"])
    bundle["dashboard"]["visibility"] = "private"
    bundle["scripts"][0]["visibility"] = "private"

    checked = _post(test_client, "validate", owner, bundle, dashboard_id=dashboard_id).json()
    assert checked["ok"] is True, checked
    assert checked["scripts"][0]["action"] == "update"
    applied = _apply(test_client, owner, bundle, dashboard_id=dashboard_id)
    assert applied["dashboard"]["visibility"] == "private"
    stored = _stored_script(script_id)
    assert stored.visibility == "private"
    assert stored.revision == 1
    assert stored.pins[dashboard_id].shared is False

    # Another shared dashboard still pinning the script keeps it shared, in both endpoints.
    shared = _apply(test_client, owner, _bundle(), script_bindings={"ratio": script_id})
    assert shared["scripts"][0]["script_id"] == script_id
    blocked = _post(test_client, "validate", owner, bundle, dashboard_id=dashboard_id).json()
    assert blocked["ok"] is False
    assert "must stay shared" in "\n".join(_messages(blocked))
    assert _post(test_client, "apply", owner, bundle, dashboard_id=dashboard_id).status_code == 422


def test_reapplying_a_custom_ref_updates_the_same_script(test_client, init_db, runtime):
    owner = _create_project_owner()
    bundle = _bundle()
    bundle["scripts"][0]["ref"] = "custom"
    bundle["dashboard"]["panels"][0]["config"]["script_ref"] = "custom"
    first = _apply(test_client, owner, bundle)
    dashboard_id = first["dashboard"]["dashboard_id"]
    script_id = first["scripts"][0]["script_id"]

    again = _apply(test_client, owner, bundle, dashboard_id=dashboard_id)
    assert again["scripts"][0]["action"] == "reuse"
    assert again["scripts"][0]["script_id"] == script_id
    assert _counts() == (1, 1)

    # A new source under the custom ref is a new revision of the panel's script.
    bundle["scripts"][0]["source"] = RATIO + "\n# tuned\n"
    edited = _apply(test_client, owner, bundle, dashboard_id=dashboard_id)
    assert edited["scripts"][0]["action"] == "update"
    assert edited["scripts"][0]["script_id"] == script_id
    assert edited["scripts"][0]["revision"] == 2
    assert _counts() == (1, 1)


def test_reapplying_after_a_script_rename_keeps_the_script(test_client, init_db, runtime):
    owner = _create_project_owner()
    first = _apply(test_client, owner, _bundle())
    dashboard_id = first["dashboard"]["dashboard_id"]
    script_id = first["scripts"][0]["script_id"]
    exported = _export(test_client, owner, dashboard_id)["bundle"]
    renamed = test_client.patch(
        f"/metric-scripts/{script_id}", json={"name": "Renamed ratio"}, headers=owner
    )
    assert renamed.status_code == 200, renamed.text

    # The old export names the script 'ratio'; the new name would export as 'renamed-ratio'.
    applied = _apply(test_client, owner, exported, dashboard_id=dashboard_id)
    assert applied["scripts"][0]["script_id"] == script_id
    assert applied["scripts"][0]["action"] == "update"
    assert _stored_script(script_id).name == "Ratio"
    assert _counts() == (1, 1)

    # Renaming in the bundle, with a new source, still updates the panel's script.
    bundle = copy.deepcopy(exported)
    bundle["scripts"][0] |= {"name": "Ratio v2", "source": RATIO + "\n# v2\n"}
    applied = _apply(test_client, owner, bundle, dashboard_id=dashboard_id)
    assert applied["scripts"][0]["script_id"] == script_id
    assert _stored_script(script_id).name == "Ratio v2"
    assert _counts() == (1, 1)


def test_swapped_panels_keep_each_source_with_its_script(test_client, init_db, runtime):
    owner = _create_project_owner()
    bundle = _bundle()
    bundle["scripts"] = [
        {"ref": "a", "name": "A", "visibility": "project", "source": RATIO + "\n# a\n"},
        {"ref": "b", "name": "B", "visibility": "project", "source": RATIO + "\n# b\n"},
    ]
    second = _script_panel("b") | {"panel_id": "s2", "layout": {"x": 6, "y": 0, "w": 6, "h": 4}}
    bundle["dashboard"]["panels"] = [_script_panel("a"), second]
    first = _apply(test_client, owner, bundle)
    ids = {s["ref"]: s["script_id"] for s in first["scripts"]}
    dashboard_id = first["dashboard"]["dashboard_id"]

    swapped = copy.deepcopy(bundle)
    swapped["scripts"] = [
        {**bundle["scripts"][0], "ref": "x"},
        {**bundle["scripts"][1], "ref": "y"},
    ]
    swapped["dashboard"]["panels"][0]["config"]["script_ref"] = "y"
    swapped["dashboard"]["panels"][1]["config"]["script_ref"] = "x"
    applied = _apply(test_client, owner, swapped, dashboard_id=dashboard_id)
    assert {s["ref"]: s["script_id"] for s in applied["scripts"]} == {
        "x": ids["a"],
        "y": ids["b"],
    }
    assert all(s["action"] == "reuse" for s in applied["scripts"])
    assert applied["dashboard"]["panels"][0]["config"]["script_id"] == ids["b"]
    assert _counts() == (2, 1)


def test_ambiguous_panel_match_creates_a_new_script_with_a_warning(test_client, init_db, runtime):
    owner = _create_project_owner()
    bundle = _bundle()
    bundle["scripts"] = [
        {"ref": "a", "name": "A", "visibility": "project", "source": RATIO + "\n# a\n"},
        {"ref": "b", "name": "B", "visibility": "project", "source": RATIO + "\n# b\n"},
    ]
    second = _script_panel("b") | {"panel_id": "s2", "layout": {"x": 6, "y": 0, "w": 6, "h": 4}}
    bundle["dashboard"]["panels"] = [_script_panel("a"), second]
    dashboard_id = _apply(test_client, owner, bundle)["dashboard"]["dashboard_id"]

    merged = copy.deepcopy(bundle)
    merged["scripts"] = [{**bundle["scripts"][0], "ref": "m", "source": RATIO + "\n# m\n"}]
    for panel in merged["dashboard"]["panels"]:
        panel["config"]["script_ref"] = "m"
    checked = _post(test_client, "validate", owner, merged, dashboard_id=dashboard_id).json()
    assert checked["ok"] is True, checked
    assert checked["scripts"][0]["action"] == "create"
    assert any("pinned different scripts" in w["message"] for w in checked["warnings"])


def test_dashboard_with_many_scripts_round_trips(test_client, init_db, runtime):
    owner = _create_project_owner()
    count = 21
    bundle = _bundle(
        panels=[
            _script_panel(f"r{i}")
            | {"panel_id": f"s{i}", "layout": {"x": 0, "y": i, "w": 12, "h": 1}}
            for i in range(count)
        ]
    )
    bundle["scripts"] = [
        {
            "ref": f"r{i}",
            "name": f"Ratio {i}",
            "visibility": "project",
            "source": RATIO + f"\n# variant {i}\n",
        }
        for i in range(count)
    ]
    first = _apply(test_client, owner, bundle)
    dashboard_id = first["dashboard"]["dashboard_id"]
    assert len(first["scripts"]) == count

    exported = _export(test_client, owner, dashboard_id)
    assert len(exported["bundle"]["scripts"]) == count
    checked = _post(
        test_client, "validate", owner, exported["bundle"], dashboard_id=dashboard_id
    ).json()
    assert checked["ok"] is True, checked
    assert {s["action"] for s in checked["scripts"]} == {"reuse"}
    _apply(test_client, owner, exported["bundle"], dashboard_id=dashboard_id)
    assert _counts() == (count, 1)


def test_identical_sources_do_not_collapse_custom_refs(test_client, init_db, runtime):
    owner = _create_project_owner()
    bundle = _bundle()
    bundle["scripts"] = [
        {"ref": "custom-a", "name": "Alpha", "visibility": "project", "source": RATIO},
        {"ref": "custom-b", "name": "Beta", "visibility": "project", "source": RATIO},
    ]
    second = _script_panel("custom-b") | {
        "panel_id": "s2",
        "layout": {"x": 6, "y": 0, "w": 6, "h": 4},
    }
    bundle["dashboard"]["panels"] = [_script_panel("custom-a"), second]
    first = _apply(test_client, owner, bundle)
    ids = {s["ref"]: s["script_id"] for s in first["scripts"]}
    assert ids["custom-a"] != ids["custom-b"]
    dashboard_id = first["dashboard"]["dashboard_id"]

    checked = _post(test_client, "validate", owner, bundle, dashboard_id=dashboard_id).json()
    assert checked["ok"] is True, checked
    assert checked["warnings"] == []
    applied = _apply(test_client, owner, bundle, dashboard_id=dashboard_id)
    assert {s["ref"]: s["script_id"] for s in applied["scripts"]} == ids
    assert [s["action"] for s in applied["scripts"]] == ["reuse", "reuse"]
    assert _stored_script(ids["custom-a"]).name == "Alpha"
    assert _stored_script(ids["custom-b"]).name == "Beta"
    assert _counts() == (2, 1)
