"""``GET /plugins``, the routes plugins mount under ``/plugins/<id>``, and hook shutdown."""

from __future__ import annotations

import asyncio
import importlib
import sys
import textwrap
from contextlib import asynccontextmanager
from importlib.metadata import EntryPoint, EntryPoints
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from qdash.api.app import create_app, factory
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache as clear_plugins_config_cache
from qdash.common.plugins import (
    clear_event_bus,
    clear_plugin_registry_cache,
    emit_event,
    register_plugin,
)
from qdash.common.plugins import registry as plugin_registry
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.user import UserDocument
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    ApiRouteSpec,
    HookSpec,
    PluginSpec,
    TaskCompletedEvent,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Iterator
    from pathlib import Path

    from fastapi import FastAPI

PACKAGE = "qdash_test_api_plugin"
HEADERS = {"Authorization": "Bearer plugin-token"}

_ROUTES = """
from fastapi import APIRouter
from pydantic import BaseModel, field_validator

router = APIRouter()


@router.get("/ping")
def ping():
    return {"pong": True}


def make_router(config):
    built = APIRouter()

    @built.get("/settings")
    def settings():
        return config

    return built


def not_a_router():
    return "nope"


def leaky_router(config):
    raise RuntimeError(f"cannot connect with {config}")


def leaky_plugin():
    raise RuntimeError("token=lab-config-value-7f3a")


class TokenConfig(BaseModel):
    token: str

    @field_validator("token")
    @classmethod
    def check_token(cls, value):
        raise ValueError(f"invalid token: {value}")


def validating_plugin():
    TokenConfig(token="lab-config-value-7f3a")


CLOSED = []


class Hook:
    def on_event(self, event):
        pass

    def close(self, timeout=None):
        CLOSED.append(timeout)
"""


@pytest.fixture
def plugin_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    root = tmp_path / "site-packages"
    (root / PACKAGE).mkdir(parents=True)
    (root / PACKAGE / "__init__.py").write_text("", encoding="utf-8")
    (root / PACKAGE / "routes.py").write_text(textwrap.dedent(_ROUTES), encoding="utf-8")
    monkeypatch.syspath_prepend(str(root))
    importlib.invalidate_caches()
    config_dir = tmp_path / "config"
    (config_dir / "app").mkdir(parents=True)
    (config_dir / "app/plugins.yaml").write_text(
        "plugins:\n  my-lab:\n    config: {channel: C42}\n  off-lab:\n    enabled: false\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", config_dir)
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()
    monkeypatch.setattr(plugin_registry, "entry_points", EntryPoints(()).select)
    clear_plugin_registry_cache()
    clear_event_bus()
    yield importlib.import_module(f"{PACKAGE}.routes")
    clear_event_bus()
    clear_plugin_registry_cache()
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()
    for name in [name for name in sys.modules if name.split(".")[0] == PACKAGE]:
        del sys.modules[name]


@pytest.fixture
def user(init_db: Any) -> UserDocument:
    document = UserDocument(
        username="plugin_user",
        hashed_password="hashed",
        access_token="plugin-token",
        system_info=SystemInfoModel(),
    )
    document.insert()
    return document


def _plugin(plugin_id: str, *routes: ApiRouteSpec, hooks: tuple[HookSpec, ...] = ()) -> PluginSpec:
    return PluginSpec(
        id=plugin_id,
        name=plugin_id,
        version="1.0.0",
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        routes=routes,
        hooks=hooks,
    )


def _app_with_plugins(*specs: PluginSpec) -> FastAPI:
    for spec in specs:
        register_plugin(spec)
    return create_app()


def test_list_plugins_reports_the_installed_plugins(
    plugin_package: Any, user: UserDocument
) -> None:
    app = _app_with_plugins(
        _plugin("my-lab", ApiRouteSpec(name="api", target=f"{PACKAGE}.routes:router")),
        _plugin("off-lab"),
    )

    response = TestClient(app).get("/plugins", headers=HEADERS)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sdk_api_version"] == PLUGIN_SDK_API_VERSION
    assert body["ok"] is True
    plugins = {plugin["id"]: plugin for plugin in body["plugins"]}
    assert plugins["my-lab"]["enabled"] is True
    assert plugins["my-lab"]["routes"] == ["api"]
    assert plugins["off-lab"]["enabled"] is False


