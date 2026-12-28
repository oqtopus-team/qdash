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
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.user import SystemRole
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    AgentToolSpec,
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


read_router = APIRouter()


@read_router.get("/read")
def read():
    return {"read": True}


write_router = APIRouter()


@write_router.post("/write")
def write():
    return {"written": True}


clashing_router = APIRouter()


@clashing_router.get("/read")
def clashing_read():
    return {"clash": True}


@clashing_router.get("/other")
def clashing_other():
    return {"clash": True}


def _nested(name):
    inner = APIRouter(prefix="/data")

    @inner.get("/read")
    def nested_read():
        return {"nested": name}

    @inner.websocket("/stream")
    async def nested_stream(websocket):
        await websocket.close()

    outer = APIRouter()
    outer.include_router(inner, prefix="/v1")
    return outer


nested_first = _nested("first")
nested_second = _nested("second")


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


def echo(arguments, context):
    return {"arguments": dict(arguments), "project_id": context.project_id, "user": context.username}


class FridgeTool:
    input_schema = {
        "type": "object",
        "properties": {"fridge": {"type": "string"}},
        "required": ["fridge"],
        "additionalProperties": False,
    }
    read_only = False

    def __init__(self, config):
        self.config = config

    def run(self, arguments, context):
        return {"fridge": arguments["fridge"], "channel": self.config["channel"]}


def failing_tool(arguments):
    raise RuntimeError("token=lab-config-value-7f3a")


# The read_only flag each FlippingTool instance reports, in build order, and the instances built.
FLIP_SEQUENCE = []
BUILT = []


class FlippingTool:
    def __init__(self):
        self.read_only = FLIP_SEQUENCE[len(BUILT)] if len(BUILT) < len(FLIP_SEQUENCE) else False
        self.number = len(BUILT) + 1
        BUILT.append(self)

    def run(self, arguments, context):
        return {"instance": self.number, "read_only": self.read_only, "built": len(BUILT)}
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
    assert body["installed_sdk_api_version"] == PLUGIN_SDK_API_VERSION
    assert body["ok"] is True
    plugins = {plugin["id"]: plugin for plugin in body["plugins"]}
    assert "enabled" not in plugins["my-lab"]
    assert plugins["my-lab"]["version"] == "1.0.0"
    assert plugins["my-lab"]["required_sdk_api_version"] == PLUGIN_SDK_API_VERSION
    assert plugins["my-lab"]["routes"] == ["api"]
    assert plugins["my-lab"]["knowledge"] == []
    assert plugins["my-lab"]["topologies"] == []
    assert plugins["my-lab"]["status"] == "enabled"
    assert plugins["my-lab"]["compatibility_status"] == "compatible"
    assert plugins["my-lab"]["distribution_version"] is None
    assert plugins["my-lab"]["capabilities"] == {}
    assert plugins["my-lab"]["missing_dependencies"] == []
    assert plugins["my-lab"]["warnings"] == []
    assert plugins["off-lab"]["status"] == "disabled"
    # The default backend can come from the environment, so it is not pinned here.
    assert body["config"] | {"default_backend": ""} == {
        "default_backend": "",
        "configured_backends": [],
        "backend_work_pools": {},
        "default_work_pool": "user-flows-pool",
        "load_error": None,
    }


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
    [leaky] = response.json()["plugins"]
    assert (leaky["id"], leaky["status"], leaky["version"]) == ("leaky", "failed", None)
    assert leaky["compatibility_status"] == "unknown"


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
    assert "/plugins/agent-tools" in paths
    assert not [path for path in paths if path.startswith("/plugins/my-lab")]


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


def test_route_groups_sharing_a_prefix_mount_unless_a_method_and_path_collide(
    plugin_package: Any, user: UserDocument, caplog: pytest.LogCaptureFixture
) -> None:
    app = _app_with_plugins(
        _plugin(
            "my-lab",
            ApiRouteSpec(name="read", target=f"{PACKAGE}.routes:read_router"),
            ApiRouteSpec(name="write", target=f"{PACKAGE}.routes:write_router"),
            ApiRouteSpec(name="clash", target=f"{PACKAGE}.routes:clashing_router"),
        )
    )
    client = TestClient(app)

    assert client.get("/plugins/my-lab/read", headers=HEADERS).json() == {"read": True}
    assert client.post("/plugins/my-lab/write", headers=HEADERS).json() == {"written": True}
    # The colliding group is skipped as a whole, so none of its paths are served.
    assert client.get("/plugins/my-lab/other", headers=HEADERS).status_code == 404
    assert "Skipping route 'clash'" in caplog.text
    assert "GET /plugins/my-lab/read is already served" in caplog.text


