"""Admins read, change, and reset which events the hooks of enabled plugins receive."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from importlib.metadata import EntryPoints
from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache as clear_plugins_config_cache
from qdash.common.plugins import clear_plugin_registry_cache, register_plugin
from qdash.common.plugins import registry as plugin_registry
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.user import SystemRole
from qdash.dbmodel.identity.user import UserDocument
from qdash.dbmodel.plugin_hook_policy import allows_hook_delivery
from qdash.dbmodel.workspace.plugin_hook_setting import PluginHookSettingDocument
from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, HookSpec, PluginSpec

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from fastapi.testclient import TestClient

ADMIN = {"Authorization": "Bearer admin-token"}
USER = {"Authorization": "Bearer user-token"}
LIST_URL = "/admin/plugins/hooks"
HOOK_URL = "/admin/plugins/my-lab/hooks/notify"
DEFAULT = {
    "plugin_id": "my-lab",
    "plugin_name": "My lab",
    "hook_name": "notify",
    "subscribed_events": ["task.failed", "task.completed"],
    "subscribes_to_all": False,
    "enabled": True,
    "muted_until": None,
    "is_muted": False,
    "events": None,
    "is_overridden": False,
    "updated_at": None,
    "updated_by": None,
}


def _plugin(plugin_id: str, name: str, *hooks: HookSpec) -> PluginSpec:
    return PluginSpec(
        id=plugin_id,
        name=name,
        version="1.0.0",
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        hooks=hooks,
    )


def _hook(name: str, *events: str) -> HookSpec:
    return HookSpec(name=name, target="qdash_test_never_imported.hooks:hook", events=events)


@pytest.fixture(autouse=True)
def _plugins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    (tmp_path / "app").mkdir()
    (tmp_path / "app/plugins.yaml").write_text(
        "plugins:\n  off-lab:\n    enabled: false\n", encoding="utf-8"
    )
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(plugin_registry, "entry_points", EntryPoints(()).select)
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()
    clear_plugin_registry_cache()
    register_plugin(_plugin("my-lab", "My lab", _hook("notify", "task.failed", "task.completed")))
    register_plugin(_plugin("all-lab", "All lab", _hook("everything"), _hook("any", "*")))
    register_plugin(_plugin("off-lab", "Off lab", _hook("notify", "task.failed")))
    register_plugin(_plugin("bare-lab", "Bare lab"))
    yield
    clear_plugin_registry_cache()
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()


@pytest.fixture(autouse=True)
def _users(init_db: Any) -> None:
    for username, role in (("admin", SystemRole.ADMIN), ("user", SystemRole.USER)):
        UserDocument(
            username=username,
            hashed_password="hashed",
            access_token=f"{username}-token",
            system_role=role,
            system_info=SystemInfoModel(),
        ).insert()


def test_list_returns_the_hooks_of_enabled_plugins(test_client: TestClient) -> None:
    response = test_client.get(LIST_URL, headers=ADMIN)

    assert response.status_code == 200, response.text
    hooks = response.json()["hooks"]
    assert [(hook["plugin_id"], hook["hook_name"]) for hook in hooks] == [
        ("all-lab", "any"),
        ("all-lab", "everything"),
        ("my-lab", "notify"),
    ]
    assert hooks[2] == DEFAULT
    for hook in hooks[:2]:
        assert hook["subscribes_to_all"] is True
        assert "agent.session" in hook["subscribed_events"]
        assert "*" not in hook["subscribed_events"]
        assert "task.before_run" not in hook["subscribed_events"]


def test_update_stores_the_settings_and_applies_them_at_once(test_client: TestClient) -> None:
    assert allows_hook_delivery("my-lab", "notify", "task.completed")
    muted_until = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=1)

    response = test_client.put(
        HOOK_URL,
        headers=ADMIN,
        json={
            "enabled": True,
            "muted_until": muted_until.isoformat(),
            "events": ["task.failed", "task.failed"],
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert datetime.fromisoformat(body["muted_until"]) == muted_until
    assert datetime.fromisoformat(body["updated_at"]).tzinfo is not None
    assert body | {"muted_until": None, "updated_at": None} == DEFAULT | {
        "is_muted": True,
        "events": ["task.failed"],
        "is_overridden": True,
        "updated_by": "admin",
    }
    assert test_client.get(LIST_URL, headers=ADMIN).json()["hooks"][2] == body
    assert not allows_hook_delivery("my-lab", "notify", "task.failed")

    # A replacement clears what it omits.
    response = test_client.put(HOOK_URL, headers=ADMIN, json={"enabled": False})

    body = response.json()
    assert (body["enabled"], body["muted_until"], body["events"]) == (False, None, None)
    assert PluginHookSettingDocument.count() == 1


def test_a_mute_in_the_past_is_not_muted(test_client: TestClient) -> None:
    response = test_client.put(
        HOOK_URL, headers=ADMIN, json={"enabled": True, "muted_until": "2020-01-01T00:00:00Z"}
    )

    assert response.json()["is_muted"] is False
    assert allows_hook_delivery("my-lab", "notify", "task.failed")


def test_reset_removes_the_override(test_client: TestClient) -> None:
    test_client.put(HOOK_URL, headers=ADMIN, json={"enabled": False})
    assert not allows_hook_delivery("my-lab", "notify", "task.failed")

    for _ in range(2):
        response = test_client.delete(HOOK_URL, headers=ADMIN)
        assert (response.status_code, response.json()) == (200, DEFAULT)

    assert PluginHookSettingDocument.count() == 0
    assert allows_hook_delivery("my-lab", "notify", "task.failed")


def test_events_must_be_subscribed_events(test_client: TestClient) -> None:
    response = test_client.put(
        HOOK_URL, headers=ADMIN, json={"enabled": True, "events": ["task.failed", "task.typo"]}
    )

    assert response.status_code == 400
    assert "task.typo" in response.json()["detail"]
    assert PluginHookSettingDocument.count() == 0


@pytest.mark.parametrize("hook", ["any", "everything"])
def test_a_hook_of_every_event_accepts_any_event(test_client: TestClient, hook: str) -> None:
    response = test_client.put(
        f"/admin/plugins/all-lab/hooks/{hook}",
        headers=ADMIN,
        json={"enabled": True, "events": ["future.event"]},
    )

    assert response.status_code == 200, response.text
    assert response.json()["events"] == ["future.event"]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"enabled": True, "muted_until": "2030-01-01T00:00:00"},
        {"enabled": True, "muted_until": "9999-12-31T23:59:59-01:00"},
        {"enabled": True, "muted_until": "0001-01-01T00:00:00+09:00"},
        {"enabled": True, "events": "task.failed"},
    ],
    ids=["no-enabled", "naive-time", "after-utc-range", "before-utc-range", "events-not-a-list"],
)
def test_a_malformed_update_is_rejected(test_client: TestClient, body: dict[str, Any]) -> None:
    assert test_client.put(HOOK_URL, headers=ADMIN, json=body).status_code == 422
    assert PluginHookSettingDocument.count() == 0


def test_a_mute_with_an_offset_is_stored_in_utc(test_client: TestClient) -> None:
    response = test_client.put(
        HOOK_URL, headers=ADMIN, json={"enabled": True, "muted_until": "2099-01-01T09:00:00+09:00"}
    )

    assert response.json()["muted_until"] == "2099-01-01T00:00:00Z"


@pytest.mark.parametrize(
    "path", ["my-lab/hooks/other", "off-lab/hooks/notify", "unknown/hooks/notify"]
)
def test_only_hooks_of_enabled_plugins_can_change(test_client: TestClient, path: str) -> None:
    url = f"/admin/plugins/{path}"

    assert test_client.put(url, headers=ADMIN, json={"enabled": False}).status_code == 404
    assert test_client.delete(url, headers=ADMIN).status_code == 404
    assert PluginHookSettingDocument.count() == 0


@pytest.mark.parametrize(("headers", "status"), [(USER, 403), ({}, 401)])
def test_only_admins_have_access(
    test_client: TestClient, headers: dict[str, str], status: int
) -> None:
    responses = [
        test_client.get(LIST_URL, headers=headers),
        test_client.put(HOOK_URL, headers=headers, json={"enabled": False}),
        test_client.delete(HOOK_URL, headers=headers),
    ]

    assert [response.status_code for response in responses] == [status] * 3
    assert PluginHookSettingDocument.count() == 0