@pytest.mark.parametrize(
    ("factory", "error"),
    [("leaky_plugin", "RuntimeError"), ("validating_plugin", "ValidationError")],
)
def test_list_plugins_withholds_the_message_of_a_load_failure(
    plugin_package: Any,
    user: UserDocument,
    monkeypatch: pytest.MonkeyPatch,
    factory: str,
    error: str,
) -> None:
    installed = EntryPoints(
        (EntryPoint(name="leaky", value=f"{PACKAGE}.routes:{factory}", group="qdash.plugins"),)
    )
    monkeypatch.setattr(plugin_registry, "entry_points", installed.select)
    clear_plugin_registry_cache()

    response = TestClient(_app_with_plugins()).get("/plugins", headers=HEADERS)

    assert response.status_code == 200, response.text
    assert "lab-config-value" not in response.text
    [issue] = [issue for issue in response.json()["issues"] if issue["code"] == "plugin_load_error"]
    assert "factory from the" in issue["message"]
    assert f"raised {error} at " in issue["message"]
    assert "(message withheld)" in issue["message"]


def test_list_plugins_requires_a_user(plugin_package: Any, init_db: Any) -> None:
    response = TestClient(_app_with_plugins()).get("/plugins")

    assert response.status_code == 401


def test_plugin_routes_are_mounted_under_the_plugin_id(
    plugin_package: Any, user: UserDocument
) -> None:
    app = _app_with_plugins(
        _plugin(
            "my-lab",
            ApiRouteSpec(name="api", target=f"{PACKAGE}.routes:router"),
            ApiRouteSpec(name="factory", target=f"{PACKAGE}.routes:make_router", prefix="/v1"),
        )
    )
    client = TestClient(app)

    assert client.get("/plugins/my-lab/ping", headers=HEADERS).json() == {"pong": True}
    assert client.get("/plugins/my-lab/v1/settings", headers=HEADERS).json() == {"channel": "C42"}
    assert client.get("/plugins/my-lab/ping").status_code == 401
    paths = app.openapi()["paths"]
    assert "/plugins" in paths
    assert not [path for path in paths if path.startswith("/plugins/")]


def test_a_broken_or_disabled_plugin_route_is_skipped(
    plugin_package: Any, user: UserDocument, caplog: pytest.LogCaptureFixture
) -> None:
    app = _app_with_plugins(
        _plugin(
            "my-lab",
            ApiRouteSpec(name="missing", target=f"{PACKAGE}.missing:router", prefix="/missing"),
            ApiRouteSpec(name="wrong", target=f"{PACKAGE}.routes:not_a_router", prefix="/wrong"),
            ApiRouteSpec(name="leaky", target=f"{PACKAGE}.routes:leaky_router", prefix="/leaky"),
            ApiRouteSpec(name="api", target=f"{PACKAGE}.routes:router"),
        ),
        _plugin("off-lab", ApiRouteSpec(name="api", target=f"{PACKAGE}.routes:router")),
    )
    client = TestClient(app)

    assert client.get("/plugins/my-lab/ping", headers=HEADERS).status_code == 200
    assert client.get("/plugins/off-lab/ping", headers=HEADERS).status_code == 404
    assert "Skipping route 'missing'" in caplog.text
    assert "Skipping route 'wrong'" in caplog.text
    # The failure is logged by type and place; the config it quoted never reaches the log.
    assert "Skipping route 'leaky'" in caplog.text
    assert "RuntimeError at routes.py" in caplog.text
    assert "C42" not in caplog.text


def test_the_app_lifespan_closes_the_plugin_hooks(
    plugin_package: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    @asynccontextmanager
    async def no_database(app: FastAPI) -> AsyncGenerator[None]:
        yield

    monkeypatch.setattr(factory, "lifespan", no_database)
    register_plugin(
        _plugin("my-lab", hooks=(HookSpec(name="hook", target=f"{PACKAGE}.routes:Hook"),))
    )
    app = create_app()

    async def run() -> None:
        async with factory.app_lifespan(app):
            emit_event(TaskCompletedEvent())

    asyncio.run(run())

    assert plugin_package.CLOSED == [5.0]