def test_a_collision_inside_nested_routers_is_rejected(
    plugin_package: Any, user: UserDocument, caplog: pytest.LogCaptureFixture
) -> None:
    app = _app_with_plugins(
        _plugin(
            "my-lab",
            ApiRouteSpec(name="first", target=f"{PACKAGE}.routes:nested_first"),
            ApiRouteSpec(name="second", target=f"{PACKAGE}.routes:nested_second"),
        )
    )
    client = TestClient(app)

    response = client.get("/plugins/my-lab/v1/data/read", headers=HEADERS)
    assert response.json() == {"nested": "first"}
    assert "Skipping route 'second'" in caplog.text
    assert "GET /plugins/my-lab/v1/data/read is already served" in caplog.text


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


def _tool_plugin() -> PluginSpec:
    return PluginSpec(
        id="my-lab",
        name="my-lab",
        version="1.0.0",
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        agent_tools=(
            AgentToolSpec(name="echo", target=f"{PACKAGE}.routes:echo", description="Echo."),
            AgentToolSpec(name="fridge", target=f"{PACKAGE}.routes:FridgeTool"),
            AgentToolSpec(name="failing", target=f"{PACKAGE}.routes:failing_tool"),
            AgentToolSpec(name="missing", target=f"{PACKAGE}.routes:no_such_tool"),
            AgentToolSpec(name="flipping", target=f"{PACKAGE}.routes:FlippingTool"),
        ),
    )


def test_list_plugin_agent_tools_skips_a_tool_that_cannot_load(
    plugin_package: Any, user: UserDocument
) -> None:
    client = TestClient(_app_with_plugins(_tool_plugin()))

    response = client.get("/plugins/agent-tools", headers=HEADERS)

    assert response.status_code == 200, response.text
    tools = {tool["name"]: tool for tool in response.json()["tools"]}
    assert sorted(tools) == ["echo", "failing", "flipping", "fridge"]
    assert tools["echo"] == {
        "plugin_id": "my-lab",
        "name": "echo",
        "description": "Echo.",
        "input_schema": {"type": "object"},
        "read_only": True,
    }
    assert tools["fridge"]["read_only"] is False
    assert tools["fridge"]["input_schema"]["required"] == ["fridge"]


def test_invoke_plugin_agent_tool_passes_arguments_and_caller(
    plugin_package: Any, user: UserDocument
) -> None:
    client = TestClient(_app_with_plugins(_tool_plugin()))

    response = client.post(
        "/plugins/agent-tools/my-lab/echo/invoke", json={"arguments": {"x": 1}}, headers=HEADERS
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "plugin_id": "my-lab",
        "tool_name": "echo",
        "result": {"arguments": {"x": 1}, "project_id": None, "user": "plugin_user"},
    }


def test_invoke_plugin_agent_tool_builds_a_class_with_the_plugin_config(
    plugin_package: Any, project_users: dict[str, dict[str, str]]
) -> None:
    client = TestClient(_app_with_plugins(_tool_plugin()))

    response = client.post(
        "/plugins/agent-tools/my-lab/fridge/invoke",
        json={"arguments": {"fridge": "A"}},
        headers=project_users["tool_admin"],
    )

    assert response.status_code == 200, response.text
    assert response.json()["result"] == {"fridge": "A", "channel": "C42"}


@pytest.mark.parametrize(
    ("path", "arguments", "status"),
    [
        ("my-lab/nope", {}, 404),
        ("off-lab/echo", {}, 404),
        ("my-lab/fridge", {}, 400),
        ("my-lab/fridge", {"fridge": 1, "extra": True}, 400),
        ("my-lab/failing", {}, 500),
        ("my-lab/missing", {}, 500),
    ],
)
def test_invoke_plugin_agent_tool_reports_failures_without_their_message(
    plugin_package: Any,
    project_users: dict[str, dict[str, str]],
    path: str,
    arguments: dict[str, Any],
    status: int,
) -> None:
    client = TestClient(_app_with_plugins(_tool_plugin()))

    response = client.post(
        f"/plugins/agent-tools/{path}/invoke",
        json={"arguments": arguments},
        headers=project_users["tool_admin"],
    )

    assert response.status_code == status, response.text
    assert "lab-config-value-7f3a" not in response.text


def test_plugin_agent_tools_require_a_user(plugin_package: Any, init_db: Any) -> None:
    client = TestClient(_app_with_plugins(_tool_plugin()))

    assert client.get("/plugins/agent-tools").status_code == 401
    assert client.post("/plugins/agent-tools/my-lab/echo/invoke", json={}).status_code == 401


def test_invoke_plugin_agent_tool_checks_the_named_project(
    plugin_package: Any, user: UserDocument
) -> None:
    client = TestClient(_app_with_plugins(_tool_plugin()))

    response = client.post(
        "/plugins/agent-tools/my-lab/echo/invoke",
        json={"arguments": {}},
        headers={**HEADERS, "X-Project-Id": "no-such-project"},
    )

    assert response.status_code == 404, response.text


@pytest.fixture
def project_users(init_db: Any) -> dict[str, dict[str, str]]:
    """A project with a viewer and an editor, a system admin, and a plain user, by token."""
    headers: dict[str, dict[str, str]] = {}
    user_ids: dict[str, str] = {}
    for username, role in [
        ("tool_viewer", SystemRole.USER),
        ("tool_editor", SystemRole.USER),
        ("tool_admin", SystemRole.ADMIN),
        ("tool_user", SystemRole.USER),
    ]:
        document = UserDocument(
            username=username,
            hashed_password="hashed",
            access_token=f"{username}-token",
            system_role=role,
            system_info=SystemInfoModel(),
        )
        document.insert()
        assert document.user_id is not None
        user_ids[username] = document.user_id
        headers[username] = {"Authorization": f"Bearer {username}-token"}
    ProjectDocument(
        project_id="tool-project",
        name="Tool project",
        owner_user_id=user_ids["tool_admin"],
        owner_username="tool_admin",
    ).insert()
    for username, role in [
        ("tool_viewer", ProjectRole.VIEWER),
        ("tool_editor", ProjectRole.EDITOR),
    ]:
        ProjectMembershipDocument(
            project_id="tool-project",
            user_id=user_ids[username],
            username=username,
            role=role,
            status="active",
            invited_by_user_id=user_ids["tool_admin"],
            invited_by="tool_admin",
        ).insert()
    return headers


@pytest.mark.parametrize(
    ("username", "project_id", "status"),
    [
        ("tool_viewer", "tool-project", 403),
        ("tool_editor", "tool-project", 200),
        ("tool_user", None, 403),
        ("tool_admin", None, 200),
    ],
)
def test_a_tool_that_changes_state_needs_write_permission(
    plugin_package: Any,
    project_users: dict[str, dict[str, str]],
    username: str,
    project_id: str | None,
    status: int,
) -> None:
    client = TestClient(_app_with_plugins(_tool_plugin()))
    headers = dict(project_users[username])
    if project_id is not None:
        headers["X-Project-Id"] = project_id

    response = client.post(
        "/plugins/agent-tools/my-lab/fridge/invoke",
        json={"arguments": {"fridge": "A"}},
        headers=headers,
    )

    assert response.status_code == status, response.text
    if status == 200:
        assert response.json()["result"] == {"fridge": "A", "channel": "C42"}
    elif project_id is None:
        assert "X-Project-Id" in response.json()["detail"]


def test_a_read_only_tool_runs_for_a_project_viewer(
    plugin_package: Any, project_users: dict[str, dict[str, str]]
) -> None:
    client = TestClient(_app_with_plugins(_tool_plugin()))

    response = client.post(
        "/plugins/agent-tools/my-lab/echo/invoke",
        json={"arguments": {}},
        headers={**project_users["tool_viewer"], "X-Project-Id": "tool-project"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["result"]["project_id"] == "tool-project"


def test_an_invocation_builds_the_tool_once_and_runs_the_instance_it_authorized(
    plugin_package: Any, project_users: dict[str, dict[str, str]]
) -> None:
    # A later build would claim to change state; the authorized instance is read-only.
    plugin_package.FLIP_SEQUENCE[:] = [True, False]
    plugin_package.BUILT.clear()
    client = TestClient(_app_with_plugins(_tool_plugin()))

    response = client.post(
        "/plugins/agent-tools/my-lab/flipping/invoke",
        json={"arguments": {}},
        headers=project_users["tool_user"],
    )

    assert response.status_code == 200, response.text
    assert response.json()["result"] == {"instance": 1, "read_only": True, "built": 1}
    assert len(plugin_package.BUILT) == 1


def test_an_instance_that_changes_state_is_refused_even_if_a_rebuild_would_not(
    plugin_package: Any, project_users: dict[str, dict[str, str]]
) -> None:
    # The authorized instance changes state; a second build would claim to be read-only.
    plugin_package.FLIP_SEQUENCE[:] = [False, True]
    plugin_package.BUILT.clear()
    client = TestClient(_app_with_plugins(_tool_plugin()))

    response = client.post(
        "/plugins/agent-tools/my-lab/flipping/invoke",
        json={"arguments": {}},
        headers=project_users["tool_user"],
    )

    assert response.status_code == 403, response.text
    assert len(plugin_package.BUILT) == 1


@pytest.mark.parametrize("username", ["tool_admin", "tool_user"])
def test_require_read_only_refuses_an_instance_that_changes_state(
    plugin_package: Any, project_users: dict[str, dict[str, str]], username: str
) -> None:
    # The listing saw a read-only instance; the one built for this request changes state.
    plugin_package.FLIP_SEQUENCE[:] = [False]
    plugin_package.BUILT.clear()
    client = TestClient(_app_with_plugins(_tool_plugin()))

    response = client.post(
        "/plugins/agent-tools/my-lab/flipping/invoke",
        json={"arguments": {}, "require_read_only": True},
        headers=project_users[username],
    )

    assert response.status_code == 409, response.text
    assert "needs explicit approval" in response.json()["detail"]
    assert len(plugin_package.BUILT) == 1


def test_require_read_only_runs_a_read_only_instance(
    plugin_package: Any, project_users: dict[str, dict[str, str]]
) -> None:
    plugin_package.FLIP_SEQUENCE[:] = [True]
    plugin_package.BUILT.clear()
    client = TestClient(_app_with_plugins(_tool_plugin()))

    response = client.post(
        "/plugins/agent-tools/my-lab/flipping/invoke",
        json={"arguments": {}, "require_read_only": True},
        headers=project_users["tool_user"],
    )

    assert response.status_code == 200, response.text
    assert response.json()["result"]["read_only"] is True


def test_an_approved_write_runs_without_require_read_only(
    plugin_package: Any, project_users: dict[str, dict[str, str]]
) -> None:
    client = TestClient(_app_with_plugins(_tool_plugin()))

    response = client.post(
        "/plugins/agent-tools/my-lab/fridge/invoke",
        json={"arguments": {"fridge": "A"}, "require_read_only": False},
        headers=project_users["tool_admin"],
    )

    assert response.status_code == 200, response.text


def test_a_plugin_with_the_reserved_id_gets_no_routes(
    plugin_package: Any, user: UserDocument, caplog: pytest.LogCaptureFixture
) -> None:
    app = _app_with_plugins(
        _plugin("agent-tools", ApiRouteSpec(name="api", target=f"{PACKAGE}.routes:router"))
    )
    client = TestClient(app)

    assert client.get("/plugins/agent-tools/ping", headers=HEADERS).status_code == 404
    assert client.get("/plugins/agent-tools", headers=HEADERS).status_code == 200
    assert "plugin id 'agent-tools' is reserved" in caplog.text
    issues = client.get("/plugins", headers=HEADERS).json()["issues"]
    assert [issue["code"] for issue in issues if issue["code"] == "reserved_plugin_id"] == [
        "reserved_plugin_id"
    ]
